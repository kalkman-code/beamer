"""Bounded files_v1 transfers over an already authenticated paired channel.

The caller owns encryption and peer authentication. No socket, GUI, clipboard, shell, metadata
copy or application launch is used here. State and staging survive link reconnects, not restarts.
"""
import base64
import bisect
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
import queue
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import unicodedata
import uuid

from .i18n import N_, tr
from . import feature_flags

CAPABILITY = "files_v1"
V2_CAPABILITY = "files_v2"
CLIPBOARD_PASTE_CAPABILITY = "clipboard_file_paste"
DEFAULT_CLIPBOARD_PASTE_MAX_MB = 50
MB = 1_000_000
MAX_TRANSFER_MB = 65_536
CLIPBOARD_STAGE_DIR_NAME = ".beamer-clipboard"
CLIPBOARD_STAGE_MAX_KEEP = 8
CLIPBOARD_STAGE_TTL_SECONDS = 3600
CHUNK_BYTES = 16 * 1024
FRAME_BYTES = 48 * 1024
V2_CHUNK_BYTES = 64 * 1024
V2_MAX_CHUNK_BYTES = 128 * 1024
V2_FRAME_BYTES = 256 * 1024
V2_WINDOW_BYTES = 256 * 1024
MAX_ENTRIES = 4096
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024 * 1024
MAX_ACTIVE = 4
# Offers waiting for Accept share the four slots with everything else, so one peer could park
# four tiny offers that never expired and block every transfer in both directions.
MAX_WAITING_PER_PEER = 2
OFFER_TIMEOUT_SECONDS = 10 * 60
MAX_RECORDS = 64
MAX_PEERS = 32
PAGE_ENTRIES = 16
TERMINAL = frozenset(("complete", "rejected", "cancelled", "error"))
_ID = re.compile(r"[0-9a-f]{32}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?\Z", re.I)
_FIELDS = ("id", "peer", "direction", "state", "name", "total", "done", "speed", "path", "error")
LOGGER = logging.getLogger("Beamer.files")


def byte_count(value):
    """Decimal sizes for file offers, transfer progress and speeds on both desktops."""
    amount = max(0, float(value or 0))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1000 or unit == "TB":
            return f"{amount:.0f} B" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1000


def clipboard_status_suffix(item):
    """Explain the clipboard outcome separately from the rounded transfer size."""
    if item.get("direction") != "receive":
        return ""
    if item.get("state") == "complete" and item.get("clipboard_populated"):
        return " · " + tr("Ready to paste")
    if item.get("state") == "offered" and item.get("clipboard_over_limit"):
        limit = item.get("clipboard_limit")
        if limit:
            label = byte_count(limit)
            total = item.get("total")
            if total and total > limit and byte_count(total) == label:
                return "\n" + tr("Exceeds the {limit} copy-paste limit by {excess}. Accept to save instead.").format(
                    limit=label, excess=byte_count(total - limit))
            return "\n" + tr("Exceeds the {limit} copy-paste limit. Accept to save instead.").format(limit=label)
        return "\n" + tr("Exceeds the copy-paste limit. Accept to save instead.")
    return ""


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _wire_size(value):
    if isinstance(value, dict) and value.get("type") == "file":
        data = value.get("data")
        if (isinstance(data, dict) and data.get("kind") == "chunk"
                and set(value) == {"type", "data"}
                and set(data) == {"kind", "id", "offset", "bytes"}
                and isinstance(data.get("id"), str) and len(data["id"]) == 32
                and type(data.get("offset")) is int and data["offset"] >= 0
                and isinstance(data.get("bytes"), str) and data["bytes"].isascii()
                and '"' not in data["bytes"] and "\\" not in data["bytes"]):
            return 109 + len(str(data["offset"])) + len(data["bytes"]) + 24
    return len(json.dumps(value, ensure_ascii=True).encode("ascii")) + 24


def _integer(value, maximum):
    return type(value) is int and 0 <= value <= maximum


def _portable(path):
    if not isinstance(path, str) or not path or len(path.encode("utf-8")) > 1024:
        raise ValueError("Invalid file path")
    parts = path.split("/")
    if len(parts) > 32:
        raise ValueError(N_("Folder nesting is too deep"))
    for part in parts:
        if (not part or part in (".", "..") or len(part.encode("utf-8")) > 240
                or part[-1] in " ." or _RESERVED.fullmatch(part)
                or any(c in '<>:"\\|?*' or unicodedata.category(c).startswith("C") for c in part)):
            raise ValueError(N_("File name is not portable between computers"))
    return unicodedata.normalize("NFC", path).casefold()


def manifest_label(entries):
    """What a transfer is called: its one top-level name, or how many there are. The receiver
    derives it from the validated manifest, never from the offer's `name`, which the sender chose."""
    roots = {entry["path"].split("/")[0] for entry in entries}
    return entries[0]["path"].split("/")[0] if len(roots) == 1 else f"{len(roots)} items"


def validate_manifest(entries, limit=MAX_TOTAL_BYTES):
    """Validate the whole tree, including portable collisions and directory parents."""
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_ENTRIES:
        raise ValueError(N_("Too many files or an empty manifest"))
    if len(_json(entries)) > MAX_MANIFEST_BYTES:
        raise ValueError(N_("File manifest is too large"))
    seen, total = {}, 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Invalid file entry")
        key = _portable(entry.get("path"))
        if key in seen:
            raise ValueError(N_("File names collide on another platform"))
        kind = entry.get("kind")
        if kind not in ("file", "dir"):
            raise ValueError(N_("Only regular files and folders can be sent"))
        allowed = {"path", "kind"} if kind == "dir" else {"path", "kind", "size", "sha256"}
        if set(entry) != allowed:
            raise ValueError("Invalid file metadata")
        if kind == "file":
            if not _integer(entry.get("size"), limit) or not isinstance(entry.get("sha256"), str) or not _HASH.fullmatch(entry["sha256"]):
                raise ValueError("Invalid file size or hash")
            total += entry["size"]
            if total > limit:
                raise ValueError(N_("Files exceed the configured size limit"))
        seen[key] = kind
    for key in seen:
        parts = key.split("/")
        for index in range(1, len(parts)):
            if seen.get("/".join(parts[:index])) != "dir":
                raise ValueError("File parent is missing or is not a folder")
    return total


def resolved_parent(path):
    """Absolute path with its folders resolved once; the last component is left for the no-follow checks.

    /tmp and /var are links on macOS, and a user's /home can be one on Linux, so a path that merely
    passes through a link is ordinary. A link as the file or destination itself is still refused.
    """
    path = Path(os.path.abspath(os.fspath(path)))
    return Path(os.path.realpath(path.parent)) / path.name if path.name else path


def is_link(info):
    """True for symlinks and junctions. Cloud-sync placeholders (OneDrive Files On-Demand) are reparse
    points too but are ordinary files; Windows marks only links with the name-surrogate tag bit."""
    if stat.S_ISLNK(info.st_mode):
        return True
    if not getattr(info, "st_file_attributes", 0) & 0x400:
        return False
    return bool(getattr(info, "st_reparse_tag", 0) & 0x20000000)


def implicit_drag_item(name, info=None):
    """Hidden or system entries require an explicit selection of the item itself."""
    return (name.startswith(".") or name.casefold() in {"desktop.ini", "thumbs.db"}
            or bool(getattr(info, "st_file_attributes", 0)
                    & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM))
            or bool(getattr(info, "st_flags", 0) & getattr(stat, "UF_HIDDEN", 0)))


def _regular(info, directory=False):
    if is_link(info) or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError(N_("Symbolic links, special files and reparse points cannot be transferred"))


def _fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _open_regular(path, flags=os.O_RDONLY):
    """On POSIX, open each parent by descriptor so a swapped link is never followed."""
    path = Path(os.path.abspath(path))
    if os.name != "nt":
        directory = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in path.parts[1:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = child
            handle = os.open(path.name, flags | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        finally:
            os.close(directory)
    else:
        for parent in reversed(path.parents):
            _regular(parent.lstat(), directory=True)
        if not flags & os.O_CREAT:
            _regular(path.lstat())
        handle = os.open(path, flags | getattr(os, "O_BINARY", 0))
    try:
        _regular(os.fstat(handle))
        if os.name == "nt":
            _windows_final_path(handle, path)
    except Exception:
        os.close(handle)
        raise
    return handle


def _safe_directory(path):
    path = Path(os.path.abspath(path))
    if os.name != "nt":
        handle = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in path.parts[1:]:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=handle)
                except FileExistsError:
                    pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=handle)
                os.close(handle)
                handle = child
        finally:
            os.close(handle)
        return path
    for parent in [*reversed(path.parents), path]:
        try:
            _regular(parent.lstat(), directory=True)
        except FileNotFoundError:
            parent.mkdir(mode=0o700)
            _regular(parent.lstat(), directory=True)
    return path


def _open_directory(path):
    if os.name == "nt":
        return None
    path = Path(os.path.abspath(path))
    handle = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=handle)
            os.close(handle)
            handle = child
        return handle
    except Exception:
        os.close(handle)
        raise


def _parent_at(root, relative):
    handle = os.dup(root)
    try:
        parts = relative.split("/")
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=handle)
            os.close(handle)
            handle = child
        return handle, parts[-1]
    except Exception:
        os.close(handle)
        raise


def _windows_final_path(handle, expected):
    import ctypes
    import msvcrt
    from ctypes import wintypes
    function = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    function.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    function.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    length = function(msvcrt.get_osfhandle(handle), buffer, len(buffer), 0)
    if not length or length >= len(buffer):
        raise OSError("Cannot verify the source file's real path")
    actual = buffer.value
    if actual.startswith("\\\\?\\UNC\\"):
        actual = "\\\\" + actual[8:]
    elif actual.startswith("\\\\?\\"):
        actual = actual[4:]
    if os.path.normcase(os.path.abspath(actual)) != os.path.normcase(os.path.abspath(expected)):
        raise ValueError("A file path was redirected through a reparse point")


def _pin_windows_directory(path):
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    function = kernel.CreateFileW
    function.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                         wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    function.restype = wintypes.HANDLE
    # No FILE_SHARE_DELETE: a destination ancestor cannot be renamed beneath staging.
    handle = function(str(path), 0, 3, None, 3, 0x02200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise OSError(ctypes.get_last_error(), N_("Cannot protect the destination folder"))
    return handle


def _private_windows_directory(path):
    import ctypes
    from ctypes import wintypes
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = security.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p)
    convert.restype = wintypes.BOOL
    get_dacl = security.GetSecurityDescriptorDacl
    get_dacl.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL))
    get_dacl.restype = wintypes.BOOL
    set_info = security.SetNamedSecurityInfoW
    set_info.argtypes = (wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
    set_info.restype = wintypes.DWORD
    free = kernel.LocalFree
    free.argtypes = (ctypes.c_void_p,)
    free.restype = ctypes.c_void_p
    descriptor = ctypes.c_void_p()
    if not convert("D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)", 1, ctypes.byref(descriptor), None):
        raise OSError(ctypes.get_last_error(), N_("Cannot create private folder permissions"))
    try:
        present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), ctypes.c_void_p()
        if not get_dacl(descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)) or not present:
            raise OSError("Cannot read private folder permissions")
        result = set_info(str(path), 1, 0x80000004, None, None, dacl, None)
        if result:
            raise OSError(result, N_("Cannot protect received folder permissions"))
    finally:
        free(descriptor)


@lru_cache(maxsize=1)
def _mac_xattr_calls():
    import ctypes
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    setter, getter = libc.fsetxattr, libc.fgetxattr
    setter.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int)
    setter.restype = ctypes.c_int
    getter.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int)
    getter.restype = ctypes.c_ssize_t
    return setter, getter


def _mark_download(handle, path):
    if sys.platform == "darwin":
        import ctypes
        setter, getter = _mac_xattr_calls()
        value = f"0081;{int(time.time()):08x};Beamer;".encode("ascii")
        name = b"com.apple.quarantine"
        if setter(handle, name, value, len(value), 0, 0) != 0:
            raise OSError(ctypes.get_errno(), N_("Cannot mark received file as downloaded"))
        buffer = ctypes.create_string_buffer(1024)
        length = getter(handle, name, buffer, len(buffer), 0, 0)
        if length != len(value) or buffer.raw[:length] != value:
            raise OSError(N_("Cannot verify received file's download marker"))
    elif os.name == "nt":
        marker = str(path) + ":Zone.Identifier"
        value = "[ZoneTransfer]\r\nZoneId=3\r\n"
        with open(marker, "x", encoding="ascii", newline="") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        with open(marker, encoding="ascii", newline="") as stream:
            if stream.read() != value:
                raise OSError(N_("Cannot verify received file's download marker"))


def _monotonic():
    # Looked up on every call so tests that patch time.monotonic still steer the worker's deadlines.
    return time.monotonic()


def _receive_enabled(settings, peer, *, clipboard=False):
    return settings.get("files_receive_available", True) and (
        settings.get("files_receive", False)
        or peer in settings.get("files_receive_peers", ())
        or (clipboard and settings.get("clipboard_file_paste", False)))


def valid_receive_peers(peers):
    return (isinstance(peers, list) and len(peers) <= MAX_PEERS
            and all(isinstance(peer, str) and _ID.fullmatch(peer) for peer in peers))


def receive_prompt_text(peer, name, size):
    return (
        tr("{peer} wants to send {name} ({size}).").format(peer=peer, name=name, size=size),
        tr("Allow file transfers from {peer}?").format(peer=peer),
    )


def transfer_name(item):
    name = item.get("name")
    return tr(name) if name == "Preparing files" or name == "Files" and not item.get("total") else name


def send_status_text(state, peer, error=""):
    if state == "paused":
        return tr("The transfer to {peer} paused when the connection was interrupted. Choose Resume in Transfers.").format(peer=peer)
    if state == "paste_limit":
        return tr("These files are too large to paste on {peer}. On {peer}, choose Accept in Transfers.").format(peer=peer)
    if state == "paste_manual":
        return tr("{peer} needs permission to save these files. On {peer}, choose Accept in Transfers.").format(peer=peer)
    if state == "paste_failed":
        return tr("{peer} saved the files but couldn’t copy them to its clipboard. Open Transfers on {peer} to find them.").format(peer=peer)
    if state in ("offered", "awaiting_accept"):
        return tr("Waiting for {peer} to accept").format(peer=peer)
    if state == "rejected" and error == N_("Declined"):
        return tr("{peer} declined").format(peer=peer)
    if state not in ("error", "rejected"):
        return ""
    if error == "Receiving files is switched off":
        return tr("{peer} isn’t accepting files. On {peer}, turn on Allow incoming file offers in Transfers.").format(peer=peer)
    if error == "No destination folder":
        return tr("{peer} has nowhere to save the files. Choose a folder in Transfers on {peer}.").format(peer=peer)
    if error == "Invalid file offer or size limit exceeded":
        return tr("These files exceed the Incoming size limit on {peer}. Send a smaller selection.").format(peer=peer)
    if error in ("Files exceed the configured size or entry limit", "Files exceed the configured size limit",
                 "Too many files", "File manifest is too large", "Too many files or an empty manifest",
                 "Choose at least one file or folder"):
        return tr("This transfer to {peer} exceeds Beamer’s limit. Send a smaller selection.").format(peer=peer)
    if error == "There is not enough free space":
        return tr("{peer} is short of space. Free up space on {peer} before sending the files again.").format(peer=peer)
    if "Cannot protect received folder permissions" in error or "Cannot protect the destination folder" in error:
        return tr("{peer} couldn’t save the files securely. Choose another folder in Transfers on {peer}.").format(peer=peer)
    if error == "Too many offers are waiting from this computer":
        return tr("{peer} has too many waiting offers. Accept or decline one in Transfers on {peer}.").format(peer=peer)
    if error in ("Four file transfers are already active", "Too many file transfers"):
        return tr("Too many transfers are active. Wait for one to finish before sending to {peer}.").format(peer=peer)
    if error == "The offer expired":
        return tr("{peer} didn’t accept the files in time. Send them again.").format(peer=peer)
    if error == "This device cannot receive files":
        return tr("File sharing with {peer} is unavailable. Check that Beamer is connected on {peer}.").format(peer=peer)
    if error in ("File name is not portable between computers", "File names collide on another platform",
                 "Invalid file path", "Folder nesting is too deep", "Send files, or zip folders first."):
        return tr("{peer} can’t use these file names or folders. Zip the selection and send the zip file.").format(peer=peer)
    if error == "Symbolic links, special files and reparse points cannot be transferred":
        return tr("A shortcut or special file can’t be sent to {peer}. Choose the original file.").format(peer=peer)
    if error.startswith(("A source file changed", "A source folder changed")):
        return tr("The files changed while sending to {peer}. Send them again when editing has finished.").format(peer=peer)
    return tr("Beamer couldn’t copy the files to {peer}. Check that both computers can access the folders.").format(peer=peer)


class FileTransfers:
    """All public methods are safe on a GUI thread; disk work runs on worker threads.

    send(peer, message) must return promptly and True only when it accepted this frame for the
    current encrypted link. receive accepts a decoded {type: 'file', data: ...} envelope.
    """
    _clock = staticmethod(_monotonic)
    _clipboard_staged = ()

    def __init__(self, send, settings, offered=None, *, clipboard_ready=None, trusted_peer=None,
                 receive_consent=None, send_notice=None, clock=None, cleanup_clipboard_on_close=True):
        self._send = send
        self._settings = settings
        # Called on the file worker when an offer needs the user's Accept; the app must surface it.
        self._offered = offered
        self._receive_consent = receive_consent
        self._send_notice = send_notice
        # Called on the file worker after an auto-accepted clipboard paste finishes verification.
        self._clipboard_ready = clipboard_ready
        self._trusted_peer = trusted_peer
        self._clock = _monotonic if clock is None else clock
        self._cleanup_clipboard_on_close = bool(cleanup_clipboard_on_close)
        self._states = {}
        self._peers = {}
        self._peer_epochs = {}
        self._views = {}
        self._drag_manifests = {}
        self._cancelled_drags = deque(maxlen=MAX_RECORDS)
        self._events = {}
        self._pending_offers = {}
        self._receiving = {}
        self._known_peers = set()
        self._clipboard_staged = []
        self._staging_swept = False
        self._lock = threading.Lock()
        self._queue = queue.Queue(maxsize=1024)
        self._local = {}
        self._wake = threading.Event()
        self._closed = False
        self._preparers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="beamer-file-scan")
        self._worker = None

    def _put(self, action, *args):
        with self._lock:
            if not self._closed:
                name = action.__name__
                target = args[0] if args else None
                key = ("peer" if name in ("_up", "_down") else name, target)
                if name == "_forget":
                    self._local.pop(("peer", target), None)
                # One pending action of each kind per bounded peer/transfer, never per frame.
                self._local[key] = (action, args)
                self._start_worker()
                self._wake.set()

    def _start_worker(self):
        if self._worker is None:
            self._worker = threading.Thread(target=self._run, name="beamer-files", daemon=True)
            self._worker.start()

    def peer_up(self, peer, caps):
        if not isinstance(peer, bytes) or len(peer) != 16:
            return
        with self._lock:
            if peer not in self._known_peers and len(self._known_peers) >= MAX_PEERS:
                return
            if peer not in self._known_peers:
                # Queued callbacks must stay stale even after this peer is forgotten and paired again.
                self._peer_epochs[peer] = object()
            self._known_peers.add(peer)
        mode = "v2" if (CAPABILITY in caps and V2_CAPABILITY in caps) else ("v1" if CAPABILITY in caps else False)
        self._put(self._up, peer, mode)

    def peer_down(self, peer):
        with self._lock:
            if peer not in self._known_peers:
                return
            self._peer_epochs[peer] = object()
        self._put(self._down, peer)

    def forget_peer(self, peer):
        """Unpairing is terminal; a transient disconnect should use peer_down instead."""
        with self._lock:
            if peer not in self._known_peers:
                return
            self._peer_epochs[peer] = object()
            for ident, row in self._views.items():
                if row["peer"] == peer.hex() and row["state"] not in TERMINAL:
                    event = self._events.get(ident)
                    if event:
                        event.set()
            for ident, pending_peer in self._pending_offers.items():
                if pending_peer == peer:
                    self._events[ident].set()
        self._put(self._forget, peer)

    def settings_changed(self):
        settings = dict(self._settings())
        limit = self._limit(settings)
        paste_limit = self._clipboard_paste_limit(settings)
        destination = os.path.abspath(settings.get("files_destination") or str(Path.home() / "Downloads" / "Beamer"))
        paste_destination = str(resolved_parent(self._clipboard_stage_root(settings)))
        with self._lock:
            for ident, (total, accepted_destination, is_clipboard, is_clipboard_auto,
                        peer, consent_required) in self._receiving.items():
                if is_clipboard_auto:
                    if (not settings.get("clipboard_file_paste", False) or total > paste_limit
                            or total > limit
                            or accepted_destination is not None and accepted_destination != paste_destination):
                        self._events[ident].set()
                else:
                    receive_ok = settings.get("files_receive_available", True) and (
                        consent_required or _receive_enabled(settings, peer, clipboard=is_clipboard))
                    if (not receive_ok or total > limit
                            or accepted_destination is not None and accepted_destination != destination):
                        self._events[ident].set()
        self._put(self._settings_changed)

    def receive(self, peer, message):
        if not isinstance(message, dict) or getattr(message, "malformed", False):
            return
        try:
            size = _wire_size(message)
            if size > V2_FRAME_BYTES:
                return
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return
        data = message.get("data") if message.get("type") == "file" else message
        if isinstance(data, dict):
            with self._lock:
                if self._closed or peer not in self._known_peers:
                    return
                epoch = self._peer_epochs.get(peer)
                try:
                    self._queue.put_nowait((self._receive, (peer, dict(data), size, epoch)))
                except queue.Full:
                    return  # A lost remote frame is recoverable; local revocation is not.
                self._start_worker()
                self._wake.set()

    def offer(self, peer, paths, *, regular_files_only=False, drag=False, clipboard=False, source_context=nullcontext):
        ident = uuid.uuid4().hex
        event = threading.Event()
        failed = None
        with self._lock:
            if self._closed:
                return ident
            if (len(self._pending_offers) >= MAX_ACTIVE
                    or sum(not event.is_set() for event in self._events.values()) >= MAX_ACTIVE):
                failed = self._views[ident] = dict(id=ident, peer=peer.hex(), direction="send", state="error",
                                         name=N_("Files"), total=0, done=0, speed=0, path="",
                                         error=N_("Four file transfers are already active"))
                self._trim_views()
            else:
                self._events[ident] = event
                self._pending_offers[ident] = peer
        if failed:
            self._announce_send_status(failed)
            return ident
        self._put(self._offer, ident, peer, list(paths), event, regular_files_only, drag,
                  bool(clipboard and not drag), source_context)
        return ident

    def offer_clipboard(self, peer, paths, *, source_context=nullcontext):
        """Offer files copied onto the local clipboard for seamless cross-computer paste."""
        return self.offer(peer, paths, clipboard=True, source_context=source_context)

    def cleanup_clipboard_staging(self, *, all_staged=False, max_age=None):
        """Remove expired or all temporary staging folders created by clipboard auto-paste."""
        with self._lock:
            if self._closed:
                self._prune_clipboard_staging(all_staged=all_staged, max_age=max_age)
                return
        self._prune_clipboard_staging(all_staged=all_staged, max_age=max_age)

    def accept(self, ident):
        with self._lock:
            if ident not in self._events:
                return
        self._put(self._accept, ident)

    def receive_consent_pending(self, ident, peer):
        with self._lock:
            row = self._views.get(ident, {})
            event = self._events.get(ident)
            return (row.get("peer") == peer and row.get("state") == "offered"
                    and row.get("receive_consent") and event is not None and not event.is_set())

    def respond_to_offer(self, ident, allow):
        self._put(self._respond_to_offer, ident, bool(allow))

    def commit_drag(self, peer, ident):
        """Commit an outgoing drag to its peer after the source's release or home drop."""
        self._put(self._commit_drag, ident, peer)

    def notify_drop(self, peer, ident):
        """Surface the native drop; consent is handled by a promise read or directory-only success."""
        with self._lock:
            if ident not in self._events:
                return
            epoch = self._peer_epochs.get(peer)
        self._put(self._notify_drop, ident, peer, epoch)

    def accept_drop(self, peer, ident):
        """Accept after a promise read, or a successful native drop with directories only.

        The caller establishes native success; even a zero-byte file still requires a read.
        """
        with self._lock:
            if ident not in self._events:
                return
        self._put(self._accept_drop, ident, peer)

    def cancel(self, ident):
        with self._lock:
            event = self._events.get(ident)
            if event is None:
                return
            event.set()
        self._put(self._cancel, ident)

    def cancel_drag(self, peer, ident):
        """Remember cancellation even if its higher-priority control overtook the file offer."""
        with self._lock:
            key = (peer, ident)
            if key not in self._cancelled_drags:
                self._cancelled_drags.append(key)
            row = self._views.get(ident, {})
            matches = row.get("peer") == peer.hex() or self._pending_offers.get(ident) == peer
        if matches:
            self.cancel(ident)

    def resume(self, ident):
        with self._lock:
            if ident not in self._events:
                return
        self._put(self._resume, ident)

    def snapshot(self):
        with self._lock:
            return [dict(row) for row in self._views.values()]

    def drag_manifest(self, ident):
        """Only complete, validated metadata may be exposed to a native file promise."""
        with self._lock:
            return [dict(entry) for entry in self._drag_manifests.get(ident, ())]

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for event in self._events.values():
                event.set()
            self._wake.set()
        self._preparers.shutdown(wait=True, cancel_futures=True)
        if self._worker is not None:
            self._worker.join(timeout=30)
        if self._cleanup_clipboard_on_close:
            self._prune_clipboard_staging(all_staged=True)

    def _run(self):
        while True:
            with self._lock:
                closed = self._closed
                work = None
                if not closed:
                    if self._local:
                        urgent = next((key for key in self._local if key[0] in ("_settings_changed", "_forget", "_cancel")), None)
                        key = urgent if urgent is not None else next(iter(self._local))
                        work = self._local.pop(key)
                    else:
                        try:
                            work = self._queue.get_nowait()
                        except queue.Empty:
                            self._wake.clear()
            if closed:
                for transfer in self._states.values():
                    self._cleanup(transfer)
                return
            if work is None:
                self._tick()
                active = any(transfer["state"] not in TERMINAL for transfer in self._states.values())
                self._wake.wait(timeout=1 if active else None)
                continue
            action, args = work
            try:
                action(*args)
            except Exception as error:
                ident = args[0] if args and isinstance(args[0], str) else None
                if ident in self._states:
                    self._fail(self._states[ident], str(error))

    def _publish(self, transfer):
        transfer["speed"] = (transfer["done"] - transfer.get("start_done", 0)) / max(.001, time.monotonic() - transfer.get("started", time.monotonic())) if transfer["state"] == "transferring" else 0
        with self._lock:
            previous_state = self._views.get(transfer["id"], {}).get("state")
            self._views[transfer["id"]] = {key: transfer[key] for key in _FIELDS}
            manifest = transfer.get("manifest")
            if transfer["id"] not in self._drag_manifests and manifest and (transfer["direction"] == "send" or transfer["state"] in
                             ("offered", "transferring", "paused", "complete")):
                self._drag_manifests[transfer["id"]] = tuple(dict(entry) for entry in manifest)
            if transfer["direction"] == "receive" and transfer["state"] not in TERMINAL:
                self._receiving[transfer["id"]] = (
                    transfer["total"], transfer.get("destination"),
                    bool(transfer.get("clipboard")), bool(transfer.get("clipboard_auto")),
                    transfer["peer"], bool(transfer.get("consent_required")),
                )
            else:
                self._receiving.pop(transfer["id"], None)
            if transfer.get("paths"):
                self._views[transfer["id"]]["paths"] = list(transfer["paths"])
            if transfer.get("clipboard"):
                self._views[transfer["id"]]["clipboard"] = True
            if transfer.get("clipboard_auto"):
                self._views[transfer["id"]]["clipboard_auto"] = True
            if transfer.get("clipboard_over_limit"):
                self._views[transfer["id"]]["clipboard_over_limit"] = True
                if transfer.get("clipboard_limit") is not None:
                    self._views[transfer["id"]]["clipboard_limit"] = transfer["clipboard_limit"]
            if transfer.get("clipboard_populated"):
                self._views[transfer["id"]]["clipboard_populated"] = True
            if transfer.get("consent_required"):
                self._views[transfer["id"]]["consent_required"] = True
            if transfer.get("consent_announced") and not transfer.get("consent_given"):
                self._views[transfer["id"]]["receive_consent"] = True
            self._trim_views()
        if previous_state != transfer["state"]:
            if transfer["direction"] == "send" and transfer["state"] in ("rejected", "error", "paused"):
                self._announce_send_status(transfer)
            LOGGER.info("File transfer %s %s: %s -> %s (%s/%s bytes)",
                        transfer["id"], transfer["direction"], previous_state or "new",
                        transfer["state"], transfer["done"], transfer["total"])
            if transfer["state"] == "rejected":
                LOGGER.info("File transfer %s %s rejected: %s",
                            transfer["id"], transfer["direction"], transfer["error"])

    def _trim_views(self):
        while len(self._views) > MAX_RECORDS:
            old = next((key for key, value in self._views.items() if value["state"] in TERMINAL), None)
            if old is None:
                break
            del self._views[old]
            self._drag_manifests.pop(old, None)

    def _new(self, ident, peer, direction):
        if sum(t["state"] not in TERMINAL for t in self._states.values()) >= MAX_ACTIVE:
            raise ValueError(N_("Four file transfers are already active"))
        while len(self._states) >= MAX_RECORDS:
            old = next((key for key, value in self._states.items() if value["state"] in TERMINAL), None)
            if old is None:
                raise ValueError(N_("Too many file transfers"))
            del self._states[old]
            with self._lock:
                self._views.pop(old, None)
                self._drag_manifests.pop(old, None)
                self._events.pop(old, None)
        event = threading.Event()
        with self._lock:
            event = self._events.setdefault(ident, event)
            if (peer, ident) in self._cancelled_drags:
                event.set()
        transfer = dict(id=ident, peer=peer.hex(), peer_id=peer, direction=direction,
                        state="offered", name=N_("Preparing files"), total=0, done=0,
                        speed=0, path="", error="", event=event, accepted=False,
                        manifest=None, last_sent=self._clock(), stage=None, offered_at=self._clock())
        self._states[ident] = transfer
        self._publish(transfer)
        return transfer

    def _limit(self, settings=None):
        # Keep the existing profile key and the number the user entered. Both
        # controls now specify decimal MB. The protocol byte ceiling is unchanged.
        limit = (self._settings() if settings is None else settings).get("files_max_mib", 1024)
        if type(limit) not in (int, float) or not 0 < limit <= MAX_TRANSFER_MB:
            limit = 1024
        return int(limit * MB)

    def _clipboard_paste_limit(self, settings=None):
        current = self._settings() if settings is None else settings
        raw = current.get("clipboard_file_paste_max_mb")
        if raw is None:
            raw = current.get("clipboard_file_paste_max_mib", DEFAULT_CLIPBOARD_PASTE_MAX_MB)
        if type(raw) not in (int, float) or not 0 < raw <= MAX_TRANSFER_MB:
            raw = DEFAULT_CLIPBOARD_PASTE_MAX_MB
        return min(int(raw * MB), self._limit(current))

    def _clipboard_stage_root(self, settings=None):
        current = self._settings() if settings is None else settings
        configured = current.get("clipboard_file_paste_dir")
        if configured:
            return Path(os.path.abspath(configured))
        base = current.get("files_destination")
        if base:
            return Path(os.path.abspath(base)) / CLIPBOARD_STAGE_DIR_NAME
        uid = getattr(os, "getuid", lambda: "user")()
        return Path(tempfile.gettempdir()) / f"beamer-clipboard-{uid}"

    def _is_trusted_clipboard_peer(self, peer, settings=None):
        current = self._settings() if settings is None else settings
        if self._trusted_peer is not None:
            try:
                if not self._trusted_peer(peer):
                    return False
            except Exception:
                return False
        trusted = current.get("clipboard_file_paste_trusted_peers")
        if trusted is None:
            return True
        normalised = {item.hex() if isinstance(item, bytes) else str(item).lower() for item in trusted}
        return peer.hex().lower() in normalised

    def _clipboard_stage_settings(self, settings=None):
        current = self._settings() if settings is None else settings
        max_keep = current.get("clipboard_file_paste_max_staged", CLIPBOARD_STAGE_MAX_KEEP)
        if type(max_keep) is not int or max_keep < 1:
            max_keep = CLIPBOARD_STAGE_MAX_KEEP
        ttl = current.get("clipboard_file_paste_ttl_seconds", CLIPBOARD_STAGE_TTL_SECONDS)
        if type(ttl) not in (int, float) or ttl <= 0:
            ttl = CLIPBOARD_STAGE_TTL_SECONDS
        return max_keep, float(ttl)

    def _prune_clipboard_staging(self, *, all_staged=False, max_age=None):
        if not self._clipboard_staged:
            # Nothing staged: an idle worker tick reads no settings and touches no disk.
            return
        max_keep, default_ttl = self._clipboard_stage_settings()
        ttl = default_ttl if max_age is None else float(max_age)
        now = self._clock()
        remove = []
        with self._lock:
            if all_staged:
                remove = list(self._clipboard_staged)
                self._clipboard_staged.clear()
            else:
                kept = []
                for item in self._clipboard_staged:
                    path, completed_at, ident = item
                    if now - completed_at >= ttl:
                        remove.append(item)
                    else:
                        kept.append(item)
                while len(kept) > max_keep:
                    remove.append(kept.pop(0))
                self._clipboard_staged = kept
        for path, _completed_at, _ident in remove:
            try:
                target = Path(path)
                if target.name.startswith("Beamer-clip-"):
                    shutil.rmtree(target, ignore_errors=True)
            except OSError:
                pass

    def _remove_expired_staging(self, root):
        if self._staging_swept:
            return
        self._staging_swept = True
        _keep, ttl = self._clipboard_stage_settings()
        with self._lock:
            staged = {path for path, _completed_at, _ident in self._clipboard_staged}
        try:
            for item in list(os.scandir(root)):
                if (item.name.startswith("Beamer-clip-") and item.path not in staged
                        and item.is_dir(follow_symlinks=False)
                        and time.time() - item.stat(follow_symlinks=False).st_mtime >= ttl):
                    shutil.rmtree(item.path, ignore_errors=True)
        except OSError:
            LOGGER.warning("Could not remove expired clipboard files", exc_info=True)

    def _is_v2(self, peer):
        return self._peers.get(peer) == "v2"

    def _chunk_bytes(self, peer):
        return V2_CHUNK_BYTES if self._is_v2(peer) else CHUNK_BYTES

    def _frame_bytes(self, peer):
        return V2_FRAME_BYTES if self._is_v2(peer) else FRAME_BYTES

    def _window_bytes(self, peer):
        return V2_WINDOW_BYTES if self._is_v2(peer) else CHUNK_BYTES

    def _up(self, peer, capable):
        self._peers[peer] = capable
        for transfer in list(self._states.values()):
            if transfer["peer_id"] == peer and transfer["state"] == "paused" and capable and transfer["direction"] == "send":
                self._resume(transfer["id"])

    def _forget(self, peer):
        for transfer in self._states.values():
            if transfer["peer_id"] == peer and transfer["state"] not in TERMINAL:
                self._cancel(transfer["id"])
        self._peers.pop(peer, None)
        with self._lock:
            pending = self._local.get(("peer", peer))
            if pending is None or pending[0].__name__ != "_up":
                self._known_peers.discard(peer)
                self._peer_epochs.pop(peer, None)

    def _settings_changed(self):
        settings = self._settings()
        limit = self._limit(settings)
        paste_limit = self._clipboard_paste_limit(settings)
        destination = os.path.abspath(settings.get("files_destination") or str(Path.home() / "Downloads" / "Beamer"))
        paste_destination = str(resolved_parent(self._clipboard_stage_root(settings)))
        for transfer in self._states.values():
            if transfer["direction"] == "receive" and transfer["state"] not in TERMINAL:
                if transfer.get("clipboard_auto"):
                    if (not settings.get("clipboard_file_paste", False)
                            or transfer["total"] > paste_limit or transfer["total"] > limit
                            or transfer.get("destination", paste_destination) != paste_destination):
                        self._cancel(transfer["id"])
                else:
                    receive_ok = settings.get("files_receive_available", True) and (
                        transfer.get("consent_required") or _receive_enabled(
                            settings, transfer["peer"], clipboard=transfer.get("clipboard")))
                    if (not receive_ok or transfer["total"] > limit
                            or transfer.get("destination", destination) != destination):
                        self._cancel(transfer["id"])

    def _down(self, peer):
        self._peers.pop(peer, None)
        for transfer in self._states.values():
            if transfer["peer_id"] == peer and transfer["state"] not in TERMINAL:
                self._close_source_handle(transfer)
                self._close_target_handle(transfer)
                transfer["state"] = "paused"
                self._publish(transfer)

    def _body(self, peer, data):
        if not self._peers.get(peer):
            return False
        message = {"type": "file", "data": data}
        if _wire_size(message) > self._frame_bytes(peer):
            raise ValueError("File frame exceeds its wire limit")
        try:
            return bool(self._send(peer, message))
        except Exception:
            return False

    def _emit(self, transfer, kind, **data):
        if kind == "complete" and transfer.get("clipboard_auto") and not transfer.get("clipboard_populated"):
            data["paste"] = "failed"
        if (kind == "manifest_ack" and transfer.get("clipboard") and transfer["state"] == "offered"
                and not transfer.get("clipboard_auto")):
            data["paste"] = "limit" if transfer.get("clipboard_over_limit") else "manual"
        transfer["last_sent"] = self._clock()
        ok = self._body(transfer["peer_id"], dict(kind=kind, id=transfer["id"], **data))
        if not ok and transfer["state"] not in TERMINAL:
            self._close_source_handle(transfer)
            self._close_target_handle(transfer)
            transfer["state"] = "paused"
            self._publish(transfer)
        return ok

    def _offer(self, ident, peer, paths, event, regular_files_only=False, drag=False, clipboard=False, source_context=nullcontext):
        try:
            transfer = self._new(ident, peer, "send")
        except ValueError as error:
            event.set()
            with self._lock:
                self._pending_offers.pop(ident, None)
                self._events.pop(ident, None)
                failed = self._views[ident] = dict(id=ident, peer=peer.hex(), direction="send", state="error",
                                         name=N_("Files"), total=0, done=0, speed=0, path="", error=str(error))
                self._trim_views()
            self._announce_send_status(failed)
            return
        with self._lock:
            self._pending_offers.pop(ident, None)
        if event.is_set():
            self._terminate(transfer, "cancelled", N_("Cancelled"))
            return
        transfer["regular_files_only"] = regular_files_only
        transfer["drag"] = drag
        transfer["clipboard"] = bool(clipboard and not drag)
        transfer["source_context"] = source_context
        if not self._peers.get(peer):
            self._fail(transfer, N_("This device cannot receive files"))
            return
        limit = self._limit()
        def scan():
            with source_context():
                if regular_files_only:
                    return self._scan(paths, limit, event, regular_files_only=True)
                return self._scan(paths, limit, event, drag=True) if drag else self._scan(paths, limit, event)
        future = self._preparers.submit(scan)
        def prepared(result):
            try:
                self._put(self._prepared, ident, result.result(), None)
            except Exception as error:
                self._put(self._prepared, ident, None, str(error))
        future.add_done_callback(prepared)

    @staticmethod
    def _scan(paths, limit, event, *, regular_files_only=False, drag=False):
        if not paths or len(paths) > MAX_ENTRIES:
            raise ValueError(N_("Choose at least one file or folder"))
        entries, sources = [], {}
        total = 0
        def visit(path, relative, *, explicit=False):
            nonlocal total
            if event.is_set():
                raise ValueError(N_("File transfer cancelled"))
            info = path.lstat()
            if drag and not explicit and implicit_drag_item(path.name, info):
                return
            _portable(relative)
            if regular_files_only and not stat.S_ISREG(info.st_mode):
                raise ValueError(N_("Send files, or zip folders first."))
            if stat.S_ISDIR(info.st_mode):
                _regular(info, directory=True)
                entries.append(dict(path=relative, kind="dir"))
                sources[relative] = (str(path), _fingerprint(info))
                if len(entries) > MAX_ENTRIES:
                    raise ValueError(N_("Too many files"))
                with os.scandir(path) as children:
                    for child in children:
                        visit(Path(child.path), relative + "/" + child.name)
                if _fingerprint(path.lstat()) != _fingerprint(info):
                    raise ValueError(N_("A source folder changed while preparing"))
            else:
                _regular(info)
                total += info.st_size
                if total > limit or len(entries) >= MAX_ENTRIES:
                    raise ValueError(N_("Files exceed the configured size or entry limit"))
                digest = hashlib.sha256()
                with os.fdopen(_open_regular(path), "rb") as source:
                    descriptor_stamp = _fingerprint(os.fstat(source.fileno()))
                    path_stamp = _fingerprint(info)
                    # CPython #157671: Windows path stat uses creation time, fstat uses change time.
                    if (descriptor_stamp[:4] != path_stamp[:4]
                            or sys.platform != "win32" and descriptor_stamp[4] != path_stamp[4]):
                        raise ValueError(N_("A source file changed while preparing"))
                    while True:
                        if event.is_set():
                            raise ValueError(N_("File transfer cancelled"))
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                    if _fingerprint(os.fstat(source.fileno())) != descriptor_stamp:
                        raise ValueError(N_("A source file changed while preparing"))
                entries.append(dict(path=relative, kind="file", size=info.st_size, sha256=digest.hexdigest()))
                sources[relative] = (str(path), descriptor_stamp)
        for raw in paths:
            path = resolved_parent(raw)
            visit(path, path.name, explicit=True)
        validate_manifest(entries, limit)
        return entries, sources

    def _prepared(self, ident, prepared, error):
        transfer = self._states.get(ident)
        if transfer is None or transfer["state"] in TERMINAL:
            return
        if error:
            if transfer.get("regular_files_only"):
                self._terminate(transfer, "error", error)
            else:
                self._fail(transfer, error)
            return
        if transfer.get("regular_files_only") and not self._peers.get(transfer["peer_id"]):
            self._fail(transfer, N_("Phone disconnected while preparing. Drop the files again.")
                       if feature_flags.PHONE_FEATURES else
                       N_("Destination disconnected while preparing. Drop the files again."))
            return
        entries, sources = prepared
        transfer.update(manifest=entries, sources=sources, digest=hashlib.sha256(_json(entries)).hexdigest(),
                        total=validate_manifest(entries, self._limit()), name=manifest_label(entries))
        self._file_index(transfer)
        self._send_offer(transfer)

    def _file_index(self, transfer):
        files, ends, at = [], [], 0
        for entry in transfer["manifest"]:
            if entry["kind"] == "file" and entry["size"]:
                files.append((entry, at))
                at += entry["size"]
                ends.append(at)
        transfer.update(files=files, ends=ends)

    def _send_offer(self, transfer):
        transfer["state"] = "awaiting_accept"
        self._publish(transfer)
        extra = {}
        if transfer.get("drag"):
            extra["drag"] = True
        elif transfer.get("clipboard"):
            extra["clipboard"] = True
        if self._emit(transfer, "offer", manifest=transfer["digest"], count=len(transfer["manifest"]),
                      total=transfer["total"], name=transfer["name"], **extra):
            self._page(transfer, 0)
            if (not transfer.get("clipboard") and not transfer.get("waiting_announced")
                    and (not transfer.get("drag") or transfer.get("drag_committed"))):
                transfer["waiting_announced"] = True
                self._announce_send_status(transfer)

    def _announce_send_status(self, transfer):
        if self._send_notice is not None:
            try:
                self._send_notice({key: transfer[key] for key in _FIELDS})
            except Exception:
                LOGGER.exception("Could not announce file send status %s", transfer["id"])

    def _page(self, transfer, start):
        if start < len(transfer["manifest"]):
            entries = transfer["manifest"][start:start + PAGE_ENTRIES]
            while entries:
                message = {"type": "file", "data": dict(kind="manifest", id=transfer["id"],
                           manifest=transfer["digest"], start=start, entries=entries)}
                if _wire_size(message) <= FRAME_BYTES:
                    break
                entries.pop()
            if not entries:
                raise ValueError("A manifest entry exceeds its wire limit")
            self._emit(transfer, "manifest", manifest=transfer["digest"], start=start,
                       entries=entries)

    def _receive(self, peer, data, size=0, epoch=None):
        with self._lock:
            if epoch is not None and epoch != self._peer_epochs.get(peer):
                return
        ident = data.get("id")
        if not self._peers.get(peer) or not isinstance(ident, str) or not _ID.fullmatch(ident):
            return
        if size > self._frame_bytes(peer):
            return
        transfer = self._states.get(ident)
        if transfer and transfer["peer_id"] != peer:
            return
        try:
            kind = data.get("kind")
            if kind == "offer":
                self._incoming_offer(peer, data, transfer)
                return
            if transfer is None:
                if kind in ("ready", "resume"):
                    self._body(peer, dict(kind="cancel", id=ident))
                return
            if kind == "cancel" and transfer["state"] != "complete":
                self._terminate(transfer, "cancelled", N_("Cancelled by the other computer"))
                return
            if transfer["state"] in TERMINAL:
                if transfer["state"] == "complete" and kind in ("resume", "finish"):
                    self._emit(transfer, "complete", manifest=transfer["digest"])
                return
            if kind in ("reject", "error"):
                self._terminate(transfer, "rejected" if kind == "reject" else "error",
                                str(data.get("reason", N_("Transfer refused")))[:240])
            elif transfer["direction"] == "receive":
                self._receive_data(transfer, kind, data)
            else:
                self._send_data(transfer, kind, data)
        except Exception as error:
            if transfer and transfer["state"] not in TERMINAL:
                self._fail(transfer, str(error))
            elif transfer is None:
                self._body(peer, dict(kind="reject", id=ident, reason=str(error)[:240]))

    def _incoming_offer(self, peer, data, transfer):
        ident = data["id"]
        with self._lock:
            cancelled = (peer, ident) in self._cancelled_drags
        if cancelled:
            self._body(peer, dict(kind="cancel", id=ident))
            return
        if transfer:
            if transfer["direction"] != "receive" or data.get("manifest") != transfer.get("digest"):
                return
            if transfer["state"] == "complete":
                self._emit(transfer, "complete", manifest=transfer["digest"])
            elif transfer["state"] in TERMINAL:
                self._emit(transfer, "reject", reason=N_("This transfer has ended"))
            elif transfer["accepted"]:
                self._ready(transfer)
            else:
                self._emit(transfer, "manifest_ack", next=len(transfer["manifest"] or []))
            return
        settings = self._settings()
        is_drag = data.get("drag") is True
        is_clipboard = (not is_drag) and (data.get("clipboard") is True)
        receive_ok = _receive_enabled(settings, peer.hex(), clipboard=is_clipboard)
        needs_consent = (not receive_ok and not is_clipboard and self._receive_consent is not None
                         and settings.get("files_receive_available", True))
        if not (receive_ok or needs_consent):
            reason = N_("Receiving files is switched off") if settings.get("files_receive_available", True) else N_("No destination folder")
            self._body(peer, dict(kind="reject", id=ident, reason=reason))
            return
        waiting = sum(t["direction"] == "receive" and t["peer_id"] == peer and not t["accepted"]
                      and t["state"] not in TERMINAL for t in self._states.values())
        if waiting >= MAX_WAITING_PER_PEER:
            self._body(peer, dict(kind="reject", id=ident, reason=N_("Too many offers are waiting from this computer")))
            return
        if (not isinstance(data.get("manifest"), str) or not _HASH.fullmatch(data["manifest"])
                or not _integer(data.get("count"), MAX_ENTRIES) or data["count"] < 1
                or not _integer(data.get("total"), self._limit(settings))):
            raise ValueError(N_("Invalid file offer or size limit exceeded"))
        name = data.get("name")
        if not isinstance(name, str) or not 1 <= len(name) <= 240 or any(unicodedata.category(c).startswith("C") for c in name):
            raise ValueError("Invalid transfer name")
        transfer = self._new(ident, peer, "receive")
        if transfer["event"].is_set():
            self._terminate(transfer, "cancelled", N_("Cancelled"))
            self._body(peer, dict(kind="cancel", id=ident))
            return
        transfer.update(manifest=[], count=data["count"], total=data["total"], digest=data["manifest"], name=name,
                        state="awaiting_accept", manifest_bytes=0, drag=is_drag, clipboard=is_clipboard,
                        consent_required=needs_consent)
        self._publish(transfer)

    def _receive_data(self, transfer, kind, data):
        if kind == "manifest" and not transfer["accepted"]:
            if data.get("manifest") != transfer["digest"]:
                raise ValueError("Manifest changed")
            start, entries = data.get("start"), data.get("entries")
            if not _integer(start, MAX_ENTRIES) or not isinstance(entries, list) or not 1 <= len(entries) <= PAGE_ENTRIES:
                raise ValueError("Invalid manifest page")
            current = len(transfer["manifest"])
            if start < current:
                if transfer["manifest"][start:start + len(entries)] != entries:
                    raise ValueError("Manifest page changed")
            elif start == current:
                transfer["manifest_bytes"] += len(_json(entries))
                if current + len(entries) > transfer["count"] or transfer["manifest_bytes"] > MAX_MANIFEST_BYTES:
                    raise ValueError("Manifest exceeds its limit")
                transfer["manifest"].extend(entries)
            else:
                raise ValueError("Out of order manifest")
            auto_accept = False
            if len(transfer["manifest"]) == transfer["count"]:
                settings = self._settings()
                if (validate_manifest(transfer["manifest"], self._limit(settings)) != transfer["total"]
                        or hashlib.sha256(_json(transfer["manifest"])).hexdigest() != transfer["digest"]):
                    raise ValueError("Manifest hash or total differs")
                announce = transfer["state"] != "offered"
                transfer["state"] = "offered"
                transfer["name"] = manifest_label(transfer["manifest"])
                # The clock for an unanswered offer starts when the user can see it, not when a
                # long manifest began arriving.
                if announce:
                    transfer["offered_at"] = self._clock()
                if (announce and transfer.get("clipboard") and not transfer.get("drag")
                        and settings.get("clipboard_file_paste", False)):
                    paste_limit = self._clipboard_paste_limit(settings)
                    if (transfer["total"] <= paste_limit
                            and self._is_trusted_clipboard_peer(transfer["peer_id"], settings)):
                        transfer["clipboard_auto"] = True
                        auto_accept = True
                    elif transfer["total"] > paste_limit:
                        transfer["clipboard_over_limit"] = True
                        transfer["clipboard_limit"] = paste_limit
                self._publish(transfer)
                if announce and not auto_accept and not transfer.get("drag"):
                    if transfer.get("consent_required"):
                        self._announce_consent(transfer)
                    else:
                        self._announce_offer(transfer)
            self._emit(transfer, "manifest_ack", next=len(transfer["manifest"]))
            if auto_accept:
                LOGGER.info("File transfer %s auto-accepted for clipboard paste (%s bytes)",
                            transfer["id"], transfer["total"])
                self._accept(transfer["id"])
        elif kind == "resume":
            if data.get("manifest") != transfer["digest"]:
                raise ValueError("Resume manifest differs")
            if transfer["accepted"]:
                self._ready(transfer)
            else:
                self._emit(transfer, "manifest_ack", next=len(transfer["manifest"]))
        elif kind == "chunk" and transfer["accepted"]:
            max_chunk = max(self._chunk_bytes(transfer["peer_id"]), V2_MAX_CHUNK_BYTES) if self._is_v2(transfer["peer_id"]) else CHUNK_BYTES
            offset, encoded = data.get("offset"), data.get("bytes")
            if not _integer(offset, transfer["total"]) or not isinstance(encoded, str) or len(encoded) > 4 * ((max_chunk + 2) // 3):
                raise ValueError("Invalid file chunk")
            chunk = base64.b64decode(encoded, validate=True)
            if not 1 <= len(chunk) <= max_chunk or offset + len(chunk) > transfer["total"]:
                raise ValueError("File chunk exceeds its limit")
            if offset < transfer["done"]:
                if offset + len(chunk) > transfer["done"]:
                    raise ValueError("Overlapping file chunk")
                self._emit(transfer, "ack", offset=transfer["done"])
                return
            if offset != transfer["done"]:
                raise ValueError("Out of order file chunk")
            entry, start = transfer["files"][bisect.bisect_right(transfer["ends"], offset)]
            if offset + len(chunk) > start + entry["size"]:
                raise ValueError("File chunk crosses an entry boundary")
            self._write_target(transfer, entry, offset - start, chunk)
            transfer["done"] += len(chunk)
            transfer["state"] = "transferring"
            self._publish(transfer)
            self._emit(transfer, "ack", offset=transfer["done"])
        elif kind == "finish" and transfer["accepted"]:
            if data.get("manifest") != transfer["digest"] or transfer["done"] != transfer["total"]:
                raise ValueError(N_("Transfer is incomplete"))
            self._finish(transfer)

    def _announce_offer(self, transfer, *, dropped=False):
        if self._offered is not None:
            try:
                row = {key: transfer[key] for key in _FIELDS}
                if dropped:
                    row["dropped"] = True
                if transfer.get("clipboard"):
                    row["clipboard"] = True
                if transfer.get("clipboard_over_limit"):
                    row["clipboard_over_limit"] = True
                    if transfer.get("clipboard_limit") is not None:
                        row["clipboard_limit"] = transfer["clipboard_limit"]
                self._offered(row)
            except Exception:
                LOGGER.exception("Could not announce file offer %s", transfer["id"])

    def _announce_consent(self, transfer):
        if transfer.get("consent_announced"):
            return
        transfer["consent_announced"] = True
        self._publish(transfer)
        try:
            self._receive_consent({key: transfer[key] for key in _FIELDS})
        except Exception:
            LOGGER.exception("Could not ask for file offer consent %s", transfer["id"])

    def _respond_to_offer(self, ident, allow):
        transfer = self._states.get(ident)
        if (not transfer or transfer["direction"] != "receive" or transfer["state"] != "offered"
                or transfer["event"].is_set() or not self._peers.get(transfer["peer_id"])):
            return
        if not allow:
            self._terminate(transfer, "rejected", N_("Declined"))
            self._emit(transfer, "reject", reason=transfer["error"])
        elif transfer.get("consent_announced") and not transfer.get("consent_given"):
            transfer["consent_given"] = True
            self._publish(transfer)
            if not transfer.get("drag") or transfer.get("native_drop_ready"):
                self._accept(ident, native_drop=bool(transfer.get("drag")))

    def _notify_drop(self, ident, peer, epoch):
        with self._lock:
            if self._closed or epoch != self._peer_epochs.get(peer):
                return
        transfer = self._states.get(ident)
        settings = self._settings()
        if (transfer and transfer["direction"] == "receive" and transfer["peer_id"] == peer
                and transfer.get("drag") and transfer["state"] == "offered"
                and self._peers.get(peer) and not transfer["event"].is_set()
                and transfer["total"] <= self._limit(settings)
                and not transfer.get("drop_announced")):
            transfer["drop_announced"] = True
            if transfer.get("consent_required"):
                self._announce_consent(transfer)
            elif _receive_enabled(settings, transfer["peer"]):
                self._announce_offer(transfer, dropped=True)

    def _accept_drop(self, ident, peer):
        transfer = self._states.get(ident)
        if (transfer and transfer["direction"] == "receive" and transfer["peer_id"] == peer
                and transfer.get("drag") and transfer["state"] == "offered"):
            transfer["native_drop_ready"] = True
            LOGGER.info("File transfer %s accepted by its native drop", ident)
            self._accept(ident, native_drop=True)

    def _accept(self, ident, *, native_drop=False):
        transfer = self._states.get(ident)
        if (not transfer or transfer["direction"] != "receive" or transfer["state"] != "offered"
                or transfer["event"].is_set()):
            return
        if transfer.get("consent_required") and (
                not transfer.get("consent_given") or transfer.get("drag") and not native_drop):
            return
        settings = self._settings()
        is_clipboard_auto = bool(transfer.get("clipboard_auto"))
        if is_clipboard_auto:
            if not settings.get("clipboard_file_paste", False):
                self._terminate(transfer, "rejected", N_("Receiving files is switched off"))
                self._emit(transfer, "reject", reason=transfer["error"])
                return
            validate_manifest(transfer["manifest"], self._clipboard_paste_limit(settings))
            destination = self._clipboard_stage_root(settings)
        else:
            receive_ok = settings.get("files_receive_available", True) and (
                transfer.get("consent_given") or _receive_enabled(
                    settings, transfer["peer"], clipboard=transfer.get("clipboard")))
            if not receive_ok:
                self._terminate(transfer, "rejected", N_("Receiving files is switched off"))
                self._emit(transfer, "reject", reason=transfer["error"])
                return
            validate_manifest(transfer["manifest"], self._limit(settings))
            destination = settings.get("files_destination") or str(Path.home() / "Downloads" / "Beamer")
        destination = _safe_directory(resolved_parent(destination))
        if is_clipboard_auto:
            self._remove_expired_staging(destination)
        if shutil.disk_usage(destination).free < transfer["total"] + 1024 * 1024:
            raise ValueError(N_("There is not enough free space"))
        transfer.update(destination=str(destination), pins=[], fds=[])
        self._publish(transfer)
        if os.name != "nt":
            destination_fd = _open_directory(destination)
            transfer["fds"].append(destination_fd)
            name = ".beamer-" + uuid.uuid4().hex
            os.mkdir(name, mode=0o700, dir_fd=destination_fd)
            stage = destination / name
            transfer.update(stage=str(stage), stage_name=name, destination_fd=destination_fd)
            stage_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=destination_fd)
            transfer["fds"].append(stage_fd)
            os.mkdir("payload", mode=0o700, dir_fd=stage_fd)
            payload_fd = os.open("payload", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=stage_fd)
            transfer["fds"].append(payload_fd)
            transfer.update(stage_fd=stage_fd, payload_fd=payload_fd)
        else:
            for ancestor in [*reversed(destination.parents), destination]:
                transfer["pins"].append(_pin_windows_directory(ancestor))
                _regular(ancestor.lstat(), directory=True)
            stage = Path(tempfile.mkdtemp(prefix=".beamer-", dir=destination))
            transfer["stage"] = str(stage)
            _private_windows_directory(stage)
            transfer["pins"].append(_pin_windows_directory(stage))
            (stage / "payload").mkdir(mode=0o700)
        payload = stage / "payload"
        for entry in sorted(transfer["manifest"], key=lambda e: e["path"].count("/")):
            if transfer["event"].is_set():
                raise ValueError(N_("File transfer cancelled"))
            target = payload / entry["path"]
            if entry["kind"] == "dir":
                if os.name != "nt":
                    parent, name = _parent_at(transfer["payload_fd"], entry["path"])
                    try:
                        os.mkdir(name, mode=0o700, dir_fd=parent)
                    finally:
                        os.close(parent)
                else:
                    target.mkdir(mode=0o700)
            else:
                descriptor = self._open_target(transfer, entry["path"], os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(descriptor)
        self._file_index(transfer)
        transfer.update(accepted=True, started=time.monotonic(), start_done=0)
        self._ready(transfer)

    def _ready(self, transfer):
        self._close_target_handle(transfer)
        transfer.update(state="transferring", started=time.monotonic(), start_done=transfer["done"])
        self._publish(transfer)
        self._emit(transfer, "ready", manifest=transfer["digest"], offset=transfer["done"])

    def _send_data(self, transfer, kind, data):
        if transfer["manifest"] is None:
            return
        if transfer.get("drag") and not transfer.get("drag_committed") and kind != "manifest_ack":
            return
        if kind == "manifest_ack" and not transfer["accepted"]:
            next_entry = data.get("next")
            if not _integer(next_entry, len(transfer["manifest"])):
                raise ValueError("Invalid manifest acknowledgement")
            self._page(transfer, next_entry)
            if (transfer.get("clipboard") and next_entry == len(transfer["manifest"])
                    and data.get("paste") in ("limit", "manual") and not transfer.get("waiting_announced")):
                transfer["waiting_announced"] = True
                self._announce_send_status({**transfer, "state": "paste_" + data["paste"]})
        elif kind == "ready":
            if transfer["accepted"] and transfer["state"] != "paused":
                return
            offset = data.get("offset")
            if data.get("manifest") != transfer["digest"] or not _integer(offset, transfer["total"]):
                raise ValueError("Invalid resume offset or manifest")
            # A receiver can report more than the last acknowledged offset, never more than sent.
            if offset > transfer.get("sent_end", 0):
                raise ValueError("Receiver acknowledged unsent bytes")
            transfer.update(accepted=True, done=offset, next_offset=offset, pending=None,
                            finish_sent=False, state="transferring",
                            started=time.monotonic(), start_done=offset)
            self._publish(transfer)
            self._next(transfer)
        elif kind == "ack" and transfer["accepted"]:
            # A refused frame leaves a hole in the window. Only ready's receiver offset can
            # restart it; acknowledgements already in flight must not advance past that hole.
            if transfer["state"] == "paused":
                return
            offset = data.get("offset")
            if not _integer(offset, transfer["total"]):
                raise ValueError("Invalid chunk acknowledgement")
            if offset <= transfer["done"]:
                return
            next_offset = transfer.get("next_offset", transfer.get("pending") or 0)
            if self._is_v2(transfer["peer_id"]):
                if offset > next_offset:
                    raise ValueError("Receiver acknowledged unsent bytes")
            elif offset != transfer.get("pending"):
                raise ValueError("Receiver acknowledged unsent bytes")
            transfer["done"] = offset
            if offset >= next_offset:
                transfer["pending"] = None
            self._publish(transfer)
            self._next(transfer)
        elif kind == "complete":
            if data.get("manifest") != transfer["digest"] or transfer.get("sent_end", 0) != transfer["total"]:
                raise ValueError("Invalid transfer completion")
            self._close_source_handle(transfer)
            transfer.update(done=transfer["total"], state="complete")
            transfer["event"].set()
            self._publish(transfer)
            if transfer.get("clipboard") and data.get("paste") == "failed":
                self._announce_send_status({**transfer, "state": "paste_failed"})

    def _next(self, transfer):
        if (transfer["event"].is_set() or transfer["state"] != "transferring"
                or transfer.get("drag") and not transfer.get("drag_committed")):
            return
        peer = transfer["peer_id"]
        if transfer["done"] == transfer["total"]:
            if transfer.get("finish_sent"):
                return
            self._close_source_handle(transfer)
            # Empty files have no chunks, but still need source mutation checks.
            for entry in transfer["manifest"]:
                if entry["kind"] == "file":
                    self._source(transfer, entry, 0, 0)
                else:
                    path, fingerprint = transfer["sources"][entry["path"]]
                    with transfer.get("source_context", nullcontext)():
                        _regular(Path(path).lstat(), directory=True)
                        if _fingerprint(Path(path).lstat()) != fingerprint:
                            raise ValueError(N_("A source folder changed after the offer"))
            self._close_source_handle(transfer)
            transfer["sent_end"] = transfer["total"]
            transfer["finish_sent"] = True
            self._emit(transfer, "finish", manifest=transfer["digest"])
            return
        window = self._window_bytes(peer)
        chunk_limit = self._chunk_bytes(peer)
        next_offset = transfer.get("next_offset", transfer["done"])
        if next_offset < transfer["done"]:
            next_offset = transfer["done"]
        while next_offset < transfer["total"] and next_offset - transfer["done"] < window:
            if transfer["event"].is_set() or transfer["state"] != "transferring":
                return
            entry, start = transfer["files"][bisect.bisect_right(transfer["ends"], next_offset)]
            length = min(chunk_limit, start + entry["size"] - next_offset)
            chunk = self._source(transfer, entry, next_offset - start, length)
            end_offset = next_offset + len(chunk)
            transfer["pending"] = end_offset
            transfer["next_offset"] = end_offset
            transfer["sent_end"] = max(transfer.get("sent_end", 0), end_offset)
            if not self._emit(transfer, "chunk", offset=next_offset, bytes=base64.b64encode(chunk).decode("ascii")):
                return
            next_offset = end_offset
            if not self._is_v2(peer):
                break

    def _close_source_handle(self, transfer):
        cached = transfer.pop("source_handle", None)
        if cached is not None:
            _, handle, _ = cached
            handle.close()

    def _source(self, transfer, entry, offset, length):
        try:
            with transfer.get("source_context", nullcontext)():
                return self._read_source(transfer, entry, offset, length)
        except Exception:
            self._close_source_handle(transfer)
            raise

    def _read_source(self, transfer, entry, offset, length):
        rel = entry["path"]
        path, fingerprint = transfer["sources"][rel]
        cached = transfer.get("source_handle")
        if cached is not None and cached[0] != rel:
            self._close_source_handle(transfer)
            cached = None
        if cached is None:
            handle = os.fdopen(_open_regular(path), "rb")
            transfer["source_handle"] = (rel, handle, fingerprint)
            if _fingerprint(os.fstat(handle.fileno())) != fingerprint:
                self._close_source_handle(transfer)
                raise ValueError(N_("A source file changed after the offer"))
        else:
            _, handle, _ = cached
        try:
            handle.seek(offset)
            chunk = handle.read(length)
            if len(chunk) != length or _fingerprint(os.fstat(handle.fileno())) != fingerprint:
                raise ValueError(N_("A source file changed during transfer") if offset or length else N_("A source file changed after the offer"))
            if transfer["event"].is_set():
                raise ValueError(N_("File transfer cancelled"))
            if offset + length >= entry["size"]:
                self._close_source_handle(transfer)
            return chunk
        except Exception:
            self._close_source_handle(transfer)
            raise

    def _close_target_handle(self, transfer):
        cached = transfer.pop("target_handle", None)
        if cached is not None:
            _, handle = cached
            try:
                handle.flush()
            finally:
                handle.close()

    def _write_target(self, transfer, entry, file_offset, chunk):
        path = entry["path"]
        cached = transfer.get("target_handle")
        if cached is not None and cached[0] != path:
            self._close_target_handle(transfer)
            cached = None
        if cached is None:
            handle = os.fdopen(self._open_target(transfer, path, os.O_WRONLY), "r+b")
            transfer["target_handle"] = (path, handle)
        else:
            handle = cached[1]
        try:
            if os.fstat(handle.fileno()).st_size != file_offset:
                raise ValueError("Staged file changed")
            handle.seek(file_offset)
            handle.write(chunk)
            handle.flush()
            if file_offset + len(chunk) >= entry["size"]:
                self._close_target_handle(transfer)
        except Exception:
            self._close_target_handle(transfer)
            raise

    @staticmethod
    def _open_target(transfer, relative, flags):
        if os.name == "nt":
            return _open_regular(Path(transfer["stage"]) / "payload" / relative, flags)
        parent, name = _parent_at(transfer["payload_fd"], relative)
        try:
            handle = os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        finally:
            os.close(parent)
        try:
            _regular(os.fstat(handle), directory=bool(flags & os.O_DIRECTORY))
        except Exception:
            os.close(handle)
            raise
        return handle

    def _finish(self, transfer):
        self._close_target_handle(transfer)
        payload = Path(transfer["stage"]) / "payload"
        for entry in transfer["manifest"]:
            target = payload / entry["path"]
            if entry["kind"] == "dir":
                if os.name != "nt":
                    os.close(self._open_target(transfer, entry["path"], os.O_RDONLY | os.O_DIRECTORY))
                else:
                    _regular(target.lstat(), directory=True)
                continue
            digest = hashlib.sha256()
            with os.fdopen(self._open_target(transfer, entry["path"], os.O_RDWR), "r+b") as received:
                if os.fstat(received.fileno()).st_size != entry["size"]:
                    raise ValueError(N_("Received file has the wrong size"))
                while True:
                    if transfer["event"].is_set():
                        raise ValueError(N_("File transfer cancelled"))
                    chunk = received.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                os.fsync(received.fileno())
                if digest.hexdigest() != entry["sha256"]:
                    raise ValueError(N_("Received file hash does not match"))
                if os.name != "nt":
                    os.fchmod(received.fileno(), 0o600)
                _mark_download(received.fileno(), target)
        destination = _safe_directory(transfer["destination"])
        if transfer["event"].is_set():
            raise ValueError(N_("File transfer cancelled"))
        # Reserve a private, fresh parent: rename never replaces somebody else's file or folder.
        prefix = "Beamer-clip-" if transfer.get("clipboard_auto") else "Beamer-"
        if os.name != "nt":
            check = _open_directory(destination)
            try:
                held = os.fstat(transfer["destination_fd"])
                current = os.fstat(check)
                if (held.st_dev, held.st_ino) != (current.st_dev, current.st_ino):
                    raise ValueError(N_("The destination folder changed during transfer"))
            finally:
                os.close(check)
            name = prefix + uuid.uuid4().hex
            os.mkdir(name, mode=0o700, dir_fd=transfer["destination_fd"])
            reservation = destination / name
            reserved_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=transfer["destination_fd"])
            try:
                if transfer["event"].is_set():
                    raise ValueError(N_("File transfer cancelled"))
                os.rename("payload", "Files", src_dir_fd=transfer["stage_fd"], dst_dir_fd=reserved_fd)
            except Exception:
                os.rmdir(name, dir_fd=transfer["destination_fd"])
                raise
            finally:
                os.close(reserved_fd)
        else:
            reservation = Path(tempfile.mkdtemp(prefix=prefix, dir=destination))
            try:
                _private_windows_directory(reservation)
                if transfer["event"].is_set():
                    raise ValueError(N_("File transfer cancelled"))
                os.rename(payload, reservation / "Files")
            except Exception:
                reservation.rmdir()
                raise
        final = reservation / "Files"
        roots = dict.fromkeys(entry["path"].split("/")[0] for entry in transfer["manifest"])
        transfer.update(path=str(final), paths=[str(final / name) for name in roots], state="complete")
        if transfer.get("clipboard_auto"):
            with self._lock:
                self._clipboard_staged.append((str(reservation), self._clock(), transfer["id"]))
            if self._clipboard_ready is not None:
                try:
                    row = {key: transfer[key] for key in _FIELDS}
                    row["paths"] = list(transfer["paths"])
                    row["clipboard"] = True
                    row["clipboard_auto"] = True
                    populated = self._clipboard_ready(transfer["peer_id"], list(transfer["paths"]), row)
                    transfer["clipboard_populated"] = bool(True if populated is None else populated)
                except Exception:
                    LOGGER.exception("Could not populate clipboard for transfer %s", transfer["id"])
                    transfer["clipboard_populated"] = False
            self._prune_clipboard_staging()
        transfer["event"].set()
        self._cleanup(transfer)
        self._publish(transfer)
        self._emit(transfer, "complete", manifest=transfer["digest"])

    def _commit_drag(self, ident, peer):
        transfer = self._states.get(ident)
        if (not transfer or transfer["peer_id"] != peer or transfer["direction"] != "send"
                or not transfer.get("drag") or transfer.get("drag_committed")
                or transfer["event"].is_set() or transfer["state"] in TERMINAL):
            return
        transfer["drag_committed"] = True
        self._resume(ident)

    def _resume(self, ident):
        transfer = self._states.get(ident)
        if not transfer or transfer["state"] in TERMINAL or not self._peers.get(transfer["peer_id"]):
            return
        if transfer["manifest"] is None:
            return
        if transfer["direction"] == "send":
            self._close_source_handle(transfer)
            if not transfer["accepted"]:
                self._send_offer(transfer)
            else:
                transfer["state"] = "paused"
                self._publish(transfer)
                self._emit(transfer, "resume", manifest=transfer["digest"])
        elif transfer["accepted"]:
            self._ready(transfer)

    def _cancel(self, ident):
        transfer = self._states.get(ident)
        if transfer and transfer["state"] not in TERMINAL:
            self._terminate(transfer, "cancelled", N_("Cancelled"))
            self._emit(transfer, "cancel")

    def _cleanup(self, transfer):
        self._close_source_handle(transfer)
        self._close_target_handle(transfer)
        if transfer.get("pins"):
            import ctypes
            from ctypes import wintypes
            close = ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle
            close.argtypes = (wintypes.HANDLE,)
            close.restype = wintypes.BOOL
            for handle in reversed(transfer["pins"]):
                close(handle)
            transfer["pins"] = []
        if transfer.get("stage"):
            if transfer.get("destination_fd") is not None:
                shutil.rmtree(transfer["stage_name"], dir_fd=transfer["destination_fd"], ignore_errors=True)
            else:
                shutil.rmtree(transfer["stage"], ignore_errors=True)
            transfer["stage"] = None
        for descriptor in reversed(transfer.get("fds", [])):
            os.close(descriptor)
        transfer["fds"] = []
        transfer["destination_fd"] = None

    def _terminate(self, transfer, state, error):
        transfer["event"].set()
        transfer.update(state=state, error=error[:240])
        self._cleanup(transfer)
        self._publish(transfer)

    def _fail(self, transfer, error):
        if transfer["event"].is_set():
            self._terminate(transfer, "cancelled", N_("Cancelled"))
            self._emit(transfer, "cancel")
            return
        self._terminate(transfer, "error", error)
        self._emit(transfer, "error", reason=error[:240])

    def _tick(self):
        self._prune_clipboard_staging()
        for transfer in list(self._states.values()):
            if transfer["event"].is_set() and transfer["state"] not in TERMINAL:
                self._cancel(transfer["id"])
                continue
            if (transfer["direction"] == "receive" and not transfer["accepted"] and transfer["state"] not in TERMINAL
                    and self._clock() - transfer["offered_at"] > OFFER_TIMEOUT_SECONDS):
                self._terminate(transfer, "rejected", N_("The offer expired"))
                self._emit(transfer, "reject", reason=transfer["error"])
                continue
            if transfer["state"] in ("transferring", "awaiting_accept", "paused") and self._clock() - transfer["last_sent"] > 10:
                try:
                    self._resume(transfer["id"])
                except Exception as error:
                    self._fail(transfer, str(error))
