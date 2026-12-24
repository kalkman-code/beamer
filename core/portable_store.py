"""Passphrase-protected portable settings; no platform credential store is used."""

import json
import os
import stat
import tempfile
import threading
from pathlib import Path

from nacl.exceptions import CryptoError
from nacl.pwhash import argon2id
from nacl.secret import SecretBox
from nacl.utils import random


_MAGIC = b"BEAMER-PORTABLE\x00\x01"
KDF_OPSLIMIT = argon2id.OPSLIMIT_INTERACTIVE
KDF_MEMLIMIT = argon2id.MEMLIMIT_INTERACTIVE
MAX_STATE_BYTES = 1024 * 1024
MAX_GROUP_BYTES = 8 * 1024 * 1024
MAX_VAULT_BYTES = MAX_STATE_BYTES + 2 * MAX_GROUP_BYTES + 4096
MAX_ENVELOPE_BYTES = (len(_MAGIC) + argon2id.SALTBYTES + SecretBox.NONCE_SIZE
                      + SecretBox.MACBYTES + MAX_VAULT_BYTES)
_MAX_DEPTH = 32
_GROUP_STATE = '_beamer_group_state_v1'


class PortableStoreError(ValueError):
    """Portable state cannot be used safely."""


class PortableStoreLockedError(PortableStoreError):
    """An unlock is required before reading or saving settings."""


class PortableStoreUnlockError(PortableStoreError):
    """The passphrase or the existing encrypted state is invalid."""


def _validate(value, depth=0):
    if depth > _MAX_DEPTH:
        raise ValueError("Portable settings are nested too deeply")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("Portable settings keys must be strings")
            _validate(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate(item, depth + 1)
    elif value is not None and not isinstance(value, (str, int, float, bool)):
        raise ValueError("Portable settings must contain JSON values")


def _encode(value, limit=MAX_STATE_BYTES):
    if not isinstance(value, dict):
        raise ValueError("Portable settings must be an object")
    _validate(value)
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    if len(encoded) > limit:
        raise ValueError("Portable settings exceed the size limit")
    return encoded


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate setting")
        value[key] = item
    return value


def _invalid_constant(value):
    raise ValueError("Invalid JSON number")


def _decode(encoded, limit=MAX_STATE_BYTES):
    if len(encoded) > limit:
        raise ValueError("Portable settings exceed the size limit")
    value = json.loads(encoded, object_pairs_hook=_unique_object,
                       parse_constant=_invalid_constant)
    _encode(value, limit)
    return value


def _encode_vault(value):
    _encode({key: item for key, item in value.items() if key != _GROUP_STATE})
    groups = value.get(_GROUP_STATE, {})
    if not isinstance(groups, dict) or set(groups) - {'journal', 'permissions', 'identity'}:
        raise ValueError('Portable group state is invalid')
    for name, item in groups.items():
        _encode(item, 1024 if name == 'identity' else MAX_GROUP_BYTES)
    return _encode(value, MAX_VAULT_BYTES)


def _decode_vault(encoded):
    value = _decode(encoded, MAX_VAULT_BYTES)
    _encode_vault(value)
    return value


class PortableStore:
    def __init__(self, path):
        self.path = Path(path)
        self._key = None
        self._salt = None
        self._data = None
        self._mutex = threading.RLock()

    @property
    def exists(self):
        # A dangling link is still existing state and must never trigger a reset.
        return os.path.lexists(self.path)

    @property
    def is_unlocked(self):
        return self._key is not None

    def unlock(self, passphrase):
        with self._mutex:
            self.lock()
            if not isinstance(passphrase, str):
                raise ValueError("Enter a passphrase")
            try:
                password = passphrase.encode("utf-8")
            except UnicodeError as exc:
                raise ValueError("Invalid passphrase") from exc
            if not 1 <= len(password) <= 1024:
                raise ValueError("Passphrase must contain 1 to 1024 UTF-8 bytes")
            if self.exists:
                envelope = self._read_envelope()
                salt = envelope[len(_MAGIC):len(_MAGIC) + argon2id.SALTBYTES]
                key = self._derive(password, salt)
                try:
                    encrypted = envelope[len(_MAGIC) + argon2id.SALTBYTES:]
                    data = _decode_vault(SecretBox(bytes(key)).decrypt(encrypted))
                except (CryptoError, ValueError, UnicodeError, RecursionError) as exc:
                    key[:] = b"\x00" * len(key)
                    raise PortableStoreUnlockError(
                        "Unable to unlock portable settings; check the passphrase and vault") from exc
            else:
                salt = random(argon2id.SALTBYTES)
                key = self._derive(password, salt)
                data = {}
                try:
                    self._save(_encode(data), key, salt, create=True)
                except Exception:
                    key[:] = b"\x00" * len(key)
                    raise
            self._key, self._salt, self._data = key, salt, data

    @staticmethod
    def _derive(password, salt):
        # The envelope carries no attacker-controlled KDF cost parameters.
        return bytearray(argon2id.kdf(SecretBox.KEY_SIZE, password, salt,
                                    opslimit=KDF_OPSLIMIT, memlimit=KDF_MEMLIMIT))

    def _read_envelope(self):
        try:
            if self.path.is_symlink():
                raise ValueError("Linked vaults are not supported")
            if not stat.S_ISREG(self.path.stat().st_mode):
                raise ValueError("Invalid vault type")
            with self.path.open("rb") as stream:
                metadata = os.fstat(stream.fileno())
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_ENVELOPE_BYTES:
                    raise ValueError("Invalid vault size or type")
                envelope = stream.read(MAX_ENVELOPE_BYTES + 1)
            minimum = (len(_MAGIC) + argon2id.SALTBYTES + SecretBox.NONCE_SIZE
                       + SecretBox.MACBYTES + 2)
            if not minimum <= len(envelope) <= MAX_ENVELOPE_BYTES or not envelope.startswith(_MAGIC):
                raise ValueError("Invalid or unsupported vault")
            return envelope
        except (OSError, ValueError) as exc:
            raise PortableStoreUnlockError("Portable settings are unreadable or unsupported") from exc

    def read(self):
        with self._mutex:
            self._require_unlocked()
            return _decode(_encode({key: value for key, value in self._data.items() if key != _GROUP_STATE}))

    def write(self, value):
        with self._mutex:
            self._require_unlocked()
            value = _decode(_encode(value))
            if _GROUP_STATE in value:
                raise ValueError('Group state is not a settings field')
            if _GROUP_STATE in self._data:
                value[_GROUP_STATE] = self._data[_GROUP_STATE]
            encoded = _encode_vault(value)
            self._save(encoded, self._key, self._salt)
            self._data = _decode_vault(encoded)

    def read_group_state(self, name):
        with self._mutex:
            self._require_unlocked()
            groups = self._data.get(_GROUP_STATE, {})
            if not isinstance(groups, dict):
                raise ValueError('Portable group state is invalid')
            value = groups.get(name)
            return None if value is None else _decode(_encode(value, MAX_GROUP_BYTES), MAX_GROUP_BYTES)

    def write_group_state(self, name, value):
        with self._mutex:
            self._require_unlocked()
            if name not in ('journal', 'permissions', 'identity', 'audio-approvals', 'setup-once', 'speaker-mutes'):
                raise ValueError('Unknown portable group store')
            updated = _decode_vault(_encode_vault(self._data))
            updated.setdefault(_GROUP_STATE, {})[name] = _decode(_encode(value, MAX_GROUP_BYTES), MAX_GROUP_BYTES)
            encoded = _encode_vault(updated)
            self._save(encoded, self._key, self._salt)
            self._data = _decode_vault(encoded)

    def _save(self, encoded, key, salt, create=False):
        envelope = _MAGIC + salt + bytes(SecretBox(bytes(key)).encrypt(encoded))
        descriptor, temporary = tempfile.mkstemp(prefix=".beamer-vault-", suffix=".tmp",
                                                 dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(envelope)
                stream.flush()
                os.fsync(stream.fileno())
            if create:
                # Windows rename refuses an existing destination; POSIX rename replaces it.
                if os.name == "nt":
                    os.rename(temporary, self.path)
                else:
                    os.link(temporary, self.path)
            else:
                os.replace(temporary, self.path)
            if os.name != 'nt':
                directory = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _require_unlocked(self):
        if self._key is None:
            raise PortableStoreLockedError("Unlock portable settings before reading or saving")

    def lock(self):
        with self._mutex:
            if self._key is not None:
                self._key[:] = b"\x00" * len(self._key)
            self._key = self._salt = self._data = None
