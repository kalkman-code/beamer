"""Durable group journal and a device signing seed held by the operating system."""

import base64
import copy
import ctypes
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

from .i18n import tr


class ProtectedIdentityError(OSError):
    """A keychain operation failed; retain only its non-secret OSStatus."""

    def __init__(self, operation, status):
        super().__init__('Protected identity is unavailable')
        self.operation, self.status = operation, status


class GroupStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()

    def load(self):
        with self.lock:
            if not self.path.exists():
                return {}
            if self.path.is_symlink() or self.path.stat().st_size > 8 * 1024 * 1024:
                raise ValueError("Group journal is unavailable")
            with self.path.open(encoding="utf-8") as handle:
                value = json.load(handle)
            if not isinstance(value, dict):
                raise ValueError("Group journal is invalid")
            return copy.deepcopy(value)

    def save(self, value):
        if not isinstance(value, dict):
            raise ValueError("Group journal must be an object")
        encoded = json.dumps(value, ensure_ascii=True, sort_keys=True).encode("utf-8")
        if len(encoded) > 8 * 1024 * 1024:
            raise ValueError("Group journal is full")
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.is_symlink():
                raise ValueError("Group journal is unavailable")
            descriptor, temporary = tempfile.mkstemp(prefix=".group-state-", dir=self.path.parent)
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    os.chmod(temporary, 0o600)
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                for attempt in range(5):
                    try:
                        os.replace(temporary, self.path)
                        break
                    except OSError as exc:
                        if getattr(exc, 'winerror', None) not in (5, 32) or attempt == 4:
                            raise
                        time.sleep(.025)
                temporary = None
                if os.name != "nt":
                    directory = os.open(self.path.parent, os.O_RDONLY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
            finally:
                if temporary is not None:
                    Path(temporary).unlink(missing_ok=True)


class PortableGroupStore(GroupStore):
    """Keep the journal out of settings readers and inside the unlocked portable vault."""

    def __init__(self, path, vault, name):
        super().__init__(path)
        self.vault, self.name = vault, name

    def load(self):
        with self.lock:
            value = self.vault.read_group_state(self.name)
            if value is None:
                value = super().load()
                self.save(value)
            return value

    def save(self, value):
        with self.lock:
            if self.path.is_symlink():
                raise ValueError('Group journal is unavailable')
            self.vault.write_group_state(self.name, value)
            # Retire the legacy plaintext only after the encrypted replacement is durable.
            self.path.unlink(missing_ok=True)


def portable_seed(vault, machine_id, journal_path, expected_key, legacy_provider):
    from . import group_crypto
    legacy_path = Path(journal_path).with_name('group-identity.dpapi')
    if legacy_path.is_symlink():
        raise ValueError('Protected identity is unavailable')
    saved = vault.read_group_state('identity')
    if saved is not None:
        if saved.get('id') != machine_id:
            raise ValueError('Portable identity belongs to another installation')
        seed = base64.b64decode(saved['seed'], validate=True)
    else:
        seed = legacy_provider(machine_id, journal_path) if expected_key else os.urandom(32)
    public_key = group_crypto.public_key(seed)
    if expected_key and public_key != expected_key:
        raise ValueError('The retained signing identity is unavailable')
    if saved is None:
        vault.write_group_state('identity', {'id': machine_id, 'seed': base64.b64encode(seed).decode('ascii')})
    legacy_path.unlink(missing_ok=True)
    return seed


_interaction_lock = threading.Lock()


def mac_secret(service, account, make=None):
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    security.SecKeychainSetUserInteractionAllowed.argtypes = [ctypes.c_bool]
    security.SecKeychainSetUserInteractionAllowed.restype = ctypes.c_int32
    security.SecKeychainFindGenericPassword.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p,
        ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    security.SecKeychainFindGenericPassword.restype = ctypes.c_int32
    security.SecKeychainAddGenericPassword.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p,
        ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
    security.SecKeychainAddGenericPassword.restype = ctypes.c_int32
    security.SecKeychainItemFreeContent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    interaction = ctypes.c_bool()
    security.SecKeychainGetUserInteractionAllowed.argtypes = [ctypes.POINTER(ctypes.c_bool)]
    security.SecKeychainGetUserInteractionAllowed.restype = ctypes.c_int32
    with _interaction_lock:
        outcome = security.SecKeychainGetUserInteractionAllowed(ctypes.byref(interaction))
        if outcome != 0:
            raise ProtectedIdentityError('interaction-state', outcome)
        outcome = security.SecKeychainSetUserInteractionAllowed(False)
        if outcome != 0:
            raise ProtectedIdentityError('disable-interaction', outcome)
        try:
            length, address = ctypes.c_uint32(), ctypes.c_void_p()
            outcome = security.SecKeychainFindGenericPassword(None, len(service), service, len(account), account,
                ctypes.byref(length), ctypes.byref(address), None)
            if outcome == 0:
                try:
                    return ctypes.string_at(address, length.value)
                finally:
                    security.SecKeychainItemFreeContent(None, address)
            if outcome != -25300:
                raise ProtectedIdentityError('read', outcome)
            if make is None:
                return None
            secret = make()
            buffer = ctypes.create_string_buffer(secret)
            outcome = security.SecKeychainAddGenericPassword(None, len(service), service, len(account), account,
                    len(secret), buffer, None)
            if outcome != 0:
                raise ProtectedIdentityError('save', outcome)
            return secret
        finally:
            security.SecKeychainSetUserInteractionAllowed(interaction.value)


def mac_keychain_unlocked():
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    security.SecKeychainGetStatus.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    security.SecKeychainGetStatus.restype = ctypes.c_int32
    status = ctypes.c_uint32()
    return security.SecKeychainGetStatus(None, ctypes.byref(status)) == 0 and bool(status.value & 1)


def mac_signing_team():
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    pointer = ctypes.c_void_p
    security.SecCodeCopySelf.argtypes = [ctypes.c_uint32, ctypes.POINTER(pointer)]
    security.SecCodeCopySelf.restype = ctypes.c_int32
    security.SecCodeCopySigningInformation.argtypes = [pointer, ctypes.c_uint32, ctypes.POINTER(pointer)]
    security.SecCodeCopySigningInformation.restype = ctypes.c_int32
    core.CFDictionaryGetValue.argtypes = [pointer, pointer]
    core.CFDictionaryGetValue.restype = pointer
    core.CFStringGetCString.argtypes = [pointer, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    core.CFStringGetCString.restype = ctypes.c_bool
    core.CFRelease.argtypes = [pointer]
    code, information = pointer(), pointer()
    try:
        if security.SecCodeCopySelf(0, ctypes.byref(code)) != 0:
            return ""
        if security.SecCodeCopySigningInformation(code, 2, ctypes.byref(information)) != 0:
            return ""
        team = core.CFDictionaryGetValue(information, pointer.in_dll(security, "kSecCodeInfoTeamIdentifier"))
        text = ctypes.create_string_buffer(64)
        if not team or not core.CFStringGetCString(team, text, len(text), 0x08000100):
            return ""
        return text.value.decode("utf-8")
    finally:
        for held in (information, code):
            if held:
                core.CFRelease(held)


def _mac_seed(machine_id):
    return mac_secret(b"Beamer group signing identity v1", machine_id.encode("ascii"), lambda: os.urandom(32))


DPAPI_REFUSALS = (13, 87, -2146893813)


def dpapi(value, protect, entropy, description=None, *, machine=False):
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    crypt32.CryptProtectData.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.POINTER(Blob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]

    buffers = [ctypes.create_string_buffer(data, len(data)) for data in (value, entropy)]
    source, salt = (Blob(len(buffer), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))) for buffer in buffers)
    target = Blob()
    if protect:
        success = crypt32.CryptProtectData(ctypes.byref(source), description, ctypes.byref(salt),
            None, None, 5 if machine else 1, ctypes.byref(target))
    else:
        success = crypt32.CryptUnprotectData(ctypes.byref(source), None, ctypes.byref(salt),
            None, None, 1, ctypes.byref(target))
    if not success:
        raise OSError(ctypes.get_last_error(), "Protected identity is unavailable")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel32.LocalFree(target.data)


def _windows_seed(machine_id, path):
    entropy = ("Beamer group identity v1:" + machine_id).encode("ascii")
    store = GroupStore(Path(path).with_name("group-identity.dpapi"))
    stored = store.load()
    if stored:
        if stored.get("id") != machine_id:
            raise ValueError("Protected identity belongs to another installation")
        return dpapi(base64.b64decode(stored["protected"], validate=True), False, entropy)
    seed = os.urandom(32)
    sealed = dpapi(seed, True, entropy, tr("Beamer group identity"))
    store.save({"id": machine_id, "protected": base64.b64encode(sealed).decode("ascii")})
    return seed


def linux_secrets(attributes, label, make=None):
    # Secret Service is optional. Never unlock a collection or open a desktop prompt here.
    import secretstorage
    connection = secretstorage.dbus_init()
    try:
        try:
            # Not get_default_collection: when no default keyring exists it creates one, and the
            # keyring's password prompt blocks start-up before any window shows.
            collection = secretstorage.Collection(connection)
        except secretstorage.ItemNotFoundException:
            raise OSError("Set up the system key store before using groups") from None
        if collection.is_locked():
            raise OSError("Unlock the system key store before using groups")
        found = list(collection.search_items(attributes))
        if any(item.is_locked() for item in found):
            raise OSError("Protected identity is unavailable")
        if found or make is None:
            return [item.get_secret() for item in found]
        secret = make()
        collection.create_item(label, attributes, secret, replace=False, content_type="application/octet-stream")
        return [secret]
    finally:
        connection.close()


def _linux_seed(machine_id):
    found = linux_secrets({"application": "beamer", "purpose": "group-signing-v1", "machine-id": machine_id},
                          tr("Beamer group signing identity"), lambda: os.urandom(32))
    if len(found) != 1:
        raise OSError("Protected identity is unavailable")
    return found[0]


def protected_seed(machine_id, journal_path):
    if sys.platform == "darwin":
        seed = _mac_seed(machine_id)
    elif sys.platform == "win32":
        seed = _windows_seed(machine_id, journal_path)
    elif sys.platform.startswith("linux"):
        seed = _linux_seed(machine_id)
    else:
        raise OSError("Protected identity storage is unavailable")
    if not isinstance(seed, bytes) or len(seed) != 32:
        raise ValueError("Protected identity is invalid")
    return seed
