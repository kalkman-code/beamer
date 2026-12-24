import ctypes
import hashlib
import hmac
import sys

from . import group_store, protocol
from .secure_grants import Grant


class StoreUnavailable(OSError):
    pass


class DriverStore:
    def _access(self, pair, operation, key=None, *, waiting=False):
        try:
            platform = {"darwin": "macos", "win32": "windows", "linux": "linux"}[sys.platform]
            if pair.platform != platform:
                raise StoreUnavailable()
            binding = hashlib.sha256(pair.context()).digest()
            backend = {"macos": _keychain, "windows": _dpapi, "linux": _secret_service}[platform]
            account = binding.hex() + ("-waiting" if waiting else "")
            value = backend(operation, account, None if key is None else binding + key)
            if operation == "load" and value is not None:
                if (not isinstance(value, bytes) or len(value) != len(binding) + protocol.TOKEN_SIZE
                        or not hmac.compare_digest(value[:len(binding)], binding)):
                    raise StoreUnavailable()
                return Grant(pair, value[len(binding):])
        except Exception:
            raise StoreUnavailable("service key store unavailable") from None

    def load(self, pair, *, waiting=False):
        return self._access(pair, "load", waiting=waiting)

    def save(self, grant, *, waiting=False):
        self._access(grant.pair, "save", grant.key, waiting=waiting)

    def forget(self, pair):
        try:
            self._access(pair, "forget")
        finally:
            self.forget_waiting(pair)

    def forget_waiting(self, pair):
        self._access(pair, "forget", waiting=True)


def _dpapi(operation, account, value):
    import win32crypt
    import winreg

    path = r"Software\Beamer\SecureInput\DriverKeysV2"
    entropy = account.encode("ascii")
    ui_forbidden = 1
    if operation == "save":
        sealed = win32crypt.CryptProtectData(value, None, entropy, None, None, ui_forbidden)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, account, 0, winreg.REG_BINARY, sealed)
        return
    try:
        access = winreg.KEY_QUERY_VALUE if operation == "load" else winreg.KEY_SET_VALUE
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, access) as key:
            if operation == "forget":
                winreg.DeleteValue(key, account)
                return
            sealed, kind = winreg.QueryValueEx(key, account)
    except FileNotFoundError:
        return None
    if kind != winreg.REG_BINARY or not isinstance(sealed, bytes) or not 0 < len(sealed) <= 4096:
        raise StoreUnavailable()
    return win32crypt.CryptUnprotectData(sealed, entropy, None, None, ui_forbidden)[1]


def _secret_service(operation, account, value):
    import secretstorage

    connection = secretstorage.dbus_init()
    try:
        collection = secretstorage.Collection(connection)
        if collection.is_locked():
            raise StoreUnavailable()
        attributes = {"application": "beamer", "purpose": "secure-input-v2", "account": account}
        found = list(collection.search_items(attributes))
        if len(found) > 1 or (found and found[0].is_locked()):
            raise StoreUnavailable()
        if operation == "load":
            return found[0].get_secret() if found else None
        if operation == "forget":
            if found:
                found[0].delete()
        elif found:
            found[0].set_secret(value, content_type="application/octet-stream")
        else:
            collection.create_item("Beamer", attributes, value, replace=False,
                                   content_type="application/octet-stream")
    finally:
        connection.close()


def _keychain(operation, account, value):
    if not getattr(sys, "frozen", False) or not group_store.mac_signing_team():
        raise StoreUnavailable()
    if not group_store.mac_keychain_unlocked():
        raise StoreUnavailable()
    service, account = b"uk.co.kalkman.beamer.secure-input.v2", account.encode("ascii")
    if operation == "load":
        return group_store.mac_secret(service, account)
    _mac_forget(service, account)
    if operation == "save" and group_store.mac_secret(service, account, lambda: value) != value:
        raise StoreUnavailable()


def _mac_forget(service, account):
    pointer = ctypes.c_void_p
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    security.SecKeychainGetUserInteractionAllowed.argtypes = [ctypes.POINTER(ctypes.c_bool)]
    security.SecKeychainGetUserInteractionAllowed.restype = ctypes.c_int32
    security.SecKeychainSetUserInteractionAllowed.argtypes = [ctypes.c_bool]
    security.SecKeychainSetUserInteractionAllowed.restype = ctypes.c_int32
    security.SecKeychainFindGenericPassword.argtypes = [pointer, ctypes.c_uint32, ctypes.c_char_p,
        ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(pointer),
        ctypes.POINTER(pointer)]
    security.SecKeychainFindGenericPassword.restype = ctypes.c_int32
    security.SecKeychainItemDelete.argtypes = [pointer]
    security.SecKeychainItemDelete.restype = ctypes.c_int32
    core.CFRelease.argtypes = [pointer]
    interaction, item = ctypes.c_bool(), pointer()
    with group_store._interaction_lock:
        if (security.SecKeychainGetUserInteractionAllowed(ctypes.byref(interaction)) != 0
                or security.SecKeychainSetUserInteractionAllowed(False) != 0):
            raise StoreUnavailable()
        try:
            status = security.SecKeychainFindGenericPassword(None, len(service), service, len(account), account,
                                                             None, None, ctypes.byref(item))
            if status == -25300:
                return
            if status != 0 or security.SecKeychainItemDelete(item) != 0:
                raise StoreUnavailable()
        finally:
            if item:
                core.CFRelease(item)
            security.SecKeychainSetUserInteractionAllowed(interaction.value)
