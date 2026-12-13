"""Bounded canonical transcripts and cryptographic primitives for group introductions.

Each value is a one-byte type followed by a four-byte big-endian payload length.
Strings contain UTF-8, uint64 integers use minimal big-endian bytes (zero is 00),
booleans contain 00 or 01, lists concatenate values, and maps concatenate sorted
string keys and their values. These bytes are a protocol format, not JSON text.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets

from nacl.bindings import crypto_scalarmult, crypto_scalarmult_base
from nacl.exceptions import CryptoError
from nacl.signing import SigningKey, VerifyKey

from .protocol import hkdf_sha256

MAX_MESSAGE_BYTES = 16 * 1024
MAX_DEPTH = 24
_DOMAIN = b"beamer-group-v1/"


def encode(value) -> bytes:
    """Encode only the bounded, typed wire values; reject ambiguous Python types."""
    output = bytearray()

    def append(data):
        if len(output) + len(data) > MAX_MESSAGE_BYTES:
            raise ValueError("group message exceeds 16.384 KB")
        output.extend(data)

    def visit(item, depth):
        if depth > MAX_DEPTH:
            raise ValueError("group nesting limit exceeded")
        kind = type(item)
        if kind is bool:
            tag, payload = b"b", bytes([item])
        elif kind is int:
            if item < 0 or item.bit_length() > 64:
                raise ValueError("group integer is outside uint64")
            tag, payload = b"u", item.to_bytes(max(1, (item.bit_length() + 7) // 8), "big")
        elif kind is str:
            if len(item) > MAX_MESSAGE_BYTES - len(output) - 5:
                raise ValueError("group message exceeds 16.384 KB")
            try:
                payload = item.encode("utf-8")
            except UnicodeError as exc:
                raise ValueError("group string is not UTF-8") from exc
            tag = b"s"
        elif kind in (list, dict):
            # Even empty scalar values take five bytes; reject huge collections
            # before sorting keys or traversing their attacker-controlled contents.
            minimum = 10 if kind is dict else 5
            if len(item) * minimum > MAX_MESSAGE_BYTES - len(output) - 5:
                raise ValueError("group message exceeds 16.384 KB")
            start = len(output)
            append((b"m" if kind is dict else b"l") + bytes(4))
            if kind is dict:
                if any(type(key) is not str for key in item):
                    raise ValueError("group maps require string keys")
                for key in sorted(item):
                    visit(key, depth + 1)
                    visit(item[key], depth + 1)
            else:
                for entry in item:
                    visit(entry, depth + 1)
            output[start + 1:start + 5] = (len(output) - start - 5).to_bytes(4, "big")
            return
        else:
            raise ValueError("unsupported group value type")
        append(tag + len(payload).to_bytes(4, "big") + payload)

    visit(value, 0)
    return bytes(output)


def digest(value) -> str:
    return hashlib.sha256(encode(value)).hexdigest()


def _bytes32(value: bytes) -> bytes:
    if type(value) is not bytes or len(value) != 32:
        raise ValueError("expected a 32-byte key")
    return value


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _read_b64(value: str, size: int) -> bytes:
    if type(value) is not str or len(value) != 4 * ((size + 2) // 3):
        raise ValueError("invalid group base64 length")
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("invalid group base64") from exc
    if len(decoded) != size or _b64(decoded) != value:
        raise ValueError("noncanonical group base64")
    return decoded


def _domain(label: str) -> bytes:
    if type(label) is not str or not 0 < len(label) <= 64 or not label.isascii() or "\0" in label:
        raise ValueError("invalid group domain label")
    return _DOMAIN + label.encode("ascii") + b"\0"


def _body(body: dict) -> bytes:
    if type(body) is not dict:
        raise ValueError("group body must be a map")
    return encode(body)


def public_key(seed: bytes) -> str:
    return _b64(bytes(SigningKey(_bytes32(seed)).verify_key))


def sign(seed: bytes, label: str, body: dict) -> str:
    message = _domain(label) + _body(body)
    return _b64(SigningKey(_bytes32(seed)).sign(message).signature)


def verify(key: str, label: str, body: dict, signature: str) -> bool:
    """Malformed untrusted proofs and failed signatures both fail closed."""
    try:
        message = _domain(label) + _body(body)
        VerifyKey(_read_b64(key, 32)).verify(message, _read_b64(signature, 64))
    except (ValueError, CryptoError):
        return False
    return True


def new_ephemeral() -> tuple[bytes, str, str]:
    secret = secrets.token_bytes(32)
    return secret, _b64(crypto_scalarmult_base(secret)), _b64(secrets.token_bytes(32))


def derive(secret: bytes, remote_share: str, transcript: dict) -> tuple[str, bytes, bytes]:
    salt = hashlib.sha256(_body(transcript)).digest()
    scalar, point = _bytes32(secret), _read_b64(remote_share, 32)
    if int.from_bytes(point, "little") >= 2**255 - 19:
        raise ValueError("noncanonical X25519 share")
    try:
        shared = crypto_scalarmult(scalar, point)
    except CryptoError as exc:
        raise ValueError("invalid X25519 share") from exc
    if hmac.compare_digest(shared, bytes(32)):
        raise ValueError("all-zero X25519 result")
    token = hkdf_sha256(shared, salt, _DOMAIN + b"token")
    return (
        base64.urlsafe_b64encode(token).decode("ascii").rstrip("="),
        hkdf_sha256(shared, salt, _DOMAIN + b"initiator-confirm"),
        hkdf_sha256(shared, salt, _DOMAIN + b"responder-confirm"),
    )


def confirm(key: bytes, label: str, transcript: dict) -> str:
    message = _domain(label) + hashlib.sha256(_body(transcript)).digest()
    return _b64(hmac.new(_bytes32(key), message, hashlib.sha256).digest())
