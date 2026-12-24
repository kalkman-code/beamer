"""The link's wire, version 6 (WIRE.md is the specification): the handshake, the keys, the
frames, and a builder and a validator for every message, shared by both apps' initiator
(core/link.py) and responder (core/receiver.py).

A connection opens with one cleartext preamble each way: WIRE_MAGIC, the version byte, that side's
8-byte nonce prefix drawn fresh per connection, the pair's key id and an ephemeral X25519 share.
Each direction's key is HKDF-SHA256 over the pairing token and the X25519 result, bound to both
preambles and the direction, so a recording cannot be read later even by someone who learns the
token. Every frame after that is a 4-byte big-endian length, a 4-byte big-endian counter, then
ChaCha20-Poly1305 ciphertext with its tag; the nonce is prefix + counter, each side counting its
own frames from 1, and the receiver rejects any counter that is not the next one.

Version 5 (Beamer 1.4.x) is no longer spoken. Its preamble is still read far enough to refuse it
in words the older peer shows (the short reply); core/tests/v5_link.py keeps a frozen copy for the
vector replay and the refusal tests.
"""

import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import os
import re
import socket
import struct
import threading
import time
import unicodedata
import zlib

from nacl.bindings import (
    crypto_aead_chacha20poly1305_ietf_ABYTES,
    crypto_aead_chacha20poly1305_ietf_decrypt,
    crypto_aead_chacha20poly1305_ietf_encrypt,
    crypto_scalarmult,
    crypto_scalarmult_base,
)
from nacl.exceptions import CryptoError
from core import feature_flags
from core.response_time import MAX_RESPONSE_MS

HEADER_SIZE = 4
COUNTER_SIZE = 4
NONCE_PREFIX_SIZE = 8
MAX_COUNTER = 0xFFFFFFFF
# Wire constant, deliberately kept as the pre-rename name: changing it would break an existing
# pairing and a mixed-version pair for no gain.
WIRE_MAGIC = b"BEAMY"
# 6: the key id and an ephemeral X25519 share in the preamble, keys with forward secrecy (1.5.0).
# 5 (1.4.1 to 1.4.x) keyed each connection from the token and both prefixes only.
LINK_VERSION = 6

# Both ports sit below 49152 on purpose. Windows and macOS both hand out 49152-65535 as
# ephemeral ports, and Windows lets WinNAT reserve whole 100-port blocks from that range that
# move on every reboot: one landed on the old 51820 and the receiver could not bind at all,
# while the PC's outward link carried on working, so input went one way only. Nothing is
# handed out below 49152, so the port a user pairs on stays theirs.
DEFAULT_PORT = 24820
PAIRING_PORT = 24821
# What DEFAULT_PORT used to be. A config still carrying it was never chosen by
# anyone, so it is migrated rather than honoured; a port a user picked is left alone.
LEGACY_DEFAULT_PORT = 51820
KEY_INFO = b"beamer-frames"
CLIPBOARD_MAX_BYTES = 256 * 1024
# The clipboard goes out ahead of the focus message on every switch, sealed as one frame and
# buffered whole on both sides, so the image cap is a bound on how late the switch lands, not on
# bandwidth. A full-screen grab of a 3456x2234 Retina display measured 2.9MB as PNG;
# 8MB covers that with room for a busier desktop, and as a base64 frame (~10.7MB) it is about
# 0.1s on wired gigabit and half a second on decent Wi-Fi. Beyond it the text still goes.
CLIPBOARD_IMAGE_MAX_BYTES = 8 * 1024 * 1024
CLIPBOARD_IMAGE_PNG = "png"
# What a PNG may decode to, checked from its bytes first (png_fits): 2^25 pixels holds an 8K screen
# (7680x4320 is 33,177,600) and is 128 MiB as 8-bit RGBA, 256 MiB at 16 bits a channel, where a
# few compressed megabytes could otherwise claim gigabytes. Metadata a decoder inflates (colour profiles, compressed text) is held
# to 4 MiB in all; a real colour profile is a few kilobytes.
PNG_MAX_SIDE = 16384
PNG_MAX_PIXELS = 2**25
PNG_METADATA_MAX_BYTES = 4 * 1024 * 1024
# The largest sealed frame either end accepts. It must hold the biggest clipboard message -- an
# 8MB image is ~10.7MB as base64, beside up to 256KB of text -- because the clipboard also travels
# back on the reply stream. A 1MB cap there dropped the link on every return with a screenshot on
# the clipboard.
MAX_FRAME_BYTES = 16 * 1024 * 1024
# A frame arrives whole within this of its first length byte, or the link ends (WIRE.md section 2,
# frames): liveness alone lets a peer that sends a byte a second hold a 16 MiB read open for days.
FRAME_COMPLETE_SECONDS = 30.0
# A message that is not a clipboard fits in far less. The largest is `text`: 4096 bytes of UTF-8,
# which as JSON escapes is at most 6 bytes a character, about 24 KiB; hello, welcome, settings,
# focus and paired are each a few KiB at most. A frame over this from a peer that may not send a
# clipboard is authenticated, so the counter stays in step, but never parsed.
SMALL_MESSAGE_BYTES = 64 * 1024
# The first frame each way is a hello or a welcome of a few dozen bytes. Anything larger before
# authentication is not a Beamer, so it is refused before it is read.
HELLO_MAX_BYTES = 4096
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

MSG_HELLO = "hello"
MSG_WELCOME = "welcome"
MSG_PING = "ping"
MSG_KEYDOWN = "keydown"
MSG_KEYUP = "keyup"
MSG_GAMEPAD = "gamepad_state"
GAMEPAD_CAPABILITY = "gamepad_v1"
MSG_MOUSEMOVE = "mousemove"
MSG_MOUSEDOWN = "mousedown"
MSG_MOUSEUP = "mouseup"
MSG_SCROLL = "scroll"
MSG_ACK = "ack"
MSG_CLIPBOARD = "clipboard"
MSG_FOCUS = "focus"
MSG_GESTURE = "gesture"
MSG_SWITCH = "switch"
MSG_ARRANGEMENT = "arrangement"
MSG_SETTINGS = "settings"
MSG_DESKTOP_ACTION = "desktop_action"
DESKTOP_ACTION_CAPABILITY = "desktop_actions_v1"
# A driven Windows PC says why it sent its driver home (core/input_blocked.py).
INPUT_BLOCKED_CAPABILITY = "input_blocked_v1"
DISPLAY_PEER_CAPABILITY = "display_peer_v1"
HEADLESS_DISPLAY_CAPABILITY = "headless_display_v1"
MSG_FILE = "file"
FILE_CAPABILITY = "files_v1"
FILE_V2_CAPABILITY = "files_v2"
MSG_FILE_DRAG = "file_drag"
FILE_DRAG_CAPABILITY = "file_drag_v1"
# Every drag gate shares this: files_v2 is a transport speed the budget may drop.
FILE_DRAG_REQUIRED = (FILE_CAPABILITY, FILE_DRAG_CAPABILITY)
FILE_FRAME_BYTES = 48 * 1024
FILE_CHUNK_BYTES = 16 * 1024
FILE_V2_FRAME_BYTES = 256 * 1024
FILE_V2_CHUNK_BYTES = 64 * 1024
FILE_V2_WINDOW_BYTES = 256 * 1024
FILE_KINDS = frozenset({"offer", "manifest", "manifest_ack", "ready", "chunk", "ack",
                        "finish", "complete", "resume", "reject", "error", "cancel"})
FILE_DRAG_KINDS = frozenset({"begin", "ready", "drop", "cancel"})
FILE_DRAG_FRAME_BYTES = 512

MSG_IDENTIFY_SCREENS = "identify_screens"
MSG_POINTER_STYLE = "pointer_style"

# System trackpad gestures. The Mac classifies one at the end of the movement and sends a
# single message; the name is the finger motion, not its meaning, so the receiver decides
# what a swipe does and Windows' own touchpad settings apply when it can inject a real one.
GESTURE_SWIPE_UP = "swipe_up"
GESTURE_SWIPE_DOWN = "swipe_down"
GESTURE_SWIPE_LEFT = "swipe_left"
GESTURE_SWIPE_RIGHT = "swipe_right"
GESTURE_SPREAD = "spread"
GESTURE_PINCH = "pinch"
GESTURE_NAMES = frozenset(
    {
        GESTURE_SWIPE_UP,
        GESTURE_SWIPE_DOWN,
        GESTURE_SWIPE_LEFT,
        GESTURE_SWIPE_RIGHT,
        GESTURE_SPREAD,
        GESTURE_PINCH,
    }
)

class ProtocolError(Exception):
    pass


class ConnectionClosed(Exception):
    pass


class AuthenticationError(ProtocolError):
    """A frame failed authentication: the peer does not hold the shared token,
    or the stream was tampered with. Deliberately carries nothing else."""

    def __init__(self):
        super().__init__("frame failed authentication")


class VersionMismatch(ProtocolError):
    """The peer's preamble named another wire version. `peer_version` is None
    when the peer sent no preamble at all -- an older Beamer that opened with a
    length-prefixed cleartext frame instead."""

    def __init__(self, peer_version, expected=LINK_VERSION):
        super().__init__(f"peer speaks wire version {peer_version!r}, expected {expected}")
        self.peer_version = peer_version


def hkdf_sha256(key_material: bytes, salt: bytes, info: bytes) -> bytes:
    """HKDF-SHA256 (RFC 5869) for one 32-byte block, the only length either key needs."""
    extracted = hmac.new(salt, key_material, hashlib.sha256).digest()
    return hmac.new(extracted, info + b"\x01", hashlib.sha256).digest()


def local_socket_address(sock):
    """Local address of a connected socket, or empty when unavailable."""
    try:
        return str(sock.getsockname()[0])
    except (AttributeError, OSError, IndexError, TypeError):
        return ''


def send_msg(sock: socket.socket, session, msg: dict) -> None:
    with session.send_lock:
        sock.sendall(session.seal(msg))


def legacy_frame(msg: dict) -> bytes:
    """The pre-v4 cleartext framing, kept only so an older peer can be told to
    update in words it understands rather than left waiting on silence."""
    body = json.dumps(msg).encode("utf-8")
    return struct.pack(">I", len(body)) + body


def _recv_exact(sock: socket.socket, n: int, deadline: float = None, idle: float = None, trace=None) -> bytes:
    """`deadline` is a time.monotonic() moment the whole read must finish by.
    A socket timeout alone bounds each recv, not the read: a peer sending one
    byte every few seconds would hold a handshake open for as long as it
    liked. Past the deadline this raises socket.timeout like a quiet peer.
    `idle`, when given, still bounds each recv."""
    chunks = []
    remaining = n
    while remaining > 0:
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise socket.timeout("deadline passed while reading")
            sock.settimeout(left if idle is None else min(left, idle))
        chunk = sock.recv(remaining) if trace is None else trace.recv(sock, remaining)
        if not chunk:
            raise ConnectionClosed("socket closed while reading")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def recv_msg(sock: socket.socket, session, limit: int = MAX_FRAME_BYTES, deadline: float = None) -> dict:
    """`limit` is the most a frame may claim before it is read. The receiver
    passes HELLO_MAX_BYTES for the first frame: until that frame's tag has
    been checked the peer has proved nothing, so it must not be able to make
    this side buffer a clipboard-sized frame per connection. `deadline`
    bounds the whole read the same way, for the same reason."""
    return session.open(recv_frame(sock, limit, deadline))


def recv_frame(sock: socket.socket, limit: int = MAX_FRAME_BYTES, deadline: float = None, trace=None) -> bytes:
    """One frame as it came, after its length (held to `limit`) and before it is opened. Without a
    `deadline` the wait for the frame's first byte is the socket's own timeout (the link's
    liveness), and the frame then has FRAME_COMPLETE_SECONDS from that byte to arrive whole
    (WIRE.md section 2, frames), each read still bounded by that timeout."""
    if deadline is not None:
        header = _recv_exact(sock, HEADER_SIZE, deadline, trace=trace)
        (length,) = struct.unpack(">I", header)
        if length < 1 or length > limit:
            raise ProtocolError(f"invalid message length: {length}")
        return _recv_exact(sock, length, deadline, trace=trace)
    idle = sock.gettimeout()
    first = _recv_exact(sock, 1, trace=trace)
    deadline = time.monotonic() + FRAME_COMPLETE_SECONDS
    try:
        header = first + _recv_exact(sock, HEADER_SIZE - 1, deadline, idle, trace=trace)
        (length,) = struct.unpack(">I", header)
        if length < 1 or length > limit:
            raise ProtocolError(f"invalid message length: {length}")
        return _recv_exact(sock, length, deadline, idle, trace=trace)
    finally:
        try:
            sock.settimeout(idle)
        except OSError:
            pass  # closed meanwhile by another thread: what the read raised is the news


def ping_msg(probe=None, echo=None, disk_usage=None, disk_usage_age_ms=None, rtt_ms=None) -> dict:
    """Sent by the sender while idle so a dead connection is detected quickly.
    Carries no `seq` and must never be recorded as a processed input event. Probe fields are
    optional so older peers retain the original empty ping."""
    data = {}
    if probe is not None:
        data["probe"] = probe
    if echo is not None:
        data["echo"] = echo
    if rtt_ms is not None:
        data["rtt_ms"] = rtt_ms
    if disk_usage is not None:
        data["disk_usage"] = dict(disk_usage)
    if disk_usage_age_ms is not None:
        data["disk_usage_age_ms"] = disk_usage_age_ms
    return {"type": MSG_PING, "data": data}


def read_ping(message):
    """Validated optional ping metadata, or None for a different or malformed message."""
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_PING:
        return None
    data = parsed[1]
    if "probe" in data and "echo" in data:
        return None
    result = {}
    for field in ("probe", "echo"):
        if field in data:
            value = data[field]
            if not _int(value, 1, 2**31 - 1):
                return None
            result[field] = value
    if "rtt_ms" in data:
        value = data["rtt_ms"]
        if not _int(value, 0, MAX_RESPONSE_MS):
            return None
        result["rtt_ms"] = value
    if "disk_usage" in data:
        from core.disk_usage import validate
        usage = validate(data["disk_usage"])
        if usage is None:
            return None
        result["disk_usage"] = usage
    if 'disk_usage_age_ms' in data:
        if 'disk_usage' not in result or not _int(data['disk_usage_age_ms'], 0, 90000):
            return None
        result['disk_usage_age_ms'] = data['disk_usage_age_ms']
    return result


def scroll_msg(dy, dx=0.0, mode: str = "line", seq: int = None, *, phase=0, momentum=0) -> dict:
    """Scroll event. `mode` is "pixel" for continuous trackpad deltas (float
    px) or "line" for discrete wheel clicks. `dx` and `mode` are optional on
    receive for backward tolerance: a missing `dx` means 0, a missing `mode`
    means "line"."""
    data = {"dy": dy, "dx": dx, "mode": mode}
    if phase or momentum:
        data.update(phase=phase, momentum=momentum)
    return _with_seq(MSG_SCROLL, data, seq)


def clipboard_msg(text: str = None, image: bytes = None) -> dict:
    """Whatever was on the clipboard at the switch: `text`, and an optional PNG under `image`
    (base64) with `image_format` naming it. Each key is omitted when absent (WIRE.md section 3)."""
    data = {}
    if text is not None:
        data["text"] = text
    if image is not None:
        data["image"] = base64.b64encode(image).decode("ascii")
        data["image_format"] = CLIPBOARD_IMAGE_PNG
    return {"type": MSG_CLIPBOARD, "data": data}


def clipboard_image(data) -> bytes:
    """The PNG bytes carried by a clipboard message's `data`, or None when
    there is no image or it is not usable: an unknown format, base64 that
    does not decode, bytes that do not start as a PNG, or more than
    CLIPBOARD_IMAGE_MAX_BYTES. Never raises; the clipboard must never break
    a switch, so junk is dropped here rather than surfaced."""
    if not isinstance(data, dict) or data.get("image_format") != CLIPBOARD_IMAGE_PNG:
        return None
    encoded = data.get("image")
    # Length check before decoding, so an oversized payload costs no decode.
    if not isinstance(encoded, str) or len(encoded) > CLIPBOARD_IMAGE_MAX_BYTES * 4 // 3 + 4:
        return None
    try:
        image = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return None
    return image if png_fits(image) else None


def png_fits(image, max_bytes=CLIPBOARD_IMAGE_MAX_BYTES) -> bool:
    """Whether a clipboard image may be sent, or set where something will decode it (WIRE.md
    section 3), judged from its bytes alone: at most `max_bytes` (the legacy message's
    CLIPBOARD_IMAGE_MAX_BYTES; clipboard_v2 passes its own larger cap); the PNG signature,
    then IHDR, whole, with each side 1 to PNG_MAX_SIDE pixels and PNG_MAX_PIXELS in all; every
    chunk inside the file, up to IEND; and the metadata a decoder inflates (iCCP, zTXt, a
    compressed iTXt) at most PNG_METADATA_MAX_BYTES in all. Nothing here touches the pixels: a PNG of a few
    megabytes can decode to gigabytes, and these bounds are what keeps that from happening."""
    if not isinstance(image, (bytes, bytearray)) or len(image) > max_bytes or not image.startswith(PNG_SIGNATURE):
        return False
    at, budget = len(PNG_SIGNATURE), PNG_METADATA_MAX_BYTES
    while at + 12 <= len(image):
        length, kind = struct.unpack_from(">I4s", image, at)
        data_at = at + 8
        if data_at + length + 4 > len(image):
            return False
        data = bytes(image[data_at:data_at + length])
        if at == len(PNG_SIGNATURE):
            if kind != b"IHDR" or length != 13:
                return False
            width, height = struct.unpack_from(">II", data)
            if not (1 <= width <= PNG_MAX_SIDE and 1 <= height <= PNG_MAX_SIDE) or width * height > PNG_MAX_PIXELS:
                return False
        elif kind in (b"IHDR", b"acTL", b"fcTL", b"fdAT"):
            # A clipboard image is a still with one header: these would claim sizes unchecked.
            return False
        elif kind in (b"iCCP", b"zTXt", b"iTXt"):
            budget = _inflated_within(_png_compressed(kind, data), budget)
            if budget is None:
                return False
        elif kind == b"IEND":
            return True
        at = data_at + length + 4
    return False


def _png_compressed(kind: bytes, data: bytes):
    """The zlib stream inside an iCCP, zTXt or compressed iTXt, False for an uncompressed iTXt,
    or None when the chunk is not shaped as the PNG specification says."""
    name_end = data.find(b"\x00")
    if name_end < 0:
        return None
    if kind != b"iTXt":
        return data[name_end + 2:]
    flag = data[name_end + 1:name_end + 2]
    if flag == b"\x00":
        return False
    language_end = data.find(b"\x00", name_end + 3)
    translated_end = data.find(b"\x00", language_end + 1) if language_end >= 0 else -1
    return data[translated_end + 1:] if flag == b"\x01" and translated_end >= 0 else None


def _inflated_within(stream, budget):
    """What is left of `budget` once `stream` is inflated, or None when it would pass the budget
    or is not one whole zlib stream ending where the chunk does (not zlib, cut short, or with
    bytes after its end). Inflates at most one byte past the budget."""
    if stream is None:
        return None
    if stream is False:
        return budget
    inflater = zlib.decompressobj()
    try:
        inflated = inflater.decompress(stream, budget + 1)
    except zlib.error:
        return None
    if len(inflated) > budget or not inflater.eof or inflater.unused_data:
        return None
    return budget - len(inflated)


def settings_msg(data: dict) -> dict:
    """Same on all machines: whether it is on, its stamp and, while on, the shared values, as
    settings_sync.message_data builds them. Sent on every change while on and announced on every
    new connection. Profile registers use settings_sync.desk_message_data for a
    separate frame; older peers never receive that optional member."""
    return {"type": MSG_SETTINGS, "data": dict(data)}


def file_msg(kind: str, **data) -> dict:
    """A bounded files_v1/files_v2 control or chunk frame; authenticated transport is still required."""
    message = {"type": MSG_FILE, "data": dict(data, kind=kind)}
    if read_file(message, max_frame_bytes=FILE_V2_FRAME_BYTES) is None:
        raise ValueError("invalid file message")
    return message


def json_nesting_fits(value):
    """Bound container nesting independently of the interpreter's JSON recursion policy."""
    stack = [iter((value,))]
    while stack:
        try:
            child = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        if isinstance(child, (dict, list, tuple)):
            if len(stack) > 64:
                return False
            stack.append(iter(child.values() if isinstance(child, dict) else child))
    return True


def read_file(message, max_frame_bytes: int = FILE_FRAME_BYTES):
    """The bounded file body, or None. Transfer-state validation lives in file_transfer."""
    if (not isinstance(message, dict) or getattr(message, "malformed", False)
            or message.get("type") != MSG_FILE):
        return None
    data = message.get("data")
    if (not isinstance(data, dict) or not isinstance(data.get("kind"), str)
            or data["kind"] not in FILE_KINDS or not isinstance(data.get("id"), str)
            or re.fullmatch(r"[0-9a-f]{32}", data["id"]) is None
            or not json_nesting_fits(message)):
        return None
    try:
        # Include the AEAD tag, counter and length prefix in the frame budget.
        if (data["kind"] == "chunk" and set(message) == {"type", "data"}
                and set(data) == {"kind", "id", "offset", "bytes"}
                and type(data.get("offset")) is int and data["offset"] >= 0
                and isinstance(data.get("bytes"), str) and data["bytes"].isascii()
                and '"' not in data["bytes"] and "\\" not in data["bytes"]):
            b64 = data["bytes"]
            pad = 2 if b64.endswith("==") else 1 if b64.endswith("=") else 0
            if (len(b64) // 4) * 3 - pad > 128 * 1024:
                return None
            wire_len = 109 + len(str(data["offset"])) + len(b64) + 24
        else:
            wire_len = len(json.dumps(message).encode("utf-8")) + 24
        if wire_len > max_frame_bytes:
            return None
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return None
    return dict(data)


def file_drag_msg(kind: str, ident: str) -> dict:
    message = {"type": MSG_FILE_DRAG, "data": {"kind": kind, "id": ident}}
    if read_file_drag(message) is None:
        raise ValueError("invalid file drag message")
    return message


def read_file_drag(message):
    """Read the small, stateful file-drag signal; payload and transfer state live elsewhere."""
    if (not isinstance(message, dict) or set(message) != {"type", "data"}
            or message.get("type") != MSG_FILE_DRAG):
        return None
    data = message.get("data")
    if (not isinstance(data, dict) or set(data) != {"kind", "id"}
            or not isinstance(data.get("kind"), str) or data["kind"] not in FILE_DRAG_KINDS
            or not isinstance(data.get("id"), str)
            or re.fullmatch(r"[0-9a-f]{32}", data["id"]) is None):
        return None
    try:
        if len(json.dumps(message, ensure_ascii=True).encode("ascii")) + 24 > FILE_DRAG_FRAME_BYTES:
            return None
    except (ValueError, TypeError, UnicodeError):
        return None
    return dict(data)

def identify_screens_msg(displays: dict) -> dict:
    """One machine's map labels; optional on wire 6, sent only to capable peers."""
    return {"type": MSG_IDENTIFY_SCREENS, "data": {"displays": dict(displays)}}


def read_identify_screens(message):
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_IDENTIFY_SCREENS:
        return None
    displays = parsed[1].get("displays")
    if (not isinstance(displays, dict) or not 1 <= len(displays) <= 16
            or any(not isinstance(key, str) or _DISPLAY_KEY.fullmatch(key) is None
                   or type(number) is not int or not 1 <= number <= 16
                   for key, number in displays.items())
            or len(set(displays.values())) != len(displays)):
        return None
    return dict(displays)


def gesture_msg(name: str) -> dict:
    """One completed system gesture (a GESTURE_* name). Unknown message types are
    ignored by the receiver, so this needs no protocol version bump."""
    return {"type": MSG_GESTURE, "data": {"name": name}}


LINK_SALT = b"beamer-link-v6"
KEY_ID_INFO = b"beamer-key-id"
KEY_ID_SIZE = 16
MACHINE_ID_SIZE = 16
SHARE_SIZE = 32
TOKEN_SIZE = 32
PREAMBLE_HEAD_SIZE = len(WIRE_MAGIC) + 1
LINK_PREAMBLE_SIZE = PREAMBLE_HEAD_SIZE + NONCE_PREFIX_SIZE + KEY_ID_SIZE + SHARE_SIZE
SHORT_REPLY_SIZE = PREAMBLE_HEAD_SIZE + NONCE_PREFIX_SIZE
# The smallest frame: a counter and a tag around an empty plaintext.
MIN_FRAME_BYTES = COUNTER_SIZE + 1 + crypto_aead_chacha20poly1305_ietf_ABYTES

ROLE_INITIATOR = "initiator"
ROLE_RESPONDER = "responder"
# The direction byte in `info`: whose frames the key seals.
_DIRECTION = {ROLE_INITIATOR: 1, ROLE_RESPONDER: 2}

MSG_ACCEPT = "accept"
MSG_REFUSE = "refuse"
MSG_ACCEPTS = "accepts"
CROSSING_HOLD_CAPABILITY = "crossing_hold_v1"
MSG_CROSSING_HOLD = "crossing_hold"
MSG_CROSSING_HOLD_RESULT = "crossing_hold_result"
SHARED_POINTER_CAPABILITY = "shared_pointer_v1"
CAPS_CASE_CAPABILITY = "caps_case"
INPUT_LANGUAGE_CAPABILITY = "input_language"
CLIPBOARD_FILE_PASTE_CAPABILITY = "clipboard_file_paste"
# A peer that says this reads `resistance_px` up to MAX_RESISTANCE_PX; any other peer (Beamer 1.5.21
# and older) refuses a focus above LEGACY_MAX_RESISTANCE_PX as malformed, so it is sent at most that.
WIDE_RESISTANCE_CAPABILITY = "resistance_2000_v1"
MSG_SHARED_FOCUS = "shared_focus"
MSG_INPUT_LANGUAGE = "input_language"
MSG_PAIRED = "paired"
MSG_TEXT = "text"
INPUT_TYPES = frozenset({
    MSG_KEYDOWN, MSG_KEYUP, MSG_MOUSEMOVE, MSG_MOUSEDOWN, MSG_MOUSEUP,
    MSG_SCROLL, MSG_GESTURE, MSG_TEXT, MSG_GAMEPAD, MSG_INPUT_LANGUAGE,
})

ERROR_INVALID_HELLO = "invalid_hello"
ERROR_WRONG_ID = "wrong_id"
WELCOME_ERRORS = (ERROR_INVALID_HELLO, ERROR_WRONG_ID)
REFUSE_REASONS = ("owned", "not_allowed", "busy", "sent_home", "malformed")
INPUT_PERMISSIONS = ("accessibility", "remote_desktop", "input_sources")

PLATFORMS = ("macos", "windows", "linux", "ios", "android")
EDGES = ("left", "right", "top", "bottom")
BUTTONS = ("left", "right", "middle", "back", "forward")
SCROLL_MODES = ("pixel", "line")
SCROLL_PHASES_CAPABILITY = "scroll_phases_v1"

MAX_SAFE_INTEGER = 2**53 - 1
HELD_US_MAX = 2**31 - 1
SET_AT_MAX = 2**53 - 2
SET_AT_AHEAD = 86400
MAX_PEERS = 32
MAX_CAPS = 16
MAX_EXTENDED_CAPS = 64
SETUP_ONCE_CAPABILITY = "setup_once_v1"
MEDIA_SETUP_CAPABILITY = "media_setup_v1"
AUDIO_APPROVAL_CAPABILITY = "audio_approval_v1"
AUDIO_SWITCH_CAPABILITY = "audio_switch_v1"
WINDOWS_11_SOUND_CAPABILITY = "sound_needs_windows_11"
AUDIO_PLAY_ON_CAPABILITY = "audio_play_on_v1"
AUDIO_APPROVAL_PURPOSES = frozenset(("hear", "other"))
AUDIO_APPROVAL_SCOPE = "sound_and_mic_both_roles"
AUDIO_APPROVAL_TYPES = frozenset(
    "audio_approval_" + kind for kind in (
        "request", "accept", "decline", "expired", "permission_needed",
        "cancel", "ack", "revoke", "sync", "disabled", "check", "missing",
    )
)
AUDIO_STATUS_TYPES = frozenset(('audio_follows_status', 'audio_follows_highlight'))
AUDIO_SWITCH_TYPES = frozenset(('audio_switch_route', 'audio_switch_state'))
AUDIO_CONTROL_TYPES = (AUDIO_STATUS_TYPES | AUDIO_SWITCH_TYPES
                       | frozenset(('audio_offer', 'audio_accept', 'audio_stop', 'audio_route',
                                    'audio_mute', 'audio_device_change', 'audio_renew', 'audio_renew_accept')))
AUDIO_MESSAGE_TYPES = AUDIO_CONTROL_TYPES | AUDIO_APPROVAL_TYPES
AUDIO_ROWS = ('sound', 'mic')
# First actionable blocker, in priority order. Wire values are fixed codes, never native errors.
AUDIO_BLOCKERS = (
    'unsupported', 'approval_required', 'muted', 'play_on_here', 'paused', 'output_missing', 'mic_missing',
    'virtual_mic_missing', 'unsafe_sound_capture', 'pipewire_access', 'backend_unavailable',
    'sound_permission_required', 'sound_permission_denied', 'sound_permission_unavailable',
    'mic_permission_required', 'mic_permission_denied', 'mic_permission_unavailable',
    'mic_entitlement', 'playback_permission_denied', 'worker_failed',
)
_EXTENSION_ONLY_CAPABILITIES = frozenset((
    'screen_stills_v2',
    'audio_refusal_v1',
    AUDIO_APPROVAL_CAPABILITY,
    SETUP_ONCE_CAPABILITY,
    MEDIA_SETUP_CAPABILITY,
    AUDIO_SWITCH_CAPABILITY,
    WINDOWS_11_SOUND_CAPABILITY,
    AUDIO_PLAY_ON_CAPABILITY,
    SHARED_POINTER_CAPABILITY,
    CAPS_CASE_CAPABILITY,
    INPUT_LANGUAGE_CAPABILITY,
    CLIPBOARD_FILE_PASTE_CAPABILITY,
    WIDE_RESISTANCE_CAPABILITY,
))
MAX_NAME_CHARS = 48
MAX_ASCII_FIELD = 32
MAX_KEY_CHARS = 32
MOVE_MAX = 65535
MOTION_SAMPLES_MAX = 64
DEFAULT_RESISTANCE_PX = 120
MAX_RESISTANCE_PX = 2000
LEGACY_MAX_RESISTANCE_PX = 1000
TEXT_MAX_BYTES = 4096

_PLATFORM_SHAPE = re.compile(r"[a-z0-9_]{1,16}")
_HW_SHAPE = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")
_DISPLAY_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_PRINTABLE_ASCII = re.compile(r"[\x20-\x7e]+")
# A lone surrogate can only reach a parsed string through a \u escape: UTF-8 cannot carry one.
_SURROGATE_ESCAPE = re.compile(r"\\u[dD][89a-fA-F]")


class PreambleRefused(ProtocolError):
    """A version 6 preamble this side will not answer or go on from: another pair's key id, this
    side's own prefix back, or an ephemeral share that gives X25519's all-zero result."""


class NotAnObject(ProtocolError):
    """A frame opened, its tag and counter checked, but its plaintext is not a JSON object. On a
    later frame it ends the link like any ProtocolError; as the first frame to a responder it is
    the one failure answered, with `invalid_hello_v6()`, since only a token holder sealed it."""


class InvalidHello(ProtocolError):
    """The first frame opened but is not a valid `hello`: answered with `invalid_hello_v6()`."""


class InvalidWelcome(ProtocolError):
    """The first frame back opened but is not a valid `welcome`."""


class HelloRefused(ProtocolError):
    """The responder answered with an error `welcome`; `error` is `invalid_hello` or `wrong_id`."""

    def __init__(self, error):
        super().__init__(f"the peer refused this hello: {error}")
        self.error = error


def id_text(ident: bytes) -> str:
    """A machine id, a token or a QR secret as PAIRING.md's `b64`."""
    return base64.urlsafe_b64encode(bytes(ident)).decode("ascii").rstrip("=")


def _from_b64(text, size):
    """The bytes `text` spells, only when it is the one spelling `id_text` writes of `size` bytes."""
    if not isinstance(text, str) or not text.isascii():
        return None
    try:
        data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None
    if len(data) != size or id_text(data) != text:
        return None
    return data


def read_id(text):
    """A machine id's 16 bytes from its `b64`, or None: another length, another spelling, or all
    zero."""
    ident = _from_b64(text, MACHINE_ID_SIZE)
    return None if ident is None or ident == bytes(MACHINE_ID_SIZE) else ident


def peer_id_text(ident):
    """The wire text for a peer id held as bytes by Windows or text by macOS."""
    if isinstance(ident, str):
        if read_id(ident) is None:
            raise ValueError("peer id is not canonical wire text")
        return ident
    return id_text(ident)


def is_paired_token(token) -> bool:
    """Whether `token` has the shape pairing gives: the `b64` of 32 bytes, in its one spelling.
    Anything else is a typed token. The shape proves nothing about where a token came from (a
    user could type 43 "A"s); `linkable` is what decides whether an entry links."""
    return _from_b64(token, TOKEN_SIZE) is not None


def linkable(entry) -> bool:
    """Whether a peer entry may link, and so have a key id: its token was made by 1.5.0's pairing.
    An entry migrated from 1.4.x never links, whatever its token looks like, because 1.4.x kept
    no record of whether its token was paired or typed, and a key id is an offline test of its
    token (WIRE.md sections 1 and 2)."""
    return isinstance(entry, dict) and entry.get("from_1_4") is not True and is_paired_token(entry.get("token"))


def key_id(token: str) -> bytes:
    """The pair's key id: the first 16 bytes of HKDF over the token's text. Refused for a typed
    token, because a key id is an offline test of its token."""
    if not is_paired_token(token):
        raise ValueError("a typed token has no key id")
    return hkdf_sha256(token.encode("ascii"), LINK_SALT, KEY_ID_INFO)[:KEY_ID_SIZE]


def link_ikm(token: str, shared: bytes) -> bytes:
    """75 bytes for a token made by pairing: its 43 characters of text, then the X25519 result."""
    return token.encode("ascii") + bytes(shared)


def link_info(key_id_: bytes, prefix_i: bytes, prefix_r: bytes, share_i: bytes, share_r: bytes, direction: int) -> bytes:
    """111 bytes: label, version, key id, both prefixes and both shares in role order, direction."""
    parts = ((key_id_, KEY_ID_SIZE), (prefix_i, NONCE_PREFIX_SIZE), (prefix_r, NONCE_PREFIX_SIZE), (share_i, SHARE_SIZE), (share_r, SHARE_SIZE))
    if any(len(part) != size for part, size in parts) or direction not in (1, 2):
        raise ValueError("link_info takes fixed-size parts and a direction of 1 or 2")
    return KEY_INFO + bytes([LINK_VERSION]) + b"".join(bytes(part) for part, _ in parts) + bytes([direction])


def link_key(token, shared, key_id, prefix_i, prefix_r, share_i, share_r, direction) -> bytes:
    """The key for one direction of one link (WIRE.md section 2, the keys)."""
    return hkdf_sha256(link_ikm(token, shared), LINK_SALT, link_info(key_id, prefix_i, prefix_r, share_i, share_r, direction))


def _x25519_shared(secret: bytes, share: bytes) -> bytes:
    # libsodium refuses a low-order share itself; the zero check stands for any X25519 that
    # does not, since every low-order share gives zeros and nothing else does.
    try:
        shared = crypto_scalarmult(secret, share)
    except CryptoError:
        raise PreambleRefused("the peer's ephemeral share is of low order") from None
    if shared == bytes(SHARE_SIZE):
        raise PreambleRefused("the peer's ephemeral share is of low order")
    return shared


def split_preamble(data: bytes):
    """(prefix, key id, share) from a whole version 6 preamble."""
    data = bytes(data)
    if len(data) != LINK_PREAMBLE_SIZE or data[:PREAMBLE_HEAD_SIZE] != WIRE_MAGIC + bytes([LINK_VERSION]):
        raise ProtocolError("not a version 6 preamble")
    prefix_end = PREAMBLE_HEAD_SIZE + NONCE_PREFIX_SIZE
    key_id_end = prefix_end + KEY_ID_SIZE
    return data[PREAMBLE_HEAD_SIZE:prefix_end], data[prefix_end:key_id_end], data[key_id_end:]


def short_reply(prefix: bytes = None) -> bytes:
    """What a version 6 responder answers an older or newer preamble with: 14 bytes, no key id,
    which a version 5 Beamer reads as a newer peer."""
    return WIRE_MAGIC + bytes([LINK_VERSION]) + (os.urandom(NONCE_PREFIX_SIZE) if prefix is None else bytes(prefix))


def legacy_version_reply() -> bytes:
    """What a version 6 responder answers a Beamer from before version 4 with."""
    return legacy_frame({"type": MSG_WELCOME, "data": {"version": LINK_VERSION, "error": "version_mismatch"}})


def recv_link_preamble(sock: socket.socket, deadline: float = None) -> bytes:
    """A peer's whole version 6 preamble. Reads 6 bytes first, and raises VersionMismatch naming
    the peer's version (None for a Beamer from before version 4, which sent no preamble) before
    reading anything a version 6 peer would not have sent: after an older version's 6 bytes it
    reads only the 8 left of its 14."""
    head = _recv_exact(sock, PREAMBLE_HEAD_SIZE, deadline)
    if head[: len(WIRE_MAGIC)] != WIRE_MAGIC:
        raise VersionMismatch(None, LINK_VERSION)
    version = head[len(WIRE_MAGIC)]
    if version < LINK_VERSION:
        try:
            _recv_exact(sock, NONCE_PREFIX_SIZE, deadline)
        except (ConnectionClosed, OSError):
            pass
        raise VersionMismatch(version, LINK_VERSION)
    if version > LINK_VERSION:
        raise VersionMismatch(version, LINK_VERSION)
    return head + _recv_exact(sock, LINK_PREAMBLE_SIZE - PREAMBLE_HEAD_SIZE, deadline)


class Message(dict):
    """A parsed message. `malformed` is set when its text broke a rule JSON parsers disagree on
    (WIRE.md, Encodings): a byte order mark, NaN or an infinity, a repeated key, a lone surrogate.
    The offending value, where there is one, reads as MALFORMED, so a validator refuses the field;
    the flag makes the message as a whole malformed even where that field is one it ignores."""

    malformed = False


class _Malformed:
    def __repr__(self):
        return "MALFORMED"


MALFORMED = _Malformed()


def parse_message(plain: bytes) -> Message:
    """A frame's plaintext as a Message. Raises NotAnObject when it is not a JSON object at all,
    which ends the link (and, for the first frame, is answered `invalid_hello`)."""
    flags = []
    bom_end = 0
    while plain.startswith(b"\xef\xbb\xbf", bom_end):
        bom_end += 3
    if bom_end:
        flags.append("byte order mark")
        plain = plain[bom_end:]
    try:
        text = plain.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NotAnObject("message body is not UTF-8") from exc

    def constant(name):
        flags.append(name)
        return MALFORMED

    def number(text_):
        value = float(text_)
        if not math.isfinite(value):
            flags.append(text_)
            return MALFORMED
        return value

    def integer(text_):
        # Python refuses to parse an integer of thousands of digits; nothing here allows more than 16.
        if len(text_) > 32:
            flags.append("oversized integer")
            return MALFORMED
        return int(text_)

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                flags.append(key)
                value = MALFORMED
            result[key] = value
        return result

    try:
        value = json.loads(text, parse_constant=constant, parse_float=number, parse_int=integer, object_pairs_hook=pairs)
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise NotAnObject(f"malformed message body: {exc}") from exc
    if not isinstance(value, dict):
        raise NotAnObject("message body must be a JSON object")
    if _SURROGATE_ESCAPE.search(text):
        try:
            json.dumps(value, ensure_ascii=False, default=repr).encode("utf-8")
        except UnicodeEncodeError:
            flags.append("lone surrogate")
    message = Message(value)
    message.malformed = bool(flags)
    return message


def dumps_message(msg: dict) -> bytes:
    """A message as version 6 sends it: UTF-8, compact, never NaN, never a lone surrogate
    (either raises ValueError)."""
    return json.dumps(msg, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


class LinkSession:
    """One version 6 link's handshake and cipher state, for one role. Build a new one per link: it
    draws a fresh nonce prefix and ephemeral X25519 secret, and starts both counters at zero. The
    initiator sends `preamble()` first; the responder sends its own only after `accept_preamble`
    has taken the initiator's, because its prefix must differ from it and its share is useless
    before the other is checked. Neither key exists until then, and once they are made the
    ephemeral secret is dropped. `send_lock` serialises sealing, and send_msg holds it across the
    write too, so counters are never reused and frames reach the wire in counter order; `open` is
    expected to run on a single reader thread per link."""

    def __init__(self, token: str, role: str, prefix: bytes = None, secret: bytes = None):
        if role not in _DIRECTION:
            raise ValueError(f"role must be {ROLE_INITIATOR!r} or {ROLE_RESPONDER!r}")
        self._token = token
        self.prefix = os.urandom(NONCE_PREFIX_SIZE) if prefix is None else bytes(prefix)
        if len(self.prefix) != NONCE_PREFIX_SIZE:
            raise ValueError("nonce prefix must be 8 bytes")
        self.send_lock = threading.RLock()
        self._send_counter = 0
        self._send_key = None
        self.peer_prefix = None
        self._recv_key = None
        self._recv_counter = 0
        self.role = role
        self.key_id = key_id(token)
        self._secret = os.urandom(SHARE_SIZE) if secret is None else bytes(secret)
        if len(self._secret) != SHARE_SIZE:
            raise ValueError("an ephemeral secret is 32 bytes")
        self.share = crypto_scalarmult_base(self._secret)
        self.peer_share = None
        self._media_lock = threading.RLock()
        self._media_peer = None
        self._media_revoked = False
        self._media_channels = {}
        self._media_offers = {}
        self._automatic_audio_ids = {}
        self._automatic_audio_sent = 0
        self._automatic_audio_received = 0
        self._switch_audio_ids = {}
        self._switch_audio_sent = 0
        self._switch_audio_received = 0
        self._video = None
        self._headless_media = None
        self._media_renewals = {}

    def preamble(self) -> bytes:
        if self.role == ROLE_RESPONDER and self.peer_prefix is None:
            raise ProtocolError("the responder answers the initiator's preamble, never goes first")
        return WIRE_MAGIC + bytes([LINK_VERSION]) + self.prefix + self.key_id + self.share

    def accept_preamble(self, data: bytes) -> None:
        if self.peer_prefix is not None:
            raise ProtocolError("second preamble on one connection")
        if self._secret is None:
            raise ProtocolError("this session refused a preamble; build a new one")
        try:
            peer_prefix, peer_key_id, peer_share = split_preamble(data)
            if not hmac.compare_digest(peer_key_id, self.key_id):
                raise PreambleRefused("the peer's preamble names another pair's key id")
            if self.role == ROLE_RESPONDER:
                while self.prefix == peer_prefix:
                    self.prefix = os.urandom(NONCE_PREFIX_SIZE)
            elif peer_prefix == self.prefix:
                raise PreambleRefused("the peer sent this side's own nonce prefix back")
            shared = _x25519_shared(self._secret, peer_share)
        finally:
            self._secret = None
        if self.role == ROLE_INITIATOR:
            order = (self.prefix, peer_prefix, self.share, peer_share)
        else:
            order = (peer_prefix, self.prefix, peer_share, self.share)
        sending = _DIRECTION[self.role]
        with self.send_lock:
            self._send_key = link_key(self._token, shared, self.key_id, *order, sending)
        self._recv_key = link_key(self._token, shared, self.key_id, *order, 3 - sending)
        self.peer_share = peer_share
        self.peer_prefix = peer_prefix

    def seal(self, msg: dict) -> bytes:
        return self.seal_raw(dumps_message(msg))

    def bind_media_peer(self, own_id: bytes, peer_id: bytes) -> None:
        """Called only after PeerBook.admit accepts the authenticated hello/welcome."""
        if any(not isinstance(ident, bytes) or len(ident) != 16 or ident == bytes(16)
               for ident in (own_id, peer_id)) or own_id == peer_id:
            raise ValueError('media requires two distinct machine ids')
        with self._media_lock:
            if self._media_revoked or self._recv_counter == 0:
                raise ProtocolError('media requires an authenticated live link')
            if self._media_peer is not None and self._media_peer != (own_id, peer_id):
                raise ProtocolError('media peer cannot change on one link')
            self._media_peer = own_id, peer_id

    def audio_channel(self, stream: bytes, *, sending: bool, endpoint, clock=time.monotonic,
                      control_route=None, switch_route=None):
        """Export a revocable audio handle, never raw keys. Control must authorise the endpoint.

        Directional link keys already bind the full ephemeral handshake transcript.
        HKDF adds a separate domain, ordered peer ids and stream id. Remember used ids
        even after revocation: recreating a handle would reset its nonce/replay state.
        """
        from core.audio_wire import AudioChannel
        if not isinstance(stream, bytes) or len(stream) != 16 or stream == bytes(16) or type(sending) is not bool:
            raise ValueError('invalid audio stream or direction')
        if switch_route is not None and not feature_flags.AUDIO_SWITCH_ENABLED:
            raise ValueError('standalone audio is disabled')
        if control_route is not None and switch_route is not None:
            raise ValueError('control_route and switch_route are mutually exclusive')
        with self._media_lock:
            if self._media_revoked or self._media_peer is None:
                raise ProtocolError('media requires an admitted live peer')
            own, peer = self._media_peer
            ident = stream, sending
            if control_route is None and switch_route is None:
                if ident in self._media_channels or self._legacy_audio_count() - int(
                        sending and stream in self._media_offers) >= 8:
                    raise ProtocolError('audio stream reused or link channel budget exhausted')
            elif control_route is not None:
                serial = _automatic_audio_serial(stream)
                if (ident in self._media_channels or len(self._automatic_audio_ids) >= 8
                        or (sending and self._automatic_audio_ids.get(ident) != control_route)
                        or (not sending and (serial <= self._automatic_audio_received
                                             or serial % 2 != int(peer > own)))):
                    raise ProtocolError('automatic audio stream reused or channel budget exhausted')
                if not sending:
                    self._automatic_audio_received = serial
                    self._automatic_audio_ids[ident] = control_route
            else:
                serial = _switch_audio_serial(stream)
                if (ident in self._media_channels or len(self._switch_audio_ids) >= 8
                        or (sending and self._switch_audio_ids.get(ident) != switch_route)
                        or (not sending and (serial <= self._switch_audio_received
                                             or serial % 2 != int(peer > own)))):
                    raise ProtocolError('switch audio stream reused or channel budget exhausted')
                if not sending:
                    self._switch_audio_received = serial
                    self._switch_audio_ids[ident] = switch_route
            source, destination = (own, peer) if sending else (peer, own)
            base = self._send_key if sending else self._recv_key
            if control_route is not None:
                domain = b'beamer-automatic-audio-v1\0' + control_route.to_bytes(8, 'big')
            elif switch_route is not None:
                domain = b'beamer-audio-switch-v1\0' + switch_route.to_bytes(8, 'big')
            else:
                domain = b'beamer-audio-v1\0'
            key = hkdf_sha256(base, LINK_SALT, domain + source + destination + stream)
            channel = AudioChannel(key, stream, source, destination, sending, endpoint, self._media_lock, clock)
            self._media_channels[ident] = channel
            return channel

    def revoke_media(self) -> None:
        with self._media_lock:
            self._media_revoked = True
            self._media_offers.clear()
            self._media_renewals.clear()
            cleanup_error = None
            for channel in (*self._media_channels.values(), self._video, self._headless_media):
                if channel is not None:
                    try:
                        channel.revoke()
                    except Exception as error:
                        cleanup_error = cleanup_error or error
            if cleanup_error is not None:
                raise cleanup_error

    def video_session(self, own_caps, peer_caps, *, clock=time.monotonic):
        """Trusted controller API; neither requests nor hellos start screen sharing."""
        from core.video_contract import supported
        from core.video_wire import _VideoSession
        with self._media_lock:
            if (self._media_revoked or self._media_peer is None
                    or not supported(own_caps) or not supported(peer_caps)):
                raise ValueError('video requires admitted peers and mutual capability')
            if self._video is None:
                self._video = _VideoSession(self, clock)
            return self._video

    def headless_media_session(self, own_caps, peer_caps, *, clock=time.monotonic):
        """Trusted controller API for headless display media; capability is never auto-added."""
        from core.headless_media import HeadlessMediaSession, supported
        with self._media_lock:
            required = (HEADLESS_DISPLAY_CAPABILITY, DISPLAY_PEER_CAPABILITY, 'displays')
            if (self._media_revoked or self._media_peer is None
                    or any(not supported(caps) if capability == HEADLESS_DISPLAY_CAPABILITY
                           else not isinstance(caps, (list, tuple)) or capability not in caps
                           for caps in (own_caps, peer_caps) for capability in required)):
                raise ValueError('headless media requires admitted peers and mutual display capabilities')
            if self._headless_media is None:
                self._headless_media = HeadlessMediaSession(self, clock)
            return self._headless_media

    def read_headless_media_control(self, message, kind):
        """Validate one already-decrypted headless control message on its admitted link."""
        from core.headless_media import validate
        with self._media_lock:
            if self._media_revoked or self._media_peer is None or self._headless_media is None:
                raise ProtocolError('headless media control has no live admitted session')
            value = validate(message)
            if value['type'] != kind:
                raise ProtocolError('unexpected headless media control type')
            return value

    def _make_video_channel(self, offer, sending, address, clock):
        from core.video_wire import _VideoChannel
        with self._media_lock:
            if self._media_revoked or self._media_peer is None:
                raise ValueError('video link revoked')
            # The complete negotiated configuration is bound as well as the direction.
            binding = {k: offer[k] for k in sorted(offer) if k not in ('type', 'port')}
            context = json.dumps(binding, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
            base = self._send_key if sending else self._recv_key
            key = hkdf_sha256(base, LINK_SALT, b'beamer-video-v1\0' + context)
            return _VideoChannel(key, offer, sending, address, self._media_lock, clock)

    def _make_headless_media_channel(self, offer, sending, address, clock):
        from core import headless_media as hm
        from core.video_wire import _VideoChannel
        with self._media_lock:
            if self._media_revoked or self._media_peer is None:
                raise ValueError('headless media link revoked')
            binding = {key: offer[key] for key in sorted(offer) if key not in ('type', 'port')}
            context = json.dumps(binding, sort_keys=True, separators=(',', ':'),
                                 ensure_ascii=True).encode('ascii')
            base = self._send_key if sending else self._recv_key
            key = hkdf_sha256(base, LINK_SALT, b'beamer-headless-media-v1\0' + context)
            return _VideoChannel(key, offer, sending, address, self._media_lock, clock,
                                 policy=dict(hm.TRANSPORT_POLICY, contract=hm))

    def _legacy_audio_count(self):
        # Automatic and switch streams can be retired without forgetting their consumed serials.
        return (len(self._media_offers) + len(self._media_channels)
                - len(self._automatic_audio_ids) - len(self._switch_audio_ids))

    def retire_automatic_audio(self, ident):
        stream = read_id(ident)
        with self._media_lock:
            self._media_renewals.pop(stream, None)
            for sending in (True, False):
                key = stream, sending
                if self._automatic_audio_ids.pop(key, None) is not None:
                    if sending:
                        self._media_offers.pop(stream, None)
                    channel = self._media_channels.pop(key, None)
                    if channel is not None:
                        channel.revoke()

    def retire_switch_audio(self, ident):
        stream = read_id(ident)
        with self._media_lock:
            self._media_renewals.pop(stream, None)
            for sending in (True, False):
                key = stream, sending
                if self._switch_audio_ids.pop(key, None) is not None:
                    if sending:
                        self._media_offers.pop(stream, None)
                    channel = self._media_channels.pop(key, None)
                    if channel is not None:
                        channel.revoke()

    def audio_offer(self, stream: bytes, port: int, *, control_route=None, switch_route=None) -> dict:
        """Private extension; send over this session's encrypted control link only."""
        if switch_route is not None and not feature_flags.AUDIO_SWITCH_ENABLED:
            raise ProtocolError('standalone audio is disabled')
        if control_route is not None and switch_route is not None:
            raise ProtocolError('audio offer cannot set both control_route and switch_route')
        with self._media_lock:
            if self._media_revoked or self._media_peer is None:
                raise ProtocolError('audio offer requires an admitted live peer')
            own, peer = self._media_peer
            if control_route is not None:
                from core.audio_wire import STREAM_KIND_MIC, stream_kind
                self._automatic_audio_sent += 1
                tag = b'BMIC' if stream_kind(stream) == STREAM_KIND_MIC else b'BAUD'
                serial = 2 * self._automatic_audio_sent + int(own > peer)
                stream = tag + b'AUTO' + serial.to_bytes(8, 'big')
            elif switch_route is not None:
                from core.audio_wire import STREAM_KIND_MIC, stream_kind
                self._switch_audio_sent += 1
                tag = b'BMIC' if stream_kind(stream) == STREAM_KIND_MIC else b'BAUD'
                serial = 2 * self._switch_audio_sent + int(own > peer)
                stream = tag + b'SWCH' + serial.to_bytes(8, 'big')
            offer = dict(type='audio_offer', version=1, stream=id_text(stream),
                         source=id_text(own), destination=id_text(peer), port=port)
            if control_route is not None:
                offer['control_route'] = control_route
            elif switch_route is not None:
                offer['switch_route'] = switch_route
            _read_audio_control(offer, 'audio_offer')
            if control_route is not None:
                used = len(self._automatic_audio_ids)
            elif switch_route is not None:
                used = len(self._switch_audio_ids)
            else:
                used = self._legacy_audio_count()
            if (stream in self._media_offers or (stream, True) in self._media_channels or used >= 8):
                raise ProtocolError('audio offer reused or link budget exhausted')
            if control_route is not None:
                self._automatic_audio_ids[(stream, True)] = control_route
            elif switch_route is not None:
                self._switch_audio_ids[(stream, True)] = switch_route
            self._media_offers[stream] = offer.copy()
            return offer

    def accept_audio_offer(self, offer: dict, *, peer_host: str, port: int, clock=time.monotonic):
        """peer_host is the control socket's peer, never a host supplied by the offer."""
        stream, source, destination, peer_port = _read_audio_control(offer, 'audio_offer')
        with self._media_lock:
            if self._media_peer != (destination, source):
                raise ProtocolError('audio offer names another peer')
            accepted = dict(offer, type='audio_accept', port=port)
            _read_audio_control(accepted, 'audio_accept')
            channel = self.audio_channel(stream, sending=False, endpoint=(peer_host, peer_port),
                                         clock=clock, control_route=offer.get('control_route'),
                                         switch_route=offer.get('switch_route'))
            return channel, accepted

    def finish_audio_offer(self, offer: dict, accepted: dict, *, peer_host: str, clock=time.monotonic):
        stream, source, destination, _ = _read_audio_control(offer, 'audio_offer')
        other_stream, other_source, other_destination, port = _read_audio_control(accepted, 'audio_accept')
        with self._media_lock:
            if (self._media_offers.get(stream) != offer or self._media_peer != (source, destination)
                    or (other_stream, other_source, other_destination) != (stream, source, destination)
                    or offer.get('control_route') != accepted.get('control_route')
                    or offer.get('switch_route') != accepted.get('switch_route')):
                raise ProtocolError('audio acceptance does not match pending offer')
            channel = self.audio_channel(stream, sending=True, endpoint=(peer_host, port),
                                         clock=clock, control_route=offer.get('control_route'),
                                         switch_route=offer.get('switch_route'))
            del self._media_offers[stream]
            return channel

    def _audio_renew_channel(self, message, kind, sending):
        stream, source, destination, epoch = read_audio_renew(message, kind)
        if self._media_revoked or self._media_peer is None:
            raise ProtocolError('audio renewal requires an admitted live peer')
        own, peer = self._media_peer
        if (source, destination) != ((own, peer) if sending else (peer, own)):
            raise ProtocolError('audio renewal names another peer')
        channel = self._media_channels.get((stream, sending))
        if channel is None or epoch != channel.epoch + 1:
            raise ProtocolError('audio renewal has no matching live epoch')
        channel.live()
        return stream, channel, source, destination, epoch

    def audio_renew(self, stream):
        """Renew an existing authorised route; this API cannot create a stream."""
        from core import audio_wire
        with self._media_lock:
            channel = self._media_channels.get((stream, True))
            if channel is None or self._media_revoked or stream in self._media_renewals:
                raise ProtocolError('audio renewal unavailable or already pending')
            now = channel.live()
            source, destination = self._media_peer
            message = dict(type='audio_renew', version=1, stream=id_text(stream),
                           source=id_text(source), destination=id_text(destination), epoch=channel.epoch + 1)
            read_audio_renew(message, 'audio_renew')
            self._media_renewals[stream] = message.copy(), now + audio_wire.RENEW_REPLY_SECONDS
            return message

    def _install_audio_epoch(self, channel, stream, source, destination, epoch, sending):
        base = self._send_key if sending else self._recv_key
        binding = source + destination + stream + epoch.to_bytes(8, 'big')
        key = hkdf_sha256(base, LINK_SALT, b'beamer-audio-epoch-v1\0' + binding)
        wire_stream = hkdf_sha256(base, LINK_SALT, b'beamer-audio-stream-v1\0' + binding)[:16]
        channel.renew(key, wire_stream, epoch)

    def accept_audio_renew(self, message):
        with self._media_lock:
            stream, channel, source, destination, epoch = self._audio_renew_channel(message, 'audio_renew', False)
            self._install_audio_epoch(channel, stream, source, destination, epoch, False)
            return dict(message, type='audio_renew_accept')

    def finish_audio_renew(self, message):
        with self._media_lock:
            stream, channel, source, destination, epoch = self._audio_renew_channel(message, 'audio_renew_accept', True)
            pending = self._media_renewals.get(stream)
            if (pending is None or dict(message, type='audio_renew') != pending[0]
                    or channel.live() >= pending[1]):
                raise ProtocolError('audio renewal acceptance is unsolicited or late')
            self._install_audio_epoch(channel, stream, source, destination, epoch, True)
            del self._media_renewals[stream]

    def seal_raw(self, body: bytes) -> bytes:
        with self.send_lock:
            if self._send_key is None:
                raise ProtocolError("nothing is sealed before the peer's preamble")
            if self._send_counter >= MAX_COUNTER:
                raise ProtocolError("frame counter exhausted; reconnect")
            self._send_counter += 1
            counter = struct.pack(">I", self._send_counter)
            ciphertext = crypto_aead_chacha20poly1305_ietf_encrypt(body, None, self.prefix + counter, self._send_key)
        return struct.pack(">I", COUNTER_SIZE + len(ciphertext)) + counter + ciphertext

    def open(self, body: bytes) -> Message:
        return parse_message(self.open_raw(body))

    def open_raw(self, body: bytes) -> bytes:
        """The frame's plaintext, once its counter and tag check out."""
        if self._recv_key is None:
            raise ProtocolError("frame received before the peer's preamble")
        if len(body) <= COUNTER_SIZE:
            raise ProtocolError("frame too short")
        # PyNaCl takes bytes only; any other buffer is copied, and a non-buffer is a TypeError as it
        # always was, never a tag failure.
        body = bytes(memoryview(body))
        (counter,) = struct.unpack(">I", body[:COUNTER_SIZE])
        if counter != self._recv_counter + 1:
            raise ProtocolError("frame counter did not advance; replay rejected")
        sealed = body[COUNTER_SIZE:]
        # Shorter than a tag cannot authenticate, and PyNaCl would fail to size its output
        # buffer with a ValueError rather than refuse it, so it is refused here first.
        if len(sealed) < crypto_aead_chacha20poly1305_ietf_ABYTES:
            raise AuthenticationError() from None
        try:
            plain = crypto_aead_chacha20poly1305_ietf_decrypt(sealed, None, self.peer_prefix + body[:COUNTER_SIZE], self._recv_key)
        except CryptoError:
            raise AuthenticationError() from None
        self._recv_counter = counter
        return plain


def read_audio_renew(message, kind):
    if (not isinstance(message, dict) or getattr(message, 'malformed', False)
            or set(message) != {'type', 'version', 'stream', 'source', 'destination', 'epoch'}
            or message.get('type') != kind or type(message.get('version')) is not int or message['version'] != 1
            or type(message.get('epoch')) is not int or not 2 <= message['epoch'] < 2**64):
        raise ProtocolError('invalid audio renewal')
    ids = tuple(read_id(message[name]) for name in ('stream', 'source', 'destination'))
    if any(ident is None or ident == bytes(16) for ident in ids) or ids[1] == ids[2]:
        raise ProtocolError('invalid audio renewal identity')
    return *ids, message['epoch']


_AUDIO_REFUSAL_REASONS = frozenset((
    'routing_off', 'source_denied', 'muted', 'paused', 'output_not_selected',
    'output_unavailable', 'platform_unavailable', 'permission_denied',
    'device_unavailable', 'busy',
))


def read_audio_stop(message):
    """Validate an audio stop and its optional, capability-negotiated refusal code."""
    required = {'type', 'version', 'stream', 'sequence'}
    if (not isinstance(message, dict) or message.get('type') != 'audio_stop'
            or type(message.get('version')) is not int or message['version'] != 1
            or read_id(message.get('stream')) is None
            or type(message.get('sequence')) is not int or not 1 <= message['sequence'] <= 2**32
            or set(message) not in (required, required | {'reason'})):
        raise ProtocolError('invalid audio stop')
    reason = message.get('reason')
    if 'reason' in message and (not isinstance(reason, str) or reason not in _AUDIO_REFUSAL_REASONS):
        raise ProtocolError('invalid audio refusal reason')
    return reason


def read_audio_status(message):
    """Decode one row's visit-scoped status or an explicit request to highlight its fix."""
    if not isinstance(message, dict) or getattr(message, 'malformed', False):
        return False
    fields = {'type', 'version', 'control_route', 'sequence', 'row'}
    kind = message.get('type')
    if (type(message.get('version')) is not int or message['version'] != 1
            or not _int(message.get('control_route'), 1, MAX_SAFE_INTEGER)
            or not _int(message.get('sequence'), 1, 2**32)
            or message.get('row') not in AUDIO_ROWS):
        return False
    if kind == 'audio_follows_highlight':
        return set(message) == fields | {'reason'} and message.get('reason') in AUDIO_BLOCKERS
    if kind != 'audio_follows_status':
        return False
    state = message.get('state')
    fields.add('state')
    if state == 'starting':
        return set(message) == fields
    if state == 'blocked':
        return set(message) == fields | {'reason'} and message.get('reason') in AUDIO_BLOCKERS
    if state == 'started' and set(message) == fields | {'stream'}:
        stream = read_id(message['stream'])
        marker = b'BAUDAUTO' if message['row'] == 'sound' else b'BMICAUTO'
        return stream is not None and stream[:8] == marker and _automatic_audio_serial(stream) > 0
    return False


def read_audio_approval(message):
    """Read a v1 approval transaction and its explicit pair and scope."""
    fields = ("source", "destination", "request")
    if (not isinstance(message, dict) or getattr(message, "malformed", False)
            or set(message) - {"purpose"} != {"type", "version", "scope", *fields}
            or ("purpose" in message and (message["type"] != "audio_approval_request"
                                          or not isinstance(message["purpose"], str)
                                          or message["purpose"] not in AUDIO_APPROVAL_PURPOSES))
            or not isinstance(message["type"], str) or message["type"] not in AUDIO_APPROVAL_TYPES
            or type(message["version"]) is not int or message["version"] != 1
            or message["scope"] != AUDIO_APPROVAL_SCOPE
            or any(read_id(message[field]) is None for field in fields)
            or message["source"] == message["destination"]):
        return None
    return message["type"].removeprefix("audio_approval_"), *(message[field] for field in fields)


def read_audio_switch_route(message):
    """Validate a standalone audio switch route advertisement over an authenticated pair link."""
    fields = {'type', 'version', 'sequence', 'want_receive', 'want_send', 'duplex', 'per_app'}
    if (not isinstance(message, dict) or getattr(message, 'malformed', False)
            or set(message) != fields
            or message.get('type') != 'audio_switch_route'
            or type(message.get('version')) is not int or message['version'] != 1
            or not _int(message.get('sequence'), 1, 2**32)
            or any(type(message.get(flag)) is not bool
                   for flag in ('want_receive', 'want_send', 'duplex', 'per_app'))):
        return None
    return dict(
        sequence=message['sequence'],
        want_receive=message['want_receive'],
        want_send=message['want_send'],
        duplex=message['duplex'],
        per_app=message['per_app'],
    )


def read_audio_switch_state(message):
    """Validate one direction's standalone audio switch status from a peer."""
    if not isinstance(message, dict) or getattr(message, 'malformed', False):
        return None
    fields = {'type', 'version', 'sequence', 'row', 'state'}
    if (message.get('type') != 'audio_switch_state'
            or type(message.get('version')) is not int or message['version'] != 1
            or not _int(message.get('sequence'), 1, 2**32)
            or message.get('row') not in AUDIO_ROWS):
        return None
    state = message.get('state')
    if state in ('idle', 'starting') and set(message) == fields:
        return dict(sequence=message['sequence'], row=message['row'], state=state, reason='', stream='')
    if state == 'blocked' and set(message) == fields | {'reason'} and message.get('reason') in AUDIO_BLOCKERS:
        return dict(sequence=message['sequence'], row=message['row'], state=state,
                    reason=message['reason'], stream='')
    if state == 'started' and set(message) == fields | {'stream'}:
        stream = read_id(message['stream'])
        marker = b'BAUDSWCH' if message['row'] == 'sound' else b'BMICSWCH'
        if stream is not None and stream[:8] == marker and _switch_audio_serial(stream) > 0:
            return dict(sequence=message['sequence'], row=message['row'], state=state,
                        reason='', stream=message['stream'])
    return None


def _automatic_audio_serial(stream):
    if stream[:8] not in (b'BMICAUTO', b'BAUDAUTO'):
        return 0
    return int.from_bytes(stream[8:], 'big')


def _switch_audio_serial(stream):
    if stream[:8] not in (b'BMICSWCH', b'BAUDSWCH'):
        return 0
    return int.from_bytes(stream[8:], 'big')


def _read_audio_control(message, kind):
    fields = {'type', 'version', 'stream', 'source', 'destination', 'port'}
    extra = set(message) - fields if isinstance(message, dict) else set()
    if (not isinstance(message, dict)
            or not extra <= {'control_route', 'switch_route'}
            or len(extra) > 1
            or set(message) - extra != fields
            or message.get('type') != kind or type(message.get('version')) is not int or message['version'] != 1
            or type(message.get('port')) is not int or not 1 <= message['port'] <= 65535):
        raise ProtocolError('invalid audio control message')
    stream, source, destination = (read_id(message.get(field)) for field in ('stream', 'source', 'destination'))
    if stream is None or source is None or destination is None or source == destination:
        raise ProtocolError('invalid audio control identities')
    if 'control_route' in message and (not _int(message['control_route'], 1, MAX_SAFE_INTEGER)
                                       or not _automatic_audio_serial(stream)):
        raise ProtocolError('invalid automatic audio route or stream identity')
    if 'switch_route' in message and (not _int(message['switch_route'], 1, MAX_SAFE_INTEGER)
                                      or not _switch_audio_serial(stream)):
        raise ProtocolError('invalid switch audio route or stream identity')
    return stream, source, destination, message['port']


def recv_first_msg(sock: socket.socket, session: LinkSession, deadline: float = None) -> Message:
    """The first frame each way: its length held to 21 to 4096 before it is read. A responder
    answers `invalid_hello` to NotAnObject and to InvalidHello from read_hello, and closes with
    nothing sent on any other ProtocolError (a length out of range, the counter, a failed tag)."""
    header = _recv_exact(sock, HEADER_SIZE, deadline)
    (length,) = struct.unpack(">I", header)
    if length < MIN_FRAME_BYTES or length > HELLO_MAX_BYTES:
        raise ProtocolError(f"invalid first frame length: {length}")
    return session.open(_recv_exact(sock, length, deadline))


# Validators. Each takes a parsed message and returns its fields, checked and in Python types, or
# None when it is malformed, except read_hello, read_welcome and read_ack, which raise, because a
# malformed first frame or `ack` ends the link.

def _int(value, low, high) -> bool:
    return type(value) is int and low <= value <= high


def _number(value, low, high) -> bool:
    # An int is never infinite, and math.isfinite overflows on one past a float's range.
    return type(value) in (int, float) and (type(value) is int or math.isfinite(value)) and low <= value <= high


def _one_of(value, choices) -> bool:
    """Membership that a list or dict from the wire cannot make raise."""
    return isinstance(value, str) and value in choices


def _utf8_size(value):
    """The UTF-8 length of a string, or None for one holding a lone surrogate."""
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return None


def _text(value, low, high) -> bool:
    return isinstance(value, str) and low <= len(value) <= high


def _ascii_field(value) -> bool:
    return _text(value, 1, MAX_ASCII_FIELD) and _PRINTABLE_ASCII.fullmatch(value) is not None


_BIDI_CONTROLS = frozenset("‪‫‬‭‮⁦⁧⁨⁩")


def showable(value) -> bool:
    """Text a window can show as it is: valid UTF-8 with no control character, lone surrogate or
    bidi embedding, override or isolate. A peer's name reaches the status line, the machines
    list, the settings file and the log unescaped, so this is what a name from a hello or a
    beacon must be."""
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) in ("Cc", "Cs") or char in _BIDI_CONTROLS for char in value)


def _showable_name(value):
    """`value` with control characters, lone surrogates and bidi controls removed, or None when it is
    not valid UTF-8 or nothing is left."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    cleaned = "".join(char for char in value
                      if unicodedata.category(char) not in ("Cc", "Cs") and char not in _BIDI_CONTROLS).strip()
    return cleaned or None


def valid_name(value) -> bool:
    """1 to 48 code points of valid Unicode (PAIRING.md's rule) that a window can show."""
    return _text(value, 1, MAX_NAME_CHARS) and showable(value)


def valid_platform(value) -> bool:
    """One of PLATFORMS, or any other 1 to 16 of a-z, 0-9 and _ (keyed as linux)."""
    return isinstance(value, str) and _PLATFORM_SHAPE.fullmatch(value) is not None


def _ids(value, limit=MAX_PEERS, repeats=True):
    if not isinstance(value, list) or len(value) > limit:
        return None
    ids = [read_id(item) for item in value]
    if None in ids or (not repeats and len(set(ids)) != len(ids)):
        return None
    return ids


def _clamp_offset(value) -> float:
    return float(min(1.0, max(0.0, value)))


def read_message(message):
    """(type, data) when `message` has a string `type` and an object `data` and broke none of the
    strictness rules, else None."""
    if not isinstance(message, dict) or getattr(message, "malformed", False):
        return None
    kind, data = message.get("type"), message.get("data")
    if not isinstance(kind, str) or not isinstance(data, dict):
        return None
    return kind, data


def _disabled_extensions():
    omitted = set()
    if not feature_flags.PAIRED_SETUP_ENABLED:
        omitted.add(SETUP_ONCE_CAPABILITY)
    if not feature_flags.AUDIO_SWITCH_ENABLED:
        omitted.update((AUDIO_SWITCH_CAPABILITY, AUDIO_PLAY_ON_CAPABILITY))
    return omitted


def caps_for_peer(caps, platform, *, extended=False):
    """Keep the legacy offer first; extended handshakes retain every relevant capability."""
    irrelevant = DESKTOP_ACTION_CAPABILITY if platform in ("ios", "android") else "desktop_context_v1"
    omitted = _disabled_extensions() | {irrelevant}
    if platform in ('macos', 'windows', 'linux'):
        omitted.add('screen-ink-v1')
    if not extended or platform not in ('macos', 'windows', 'linux'):
        omitted.add(CROSSING_HOLD_CAPABILITY)
        omitted.add('physical_display_v1')
        omitted.add(INPUT_BLOCKED_CAPABILITY)
        omitted.add(SHARED_POINTER_CAPABILITY)
        omitted.add(CAPS_CASE_CAPABILITY)
        omitted.add(INPUT_LANGUAGE_CAPABILITY)
        omitted.add(CLIPBOARD_FILE_PASTE_CAPABILITY)
        omitted.add(WIDE_RESISTANCE_CAPABILITY)
    if platform not in ('macos', 'windows', 'linux'):
        omitted.add('desk_power_v1')
        omitted.update(('portal_peek_v1', 'portal_peek_v2'))
        omitted.add(DISPLAY_PEER_CAPABILITY)
        omitted.add(HEADLESS_DISPLAY_CAPABILITY)
        omitted.add('identify_screens')
    if not extended:
        omitted.add('audio_refusal_v1')
    if not extended or platform not in ('macos', 'windows', 'linux'):
        omitted.update((AUDIO_APPROVAL_CAPABILITY, SETUP_ONCE_CAPABILITY, MEDIA_SETUP_CAPABILITY,
                        AUDIO_SWITCH_CAPABILITY, AUDIO_PLAY_ON_CAPABILITY,
                        WINDOWS_11_SOUND_CAPABILITY))
    if 'group_intro_v1' in caps and platform in ('ios', 'android'):
        omitted.update(('settings', 'design_sync', 'layout', 'profiles', 'displays'))
    result = [cap for cap in caps if cap not in omitted]
    if 'screen-view-v1' in result and 'video-v1' not in result:
        result.remove('screen-view-v1')
    if 'screen-view-v1' not in result and 'screen-ink-v1' in result:
        result.remove('screen-ink-v1')
    if extended:
        # Old readers ignore caps_extra. Keep their established offer as the wire prefix.
        legacy = caps_for_peer(caps, platform)
        return legacy + [cap for cap in result if cap not in legacy]
    if len(result) > MAX_CAPS and 'screen-ink-v1' in result:
        result.remove('screen-ink-v1')
    if platform in ('macos', 'windows', 'linux') and len(result) > MAX_CAPS:
        result = [cap for cap in result if cap not in ('phone_layout_v1', 'phone_layout_macros_v1', 'pointer_style')]
    if platform in ('ios', 'android') and len(result) > MAX_CAPS:
        for expendable in ('desk_zone_registers_v1', 'motion_path', FILE_DRAG_CAPABILITY):
            if len(result) <= MAX_CAPS:
                break
            if expendable in result:
                result.remove(expendable)
    if HEADLESS_DISPLAY_CAPABILITY in result:
        if not {'displays', DISPLAY_PEER_CAPABILITY}.issubset(result):
            result.remove(HEADLESS_DISPLAY_CAPABILITY)
        if len(result) > MAX_CAPS and 'ping_rtt' in result:
            result.remove('ping_rtt')
        if len(result) > MAX_CAPS:
            result.remove(HEADLESS_DISPLAY_CAPABILITY)
    if len(result) > MAX_CAPS and 'ping_rtt' in result:
        result.remove('ping_rtt')
    if 'group_intro_v1' in result and len(result) > MAX_CAPS:
        result.remove('group_intro_v1')
    if len(result) > MAX_CAPS and 'clipboard_v2' in result and 'clipboard_image' in result:
        # Keep the legacy image capability for 1.5.x peers; native drag has made screen
        # identification the expendable slot on the desktop capability budget.
        if FILE_DRAG_CAPABILITY in result and 'identify_screens' in result:
            result.remove('identify_screens')
        else:
            result.remove('clipboard_image')
    if 'files_v2' in result and len(result) > MAX_CAPS:
        # motion_path (1.5.10) took a slot; two preview peers still transfer files over files_v1.
        result.remove('files_v2')
    if 'identify_screens' in result and len(result) > MAX_CAPS:
        result.remove('identify_screens')
    if 'desk_zone_registers_v1' in result and len(result) > MAX_CAPS:
        for expendable in ('phone_layout_v1', 'identify_screens', 'ping_rtt'):
            if len(result) <= MAX_CAPS:
                break
            if expendable in result:
                result.remove(expendable)
    if len(result) > MAX_CAPS:
        # Optional services must not prevent legacy input, clipboard, and file capabilities from linking.
        if 'screen-view-v1' in result:
            result.remove('screen-view-v1')
            if 'video-v1' in result:
                result.remove('video-v1')
            if 'screen-ink-v1' in result:
                result.remove('screen-ink-v1')
        for expendable in ('portal_peek_v2', 'portal_peek_v1', 'beam_flows_v1', 'beam_v1', 'audio_follow_v1',
                           'headless_display_v1', 'group_intro_v1', 'desk_zone_registers_v1', 'motion_path',
                           DISPLAY_PEER_CAPABILITY, SCROLL_PHASES_CAPABILITY):
            if len(result) <= MAX_CAPS:
                break
            if expendable in result:
                result.remove(expendable)
    if len(result) > MAX_CAPS:
        raise ValueError('invalid capability budget')
    return result


def offer_capability(base, capability):
    result = list(base)
    if capability not in result:
        result.append(capability)
    if len(result) > MAX_EXTENDED_CAPS:
        raise ValueError('invalid capability budget')
    return result


def caps_seen_by_peer(caps, peer):
    """An old reader sees only the legacy prefix, so neither side may use its overflow."""
    result = [cap for cap in caps if peer.get('caps_extended', False)
              or cap not in _EXTENSION_ONLY_CAPABILITIES]
    if not peer.get('caps_extended', False) and len(result) > MAX_CAPS:
        logging.getLogger(__name__).info(
            'Peer has no capability extension; unavailable in the legacy offer: %s',
            ', '.join(result[MAX_CAPS:]))
        result = result[:MAX_CAPS]
    return result


def desktop_action_msg(action, desktop=None):
    data = {"action": action}
    if desktop is not None:
        data["desktop"] = desktop
    message = {"type": MSG_DESKTOP_ACTION, "data": data}
    if read_desktop_action(message) is None:
        raise ValueError("invalid desktop action")
    return message


def read_desktop_action(message):
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_DESKTOP_ACTION:
        return None
    data = parsed[1]
    action = data.get("action")
    if action == "desktop":
        if set(data) != {"action", "desktop"} or not _int(data.get("desktop"), 1, 16):
            return None
    elif action not in ("next", "previous") or set(data) != {"action"}:
        return None
    return dict(data)


def _identity_fields(data, error):
    """The fields `hello` and `welcome` share, checked; raises `error` on any that is not valid."""
    ident = read_id(data.get("id"))
    caps = data.get("caps")
    extra = data.get("caps_extra", [])
    hw = data.get("hw")
    if (
        not _int(data.get("version"), LINK_VERSION, LINK_VERSION)
        or ident is None
        or not _text(data.get("name"), 1, MAX_NAME_CHARS)
        or not valid_platform(data.get("platform"))
        or not _ascii_field(data.get("app"))
        or not isinstance(caps, list)
        or len(caps) > MAX_CAPS
        or not all(_ascii_field(cap) for cap in caps)
        or not isinstance(extra, list)
        or len(extra) > MAX_EXTENDED_CAPS - MAX_CAPS
        or not all(_ascii_field(cap) for cap in extra)
        or ("ping_rtt" in data and type(data["ping_rtt"]) is not bool)
        or ("hw" in data and not (isinstance(hw, str) and _HW_SHAPE.fullmatch(hw)))
    ):
        raise error("malformed first frame")
    # A 1.5.21 peer sends its hostname unfiltered: clean it for display rather than refuse the link.
    name = _showable_name(data["name"])
    if name is None:
        raise error("malformed first frame")
    fields = {
        "version": LINK_VERSION,
        "id": ident,
        "name": name,
        "platform": data["platform"],
        "app": data["app"],
        "caps": list(dict.fromkeys(caps + extra)),
        "caps_extended": 'caps_extra' in data,
        "hw": hw if "hw" in data else None,
    }
    if "ping_rtt" in data:
        fields["ping_rtt"] = data["ping_rtt"]
    if data.get("disk_usage_v1") is True:
        fields["disk_usage_v1"] = True
    if data.get("idle_quiet_v1") is True:
        fields["idle_quiet_v1"] = True
    return fields


def read_hello(message) -> dict:
    """A valid `hello`'s fields, or InvalidHello. `id` comes back as 16 bytes and `hw` as None
    when it is absent."""
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_HELLO:
        raise InvalidHello("the first frame is not a hello")
    data = parsed[1]
    fields = _identity_fields(data, InvalidHello)
    if not _int(data.get("port"), 0, 65535):
        raise InvalidHello("malformed first frame")
    fields["port"] = data["port"]
    return fields


def read_welcome(message) -> dict:
    """A valid `welcome`'s fields, HelloRefused for an `invalid_hello` or `wrong_id` answer, or
    InvalidWelcome."""
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_WELCOME:
        raise InvalidWelcome("the first frame back is not a welcome")
    data = parsed[1]
    if "error" in data:
        if _int(data.get("version"), LINK_VERSION, LINK_VERSION) and _one_of(data["error"], WELCOME_ERRORS):
            raise HelloRefused(data["error"])
        raise InvalidWelcome("a welcome with an unknown error")
    fields = _identity_fields(data, InvalidWelcome)
    if type(data.get("accepts")) is not bool:
        raise InvalidWelcome("malformed first frame")
    fields["accepts"] = data["accepts"]
    return fields


def _identity(machine_id, name, platform, app, caps, hw, ping_rtt=False):
    # The sender cuts its name, as PAIRING.md says: a hostname can be 63 characters.
    name = name[:MAX_NAME_CHARS]
    if not name:
        raise ValueError("a machine's name is never empty")
    caps = list(caps)
    if len(caps) > MAX_EXTENDED_CAPS or not all(_ascii_field(cap) for cap in caps):
        raise ValueError('invalid capability budget')
    omitted = _disabled_extensions()
    extension_only = [cap for cap in caps if cap in _EXTENSION_ONLY_CAPABILITIES and cap not in omitted]
    regular = [cap for cap in caps if cap not in _EXTENSION_ONLY_CAPABILITIES]
    data = {"version": LINK_VERSION, "id": id_text(machine_id), "name": name, "platform": platform, "app": app, "caps": regular[:MAX_CAPS]}
    # Empty also signals support when this role's offer fits in the legacy field.
    data['caps_extra'] = regular[MAX_CAPS:] + extension_only
    if len(data['caps_extra']) > MAX_EXTENDED_CAPS - MAX_CAPS:
        raise ValueError('invalid capability budget')
    if hw:
        data["hw"] = hw
    if type(ping_rtt) is not bool:
        raise ValueError("ping_rtt must be a boolean")
    if ping_rtt:
        data["ping_rtt"] = True
    return data


def hello_v6(machine_id: bytes, name: str, platform: str, app: str, caps, port: int, hw: str = None, *, ping_rtt=False, disk_usage_v1=False, idle_quiet_v1=False) -> dict:
    data = _identity(machine_id, name, platform, app, caps, hw, ping_rtt)
    data["port"] = port
    if disk_usage_v1 is True:
        data["disk_usage_v1"] = True
    if idle_quiet_v1 is True:
        data["idle_quiet_v1"] = True
    return {"type": MSG_HELLO, "data": data}


def welcome_v6(machine_id: bytes, name: str, platform: str, app: str, caps, accepts: bool, hw: str = None, *, ping_rtt=False, disk_usage_v1=False, idle_quiet_v1=False) -> dict:
    data = _identity(machine_id, name, platform, app, caps, hw, ping_rtt)
    data["accepts"] = bool(accepts)
    if disk_usage_v1 is True:
        data["disk_usage_v1"] = True
    if idle_quiet_v1 is True:
        data["idle_quiet_v1"] = True
    return {"type": MSG_WELCOME, "data": data}


def invalid_hello_v6() -> dict:
    return {"type": MSG_WELCOME, "data": {"version": LINK_VERSION, "error": ERROR_INVALID_HELLO}}


def wrong_id_v6() -> dict:
    return {"type": MSG_WELCOME, "data": {"version": LINK_VERSION, "error": ERROR_WRONG_ID}}


def focus_v6(route: int, target: bytes, edge: str = None, offset: float = None, resistance_px: int = None,
             reach=None, stay: bool = False, display: str = None, side: str = None, display_peer=None,
             headless_binding=None, notch_return=None, source_display=None, resume: bool = False,
             shared_pointer: bool = False, origin: bytes = None, input_language: str = None) -> dict:
    """A `focus`. Leave everything but `route` and `target` out to let go; pass `reach` (and
    `resistance_px`) to take, with `edge` and `offset` for a zone, or with `stay` to re-arm."""
    data = {"route": route, "target": id_text(target)}
    if (edge is None) != (offset is None):
        raise ValueError("edge and offset go together")
    if edge is not None:
        data["edge"] = edge
        data["offset"] = offset
    if (display is None) != (side is None):
        raise ValueError("display and side go together")
    if display is not None:
        data["display"] = display
        data["side"] = side
    if resistance_px is not None:
        data["resistance_px"] = resistance_px
    if reach is not None:
        data["reach"] = [id_text(ident) for ident in reach]
    if stay:
        data["stay"] = True
    if display_peer is not None:
        data['display_peer'] = display_peer
    if headless_binding is not None:
        data['headless_binding'] = headless_binding
    if notch_return is not None:
        data['notch_return'] = notch_return
    if source_display is not None:
        data['source_display'] = source_display
    if resume:
        data['resume'] = True
    if shared_pointer:
        data['shared_pointer'] = True
    if origin is not None:
        data['origin'] = id_text(origin) if isinstance(origin, (bytes, bytearray)) else origin
    if input_language is not None:
        data['input_language'] = input_language
    return {"type": MSG_FOCUS, "data": data}


def _valid_language_code(value) -> bool:
    return (isinstance(value, str) and 2 <= len(value) <= 3
            and value.isascii() and value.isalpha() and value.islower())


def input_language_msg(language: str, seq: int = None) -> dict:
    """Explicit OS keyboard input-source switch (`input_language`)."""
    if not _valid_language_code(language):
        raise ValueError(f"invalid input language: {language!r}")
    return _with_seq(MSG_INPUT_LANGUAGE, {"language": language}, seq)


def shared_focus_msg(target: bytes, origin: bytes, seq: int) -> dict:
    """Desk-wide shared-pointer target broadcast (`shared_pointer_v1`)."""
    message = {
        "type": MSG_SHARED_FOCUS,
        "data": {
            "target": id_text(target) if isinstance(target, (bytes, bytearray)) else target,
            "origin": id_text(origin) if isinstance(origin, (bytes, bytearray)) else origin,
            "seq": seq,
        },
    }
    if read_shared_focus(message) is None:
        raise ValueError("invalid shared_focus message")
    return message


def read_shared_focus(message):
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_SHARED_FOCUS:
        return None
    data = parsed[1]
    if set(data) != {"target", "origin", "seq"}:
        return None
    target = read_id(data.get("target"))
    origin = read_id(data.get("origin"))
    seq = data.get("seq")
    if target is None or origin is None or not _int(seq, 1, MAX_SAFE_INTEGER):
        return None
    return {"target": target, "origin": origin, "seq": seq}


def read_display_peer(value, display, side, offset):
    """A single bounded reciprocal edge, bound to this take's guest landing."""
    keys = {'peer', 'kind', 'display', 'side', 'target_display', 'target_side',
            'contact_span', 'target_span'}
    if not isinstance(value, dict) or set(value) != keys:
        return None
    if read_id(value.get('peer')) is None or value.get('kind') != 'edge':
        return None
    for key in ('display', 'target_display'):
        text = value.get(key)
        if not isinstance(text, str) or not text.isascii() or not _DISPLAY_KEY.fullmatch(text):
            return None
    opposites = {'left': 'right', 'right': 'left', 'top': 'bottom', 'bottom': 'top'}
    if value['display'] != display or value['side'] != side or side not in opposites:
        return None
    if value['target_side'] != opposites[side]:
        return None
    for key in ('contact_span', 'target_span'):
        span = value.get(key)
        if (not isinstance(span, list) or len(span) != 2
                or not all(_number(number, 0, 1) for number in span) or span[0] >= span[1]):
            return None
    if not _number(offset, 0, 1) or not value['contact_span'][0] <= offset <= value['contact_span'][1]:
        return None
    return {key: list(val) if isinstance(val, list) else val for key, val in value.items()}


def read_headless_binding(value, display):
    from core.headless_media import identity, validate_mode

    if (not isinstance(value, dict) or set(value) != {
            'visit_id', 'output_id', 'display_id', 'mode', 'generation'}
            or not identity(value.get('visit_id')) or not identity(value.get('output_id'))
            or value.get('display_id') != display
            or not isinstance(display, str) or not _DISPLAY_KEY.fullmatch(display)
            or not _int(value.get('generation'), 1, 2**64 - 1)):
        return None
    try:
        mode = validate_mode(value.get('mode'))
    except (TypeError, ValueError):
        return None
    return dict(value, mode=mode)


def read_focus(message, own_id: bytes):
    """A `focus` as the responder `own_id` reads it (WIRE.md sections 4 and 5), or None when its
    `route` or `target` is malformed, which cannot be answered and is ignored.

    `here` says it names this machine. A let-go (`here` false) carries only `route` and `target`,
    and any other field is ignored; a let-go that is malformed as a whole is None. A take or
    re-arm comes back with `malformed` set when any other field is, which the responder answers
    with `refuse {why: "malformed"}`. `reach` is kept as sent: the caller drops the owner and
    itself from it."""
    if not isinstance(message, dict) or message.get("type") != MSG_FOCUS or not isinstance(message.get("data"), dict):
        return None
    data = message["data"]
    route, target = data.get("route"), read_id(data.get("target"))
    if not _int(route, 1, MAX_SAFE_INTEGER) or target is None:
        return None
    here = target == bytes(own_id)
    focus = {"route": route, "target": target, "here": here, "malformed": False, "edge": None, "offset": None,
             "display": None, "side": None, "resistance_px": DEFAULT_RESISTANCE_PX, "reach": [], "stay": False}
    if not here:
        return None if getattr(message, "malformed", False) else focus
    malformed = getattr(message, "malformed", False)
    if "inputs" in data:
        if data["inputs"] in ("keyboard", "mouse"):
            focus["inputs"] = data["inputs"]
        else:
            malformed = True
    if "source_display" in data:
        source = data["source_display"]
        if isinstance(source, str) and source.isascii() and _DISPLAY_KEY.fullmatch(source):
            focus["source_display"] = source
        else:
            malformed = True
    if "stay" in data:
        focus["stay"] = data["stay"] is True
        malformed = malformed or not focus["stay"]
    if not focus["stay"] and ("edge" in data or "offset" in data):
        if _one_of(data.get("edge"), EDGES) and _number(data.get("offset"), -math.inf, math.inf):
            focus["edge"], focus["offset"] = data["edge"], _clamp_offset(data["offset"])
        else:
            malformed = True
    if "display" in data or "side" in data:
        display, side = data.get("display"), data.get("side")
        if isinstance(display, str) and display.isascii() and _DISPLAY_KEY.fullmatch(display) and side in EDGES:
            focus["display"], focus["side"] = display, side
        else:
            malformed = True
    if "resistance_px" in data:
        if _int(data["resistance_px"], 0, MAX_RESISTANCE_PX):
            focus["resistance_px"] = data["resistance_px"]
        else:
            malformed = True
    if "reach" in data:
        reach = _ids(data["reach"], repeats=False)
        if reach is None:
            malformed = True
        else:
            focus["reach"] = reach
    if 'display_peer' in data:
        value = read_display_peer(data['display_peer'], focus['display'], focus['side'], focus['offset'])
        if value is None or focus['stay'] or focus.get('inputs', 'both') != 'both':
            malformed = True
        else:
            focus['display_peer'] = value
    if 'headless_binding' in data:
        value = read_headless_binding(data['headless_binding'], focus['display'])
        if value is None or 'display_peer' not in focus or focus['stay']:
            malformed = True
        else:
            focus['headless_binding'] = value
    if "notch_return" in data:
        span = data["notch_return"]
        if (not isinstance(span, (list, tuple)) or len(span) != 2
                or not all(_number(value, 0, 1) for value in span)
                or not span[0] < span[1] or focus["edge"] != "bottom" or focus["stay"]
                or (focus["display"] is not None and focus["side"] != "bottom")
                or "display_peer" in focus or focus.get("inputs") == "keyboard"):
            malformed = True
        else:
            focus["notch_return"] = list(span)
    if "resume" in data:
        if data["resume"] is True and not focus["stay"] and focus["edge"] is None:
            focus["resume"] = True
        else:
            malformed = True
    if "shared_pointer" in data:
        if (data["shared_pointer"] is True and "display_peer" not in focus
                and "headless_binding" not in focus):
            focus["shared_pointer"] = True
        else:
            malformed = True
    if "origin" in data:
        origin = read_id(data["origin"])
        if origin is None:
            malformed = True
        else:
            focus["origin"] = origin
    if "input_language" in data:
        if _valid_language_code(data["input_language"]):
            focus["input_language"] = data["input_language"]
        else:
            malformed = True
    focus["malformed"] = malformed
    return focus


def accept_msg(route: int) -> dict:
    return {"type": MSG_ACCEPT, "data": {"route": route}}


def read_crossing_hold(message, *, result=False):
    parsed = read_message(message)
    kind = MSG_CROSSING_HOLD_RESULT if result else MSG_CROSSING_HOLD
    if parsed is None or parsed[0] != kind:
        return None
    data = parsed[1]
    fields = {"request_id", "route", "visit_route", "held"}
    if result:
        fields.update(("accepted", "local_held"))
    if set(data) != fields:
        return None
    if any(not _int(data[key], 1, MAX_SAFE_INTEGER) for key in ("request_id", "route", "visit_route")):
        return None
    if data["visit_route"] > data["route"]:
        return None
    if any(type(data[key]) is not bool for key in fields - {"request_id", "route", "visit_route"}):
        return None
    return dict(data)


def crossing_hold_msg(request_id, route, visit_route, held, *, accepted=None, local_held=False):
    result = accepted is not None
    message = {"type": MSG_CROSSING_HOLD_RESULT if result else MSG_CROSSING_HOLD,
               "data": {"request_id": request_id, "route": route, "visit_route": visit_route, "held": held}}
    if result:
        message["data"].update(accepted=accepted, local_held=local_held)
    if read_crossing_hold(message, result=result) is None:
        raise ValueError("invalid crossing hold")
    return message


def refuse_msg(route: int, why: str, other=None) -> dict:
    if why in INPUT_PERMISSIONS:
        return {"type": MSG_REFUSE, "data": {"route": route, "why": "not_allowed", "input_permission": why}}
    if why not in REFUSE_REASONS:
        raise ValueError(f"not a refusal: {why!r}")
    data = {"route": route, "why": why}
    if why in ("owned", "busy") and isinstance(other, bytes):
        text = id_text(other)
        if read_id(text) is not None:
            data["other"] = text
    return {"type": MSG_REFUSE, "data": data}


def accepts_msg(accepts: bool) -> dict:
    return {"type": MSG_ACCEPTS, "data": {"accepts": bool(accepts)}}


def read_accept(message):
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_ACCEPT or not _int(parsed[1].get("route"), 1, MAX_SAFE_INTEGER):
        return None
    result = {"route": parsed[1]["route"]}
    if "crossing_local_held" in parsed[1]:
        if type(parsed[1]["crossing_local_held"]) is not bool:
            return None
        result["crossing_local_held"] = parsed[1]["crossing_local_held"]
    if 'display_peer' in parsed[1]:
        if parsed[1]['display_peer'] is not True:
            return None
        result['display_peer'] = True
    if "inputs" in parsed[1]:
        if parsed[1]["inputs"] not in ("keyboard", "mouse"):
            return None
        result["inputs"] = parsed[1]["inputs"]
    return result


def read_refuse(message):
    """`why` is kept as sent, and None when it is missing or not a string: an initiator treats
    either as a refusal it cannot name, rather than waiting out a take that was refused."""
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_REFUSE:
        return None
    route, why = parsed[1].get("route"), parsed[1].get("why")
    if not _int(route, 1, MAX_SAFE_INTEGER):
        return None
    result = {"route": route, "why": why if isinstance(why, str) else None}
    if why == "not_allowed" and parsed[1].get("input_permission") in INPUT_PERMISSIONS:
        result["input_permission"] = parsed[1]["input_permission"]
    other = read_id(parsed[1].get("other")) if why in ("owned", "busy") else None
    if other is not None:
        result["other"] = other
    return result


def read_accepts(message):
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_ACCEPTS or type(parsed[1].get("accepts")) is not bool:
        return None
    return {"accepts": parsed[1]["accepts"]}


def switch_v6(route: int, next_id: bytes, edge: str = None, offset: float = None,
              display: str = None, side: str = None, notch_return=False) -> dict:
    data = {"route": route, "next": id_text(next_id)}
    if (edge is None) != (offset is None):
        raise ValueError("edge and offset go together")
    if edge is not None:
        data["edge"] = edge
        data["offset"] = offset
    if (display is None) != (side is None):
        raise ValueError("display and side go together")
    if display is not None:
        data["display"] = display
        data["side"] = side
    if notch_return:
        data["notch_return"] = True
    return {"type": MSG_SWITCH, "data": data}


def read_switch(message):
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_SWITCH:
        return None
    data = parsed[1]
    route, next_id = data.get("route"), read_id(data.get("next"))
    if not _int(route, 1, MAX_SAFE_INTEGER) or next_id is None:
        return None
    edge = offset = None
    if "edge" in data or "offset" in data:
        if not _one_of(data.get("edge"), EDGES) or not _number(data.get("offset"), -math.inf, math.inf):
            return None
        edge, offset = data["edge"], _clamp_offset(data["offset"])
    display = side = None
    if "display" in data or "side" in data:
        display, side = data.get("display"), data.get("side")
        if (not isinstance(display, str) or not display.isascii() or not _DISPLAY_KEY.fullmatch(display)
                or side not in EDGES):
            return None
    result = {"route": route, "next": next_id, "edge": edge, "offset": offset,
              "display": display, "side": side}
    if "notch_return" in data:
        if data["notch_return"] is not True or edge != "top":
            return None
        result["notch_return"] = True
    taken_over_by = read_id(data.get("taken_over_by"))
    if taken_over_by is not None:
        result["taken_over_by"] = taken_over_by
    return result


def ack_v6(seq: int, held_us: int, locked: bool = False) -> dict:
    """An `ack`, with `held_us` clamped to what the wire allows."""
    data = {"seq": seq, "held_us": min(HELD_US_MAX, max(0, int(held_us)))}
    if locked:
        data["locked"] = True
    return {"type": MSG_ACK, "data": data}


def read_ack(message) -> dict:
    """A valid `ack`'s fields; ProtocolError otherwise, which ends the link. Whether its `seq` goes
    backwards or ahead of what was sent is the link's to check."""
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_ACK:
        raise ProtocolError("malformed ack")
    data = parsed[1]
    if not _int(data.get("seq"), 0, MAX_SAFE_INTEGER) or not _int(data.get("held_us"), 0, HELD_US_MAX):
        raise ProtocolError("malformed ack")
    if "locked" in data and data["locked"] is not True:
        raise ProtocolError("malformed ack")
    return {"seq": data["seq"], "held_us": data["held_us"], "locked": "locked" in data}


def _with_seq(kind, data, seq):
    if seq is not None:
        data["seq"] = seq
    return {"type": kind, "data": data}


def key_msg(kind: str, key: str, us: str = None, seq: int = None) -> dict:
    """`keydown` or `keyup`; the link adds `seq` when it is left out here."""
    data = {"key": key}
    if us is not None:
        data["us"] = us
    return _with_seq(kind, data, seq)


def mousemove_msg(dx: int, dy: int, seq: int = None) -> dict:
    return _with_seq(MSG_MOUSEMOVE, {"dx": dx, "dy": dy}, seq)


def coalesce_mousemove(previous: dict, current: dict, *, preserve_path=True):
    """Sum relative travel while retaining the bounded path needed by crossing geometry."""
    if previous.get("type") != MSG_MOUSEMOVE or current.get("type") != MSG_MOUSEMOVE:
        return None
    before, after = previous.get("data") or {}, current.get("data") or {}
    if ("seq" in before) != ("seq" in after):
        return None
    if before.get("seq") is not None and after.get("seq", 0) <= before["seq"]:
        return None
    for axis in ("dx", "dy"):
        if not _int(before.get(axis), -MOVE_MAX, MOVE_MAX) or not _int(after.get(axis), -MOVE_MAX, MOVE_MAX):
            return None
        if not preserve_path and ((before[axis] > 0) != (after[axis] > 0)
                                  or (before[axis] < 0) != (after[axis] < 0)):
            return None
    if not preserve_path and (before["dx"] and before["dy"] or after["dx"] and after["dy"]):
        return None
    dx, dy = before["dx"] + after["dx"], before["dy"] + after["dy"]
    if abs(dx) > MOVE_MAX or abs(dy) > MOVE_MAX:
        return None
    merged = mousemove_msg(dx, dy, after.get("seq"))
    if preserve_path:
        samples = before.get("samples", [[before["dx"], before["dy"]]]) + after.get("samples", [[after["dx"], after["dy"]]])
        if len(samples) > MOTION_SAMPLES_MAX:
            # A path this long means the link is behind. Refusing the merge queued a fresh record
            # behind every 64 samples, which is how a 1000 Hz hand fell seconds behind (GH15c), so
            # the latest position wins as one step.
            samples = [[dx, dy]]
        merged["data"]["samples"] = samples
    return merged


def coalesce_scroll(previous: dict, current: dict):
    """Sum two consecutive scroll frames that share a mode while staying within the wire limit."""
    if previous.get("type") != MSG_SCROLL or current.get("type") != MSG_SCROLL:
        return None
    before, after = previous.get("data") or {}, current.get("data") or {}
    if ("seq" in before) != ("seq" in after):
        return None
    if before.get("seq") is not None and after.get("seq", 0) <= before["seq"]:
        return None
    mode = before.get("mode", "line")
    if mode != after.get("mode", "line") or not _one_of(mode, SCROLL_MODES):
        return None
    phases = before.get("phase", 0), before.get("momentum", 0)
    if phases != (after.get("phase", 0), after.get("momentum", 0)):
        return None
    # Begin/end/cancel are boundaries, even when they carry no movement.
    if phases not in ((0, 0), (2, 0), (0, 2)):
        return None
    before_dy, before_dx = before.get("dy"), before.get("dx", 0)
    after_dy, after_dx = after.get("dy"), after.get("dx", 0)
    if (not _number(before_dy, -MOVE_MAX, MOVE_MAX) or not _number(before_dx, -MOVE_MAX, MOVE_MAX)
            or not _number(after_dy, -MOVE_MAX, MOVE_MAX) or not _number(after_dx, -MOVE_MAX, MOVE_MAX)):
        return None
    dy, dx = before_dy + after_dy, before_dx + after_dx
    if not _number(dy, -MOVE_MAX, MOVE_MAX) or not _number(dx, -MOVE_MAX, MOVE_MAX):
        return None
    return scroll_msg(dy, dx, mode, after.get("seq"), phase=phases[0], momentum=phases[1])


def text_msg(text: str, seq: int = None) -> dict:
    return _with_seq(MSG_TEXT, {"text": text}, seq)


def gamepad_msg(report, seq: int = None) -> dict:
    from core.gamepad import Report, read_report
    if not isinstance(report, Report) or read_report(report.as_dict()) is None:
        raise ValueError('Invalid gamepad report')
    return _with_seq(MSG_GAMEPAD, report.as_dict(), seq)


def read_input(message):
    """An input message's fields with `type` and `seq`, or None. A `text` over 4096 bytes comes
    back with `text` None: it is dropped whole but still acknowledged."""
    parsed = read_message(message)
    if parsed is None or parsed[0] not in INPUT_TYPES:
        return None
    kind, data = parsed
    seq = data.get("seq")
    if not _int(seq, 1, MAX_SAFE_INTEGER):
        return None
    read = {"type": kind, "seq": seq}
    if "origin" in data:
        origin = read_id(data["origin"])
        if origin is None:
            return None
        read["origin"] = origin
    if "input_language" in data:
        if not _valid_language_code(data["input_language"]):
            return None
        read["input_language"] = data["input_language"]
    if kind in (MSG_KEYDOWN, MSG_KEYUP):
        us = data.get("us")
        if not _text(data.get("key"), 1, MAX_KEY_CHARS) or ("us" in data and not _text(us, 1, 1)):
            return None
        read.update(key=data["key"], us=us if "us" in data else None)
        if "pointer_gesture" in data:
            if data["pointer_gesture"] is not True:
                return None
            read["pointer_gesture"] = True
    elif kind == MSG_INPUT_LANGUAGE:
        lang = data.get("language")
        if not _valid_language_code(lang):
            return None
        read["language"] = lang
        read["input_language"] = lang
    elif kind == MSG_GAMEPAD:
        from core.gamepad import read_report
        report = read_report(data)
        if report is None:
            return None
        read['report'] = report
    elif kind == MSG_MOUSEMOVE:
        if not _int(data.get("dx"), -MOVE_MAX, MOVE_MAX) or not _int(data.get("dy"), -MOVE_MAX, MOVE_MAX):
            return None
        read.update(dx=data["dx"], dy=data["dy"])
        if "samples" in data:
            samples = data["samples"]
            if (not isinstance(samples, list) or not 1 <= len(samples) <= MOTION_SAMPLES_MAX
                    or any(not isinstance(sample, list) or len(sample) != 2
                           or not all(_int(value, -MOVE_MAX, MOVE_MAX) for value in sample) for sample in samples)
                    or sum(sample[0] for sample in samples) != data["dx"]
                    or sum(sample[1] for sample in samples) != data["dy"]):
                return None
            read["samples"] = samples
    elif kind in (MSG_MOUSEDOWN, MSG_MOUSEUP):
        if not _one_of(data.get("button"), BUTTONS):
            return None
        read.update(button=data["button"])
    elif kind == MSG_SCROLL:
        dx, mode = data.get("dx", 0), data.get("mode", "line")
        if not _number(data.get("dy"), -MOVE_MAX, MOVE_MAX) or not _number(dx, -MOVE_MAX, MOVE_MAX) or not _one_of(mode, SCROLL_MODES):
            return None
        read.update(dy=data["dy"], dx=dx, mode=mode)
        if "phase" in data or "momentum" in data:
            phase, momentum = data.get("phase", 0), data.get("momentum", 0)
            if (not _int(phase, 0, 128) or phase not in (0, 1, 2, 4, 8, 128)
                    or not _int(momentum, 0, 3) or phase and momentum
                    or (phase or momentum) and mode != "pixel"):
                return None
            read.update(phase=phase, momentum=momentum)
    elif kind == MSG_GESTURE:
        if not _one_of(data.get("name"), GESTURE_NAMES):
            return None
        read.update(name=data["name"])
    else:
        text = data.get("text")
        size = _utf8_size(text) if isinstance(text, str) else None
        if size is None:
            return None
        read.update(text=text if size <= TEXT_MAX_BYTES else None)
    return read


def read_clipboard(message):
    """{text, image} from a `clipboard`, each None when absent or over its limit (that part is
    dropped and the rest stands), or None when the message is malformed."""
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_CLIPBOARD:
        return None
    data = parsed[1]
    text = data.get("text")
    if ("text" in data and (not isinstance(text, str) or _utf8_size(text) is None)) or ("image" in data and not isinstance(data["image"], str)):
        return None
    if text is not None and _utf8_size(text) > CLIPBOARD_MAX_BYTES:
        text = None
    return {"text": text, "image": clipboard_image(data)}


def arrangement_v6(edge: str, set_at: int, by: bytes, way_back=None, way_back_by=None) -> dict:
    """`way_back` says whether a sender's zone leads here; `way_back_by` names a holder when it does not."""
    data = {"edge": edge, "set_at": int(set_at), "by": id_text(by)}
    if isinstance(way_back, bool):
        data["way_back"] = way_back
        if way_back is False and isinstance(way_back_by, bytes):
            text = id_text(way_back_by)
            if read_id(text) is not None:
                data["way_back_by"] = text
    return {"type": MSG_ARRANGEMENT, "data": data}


def read_arrangement_v6(message, now: float):
    """{edge, set_at, by} from an `arrangement`, with `way_back` when it carried a boolean one and,
    beside a `way_back` of false, `way_back_by` when it is a valid id; or None: malformed, or stamped
    more than a day ahead of `now` or above 2^53 - 2, which the receiver ignores. A `way_back` that is
    not a boolean is left out, and the side still stands."""
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_ARRANGEMENT:
        return None
    data = parsed[1]
    by = read_id(data.get("by"))
    set_at = data.get("set_at")
    if not _one_of(data.get("edge"), EDGES) or by is None or not _int(set_at, 0, SET_AT_MAX) or set_at > now + SET_AT_AHEAD:
        return None
    read = {"edge": data["edge"], "set_at": set_at, "by": by}
    if isinstance(data.get("way_back"), bool):
        read["way_back"] = data["way_back"]
        if data["way_back"] is False:
            way_back_by = read_id(data.get("way_back_by"))
            if way_back_by is not None:
                read["way_back_by"] = way_back_by
    return read


def paired_msg(ids) -> dict:
    return {"type": MSG_PAIRED, "data": {"ids": [id_text(ident) for ident in ids]}}


def read_paired(message):
    """The ids in a `paired`, as 16-byte ids, or None."""
    parsed = read_message(message)
    if parsed is None or parsed[0] != MSG_PAIRED:
        return None
    return _ids(parsed[1].get("ids"))
