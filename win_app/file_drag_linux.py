"""Linux native file drag-and-drop adapter for X11 (XDND / Qt) and Wayland (portal FileTransfer).

Implements the same ``file_drag_v1`` adapter contract as ``win_app/file_drag_win.py``:
- ``NativeFileDrag(app)`` owning ``FileDrag`` (``service``), ``capture()``, ``cross(...)``,
  ``carry_home(peer)``, ``start(...)``, ``tick()``, ``wake()``, and ``close()``.
- ``DragInjector(delegate, adapter)`` forwarding mouse button releases to ``adapter.released``,
  delegating ``keep_drag(peer)`` to ``adapter.carry_home(peer)``, and preserving a kept press
  across ``release_all()``.
- X11 backend: ``XDNDTarget`` / ``XDNDSource`` (XDND v5 protocol with ``text/uri-list`` and
  optional ``application/vnd.portal.filetransfer``) paired with frameless Qt ``EdgeTarget``
  strips and ``QDrag`` drop-in when PySide6 is running.
- Wayland backend: ``PortalFileTransfer`` (``org.freedesktop.portal.FileTransfer`` over D-Bus via
  ``portal.Portal``) paired with ``WaylandDragSurface`` for drag-out URI/portal extraction and
  drop-in staging.

Qt widgets and D-Bus connections are reached only when active, so the protocol state machines,
URI-list codecs, portal FileTransfer client, and adapter lifecycle can be tested on any OS.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import stat
import threading
import time
from typing import Callable, Iterable, List, Optional, Sequence

from core.clipboard import local_files_from_uri_list, uri_list_from_local_files
from core.file_drag import FileDrag

try:
    import portal as _portal_module
except ImportError:  # pragma: no cover - package-qualified import fallback
    from win_app import portal as _portal_module

try:
    from PySide6.QtCore import QByteArray, QEvent, QMimeData, QObject, QTimer, Qt, QUrl, Signal
    from PySide6.QtGui import QCursor, QDrag
    from PySide6.QtWidgets import QApplication, QWidget

    _HAS_QT = True
except ImportError:
    QByteArray = QEvent = QMimeData = QObject = QTimer = Qt = QUrl = Signal = None
    QCursor = QDrag = QApplication = QWidget = None
    _HAS_QT = False

try:
    from theme import qt_override
except Exception:  # No Qt here, so the Qt classes below are not defined either.
    def qt_override(fn):
        return fn


LOGGER = logging.getLogger("Beamer")

IDLE_TICK_MS = 150
ACTIVE_TICK_MS = 30
PROBE_MS = 600
DROP_HANG_S = 10

URI_LIST_MIME = "text/uri-list"
PORTAL_FILE_TRANSFER_MIME = "application/vnd.portal.filetransfer"
GNOME_COPIED_FILES_MIME = "x-special/gnome-copied-files"
KDE_CUT_SELECTION_MIME = "application/x-kde-cutselection"

FILE_TRANSFER_INTERFACE = "org.freedesktop.portal.FileTransfer"
ADD_FILES_BATCH = 16
MAX_DRAG_PATHS = 1024

XDND_VERSION = 5
XDND_ACTION_COPY = "XdndActionCopy"
XDND_SELECTION = "XdndSelection"
XDND_ATOMS = (
    "XdndAware",
    "XdndEnter",
    "XdndPosition",
    "XdndStatus",
    "XdndLeave",
    "XdndDrop",
    "XdndFinished",
    XDND_ACTION_COPY,
    XDND_SELECTION,
    "XdndTypeList",
    URI_LIST_MIME,
    PORTAL_FILE_TRANSFER_MIME,
)

DRAG_EVENTS = (
    (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop)
    if _HAS_QT and QEvent is not None
    else ()
)


def detect_backend(environ=None) -> str:
    """Return ``'x11'`` or ``'wayland'`` using the same rules as ``platform_parts.session``."""
    env = os.environ if environ is None else environ
    kind = str(env.get("XDG_SESSION_TYPE", "")).lower()
    if kind in ("x11", "wayland"):
        return kind
    if env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
        return "x11"
    return "wayland"


def _validate_local_paths(paths: Iterable[object], *, require_existing: bool = True) -> List[str]:
    if paths is None:
        return []
    validated: List[str] = []
    seen = set()
    for item in paths:
        if len(validated) >= MAX_DRAG_PATHS:
            break
        try:
            raw = os.fspath(item)
        except TypeError:
            continue
        if not isinstance(raw, str) or not raw or not raw.startswith("/") or "\x00" in raw or "\r" in raw or "\n" in raw:
            continue
        path = Path(raw)
        if not path.is_absolute():
            continue
        if require_existing:
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                continue
        text = str(path)
        if text not in seen:
            seen.add(text)
            validated.append(text)
    return validated


def build_uri_list(paths: Sequence[str]) -> bytes:
    """Encode absolute local POSIX paths as an RFC 2483 ``text/uri-list`` byte payload."""
    return uri_list_from_local_files(list(paths))


def parse_gnome_copied_files(data: bytes) -> List[str]:
    """Extract local file paths from an ``x-special/gnome-copied-files`` payload."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        return []
    try:
        lines = bytes(data).decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return []
    if not lines:
        return []
    first = lines[0].strip().lower()
    uri_lines = lines[1:] if first in ("copy", "cut") else lines
    if not uri_lines:
        return []
    return local_files_from_uri_list(("\r\n".join(uri_lines) + "\r\n").encode("utf-8"))


def extract_mime_paths(
    mime_formats: Sequence[str],
    read_mime: Callable[[str], Optional[bytes]],
    *,
    portal_transfer: Optional["PortalFileTransfer"] = None,
    require_existing: bool = True,
) -> List[str]:
    """Extract validated local file paths from XDND / Wayland drag MIME representations.

    Prefers ``application/vnd.portal.filetransfer`` when a portal client is available (so
    sandboxed Flatpak sources resolve to host-accessible paths), then ``text/uri-list``, then
    ``x-special/gnome-copied-files``.
    """
    formats = set(mime_formats or ())
    if PORTAL_FILE_TRANSFER_MIME in formats and portal_transfer is not None:
        raw_key = read_mime(PORTAL_FILE_TRANSFER_MIME)
        if isinstance(raw_key, (bytes, bytearray)):
            key = bytes(raw_key).decode("utf-8", errors="ignore").strip("\x00\r\n ")
            if key:
                try:
                    retrieved = portal_transfer.retrieve_files(key)
                except Exception:
                    LOGGER.debug("Portal FileTransfer RetrieveFiles failed for drag key", exc_info=True)
                    retrieved = []
                paths = _validate_local_paths(retrieved, require_existing=require_existing)
                if paths:
                    return paths
    if URI_LIST_MIME in formats:
        payload = read_mime(URI_LIST_MIME)
        if isinstance(payload, (bytes, bytearray)):
            raw_paths = local_files_from_uri_list(bytes(payload))
            paths = _validate_local_paths(raw_paths, require_existing=require_existing)
            if paths:
                return paths
    if GNOME_COPIED_FILES_MIME in formats:
        payload = read_mime(GNOME_COPIED_FILES_MIME)
        if isinstance(payload, (bytes, bytearray)):
            raw_paths = parse_gnome_copied_files(bytes(payload))
            paths = _validate_local_paths(raw_paths, require_existing=require_existing)
            if paths:
                return paths
    return []


def resolve_manifest_roots(
    manifest: Sequence[dict],
    wait_file: Callable[[str], object],
    *,
    cancelled: Optional[threading.Event] = None,
    require_existing: bool = True,
) -> List[str]:
    """Wait for verified received files in ``manifest`` and return their top-level local roots.

    Selects one representative manifest entry per unique top-level root (preferring regular files
    over directory entries so ``FileDrag.wait_file`` triggers ``accept_drop`` for file manifests).
    """
    if not manifest:
        return []
    representatives = {}
    root_order: List[str] = []
    for entry in manifest:
        if not isinstance(entry, dict):
            raise ValueError("Invalid drag manifest entry")
        rel = entry.get("path")
        kind = entry.get("kind", "file")
        if not isinstance(rel, str) or not rel or rel.startswith("/") or "\x00" in rel:
            raise ValueError("Invalid drag manifest path")
        parts = rel.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise ValueError("Invalid drag manifest path component")
        root = parts[0]
        if root not in representatives:
            root_order.append(root)
            representatives[root] = (rel, kind, len(parts))
        elif representatives[root][1] != "file" and kind == "file":
            representatives[root] = (rel, kind, len(parts))

    resolved_roots: List[str] = []
    seen = set()
    for root in root_order:
        if cancelled is not None and cancelled.is_set():
            raise OSError("The file drag was cancelled")
        rel, _kind, depth = representatives[root]
        waited = Path(os.fspath(wait_file(rel)))
        if cancelled is not None and cancelled.is_set():
            raise OSError("The file drag was cancelled")
        root_path = waited if depth <= 1 else waited.parents[depth - 2]
        if require_existing:
            info = root_path.lstat()
            if stat.S_ISLNK(info.st_mode) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise ValueError("Resolved drag target must be a regular file or directory")
        text = str(root_path)
        if text not in seen:
            seen.add(text)
            resolved_roots.append(text)
    return resolved_roots


class PortalFileTransfer:
    """``org.freedesktop.portal.FileTransfer`` client built on ``win_app/portal.py``."""

    def __init__(
        self,
        *,
        portal: Optional[object] = None,
        bus_factory: Optional[Callable[[], object]] = None,
        open_fd: Optional[Callable[[str], int]] = None,
        close_fd: Callable[[int], None] = os.close,
    ) -> None:
        self._portal = portal
        self._bus_factory = bus_factory or _portal_module.JeepneyBus
        self._open_fd = open_fd or self._default_open_fd
        self._close_fd = close_fd
        self._owns_portal = portal is None
        self._lock = threading.Lock()
        self._active_keys: set[str] = set()
        self._closed = False

    @staticmethod
    def _default_open_fd(path: str) -> int:
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        return os.open(path, flags)

    def _ensure_portal(self):
        with self._lock:
            if self._closed:
                raise _portal_module.PortalError("PortalFileTransfer is closed")
            if self._portal is None:
                bus = self._bus_factory()
                self._portal = _portal_module.Portal(bus)
                self._owns_portal = True
            return self._portal

    def available(self) -> bool:
        try:
            portal = self._ensure_portal()
            return portal.version(FILE_TRANSFER_INTERFACE) >= 1
        except Exception:
            return False

    def start_transfer(
        self,
        paths: Sequence[str],
        *,
        writable: bool = False,
        autostop: bool = True,
        require_existing: bool = True,
    ) -> str:
        validated = _validate_local_paths(paths, require_existing=require_existing)
        if not validated:
            raise ValueError("No valid local file paths for portal FileTransfer")
        portal = self._ensure_portal()
        options = {
            "writable": ("b", bool(writable)),
            "autostop": ("b", bool(autostop)),
        }
        reply = portal.call(FILE_TRANSFER_INTERFACE, "StartTransfer", "a{sv}", (options,))
        if not reply or not isinstance(reply[0], str) or not reply[0]:
            raise _portal_module.PortalError("FileTransfer.StartTransfer returned no key")
        key = reply[0]
        with self._lock:
            self._active_keys.add(key)
        try:
            self.add_files(key, validated, require_existing=False)
        except Exception:
            self.stop_transfer(key)
            raise
        return key

    def add_files(self, key: str, paths: Sequence[str], *, require_existing: bool = True) -> None:
        validated = _validate_local_paths(paths, require_existing=require_existing)
        if not validated:
            return
        portal = self._ensure_portal()
        for start in range(0, len(validated), ADD_FILES_BATCH):
            batch = validated[start : start + ADD_FILES_BATCH]
            fds: List[int] = []
            try:
                for path in batch:
                    fds.append(self._open_fd(path))
                portal.call(FILE_TRANSFER_INTERFACE, "AddFiles", "saha{sv}", (key, fds, {}))
            finally:
                for fd in fds:
                    try:
                        self._close_fd(fd)
                    except OSError:
                        pass

    def retrieve_files(self, key: str) -> List[str]:
        if not isinstance(key, str) or not key:
            return []
        portal = self._ensure_portal()
        reply = portal.call(FILE_TRANSFER_INTERFACE, "RetrieveFiles", "sa{sv}", (key, {}))
        if not reply:
            return []
        raw = _portal_module.plain(reply[0])
        if not isinstance(raw, (list, tuple)):
            return []
        return [item for item in raw if isinstance(item, str)]

    def stop_transfer(self, key: str) -> None:
        if not isinstance(key, str) or not key:
            return
        with self._lock:
            self._active_keys.discard(key)
            portal = self._portal
        if portal is None:
            return
        try:
            portal.call(FILE_TRANSFER_INTERFACE, "StopTransfer", "s", (key,))
        except Exception:
            LOGGER.debug("Portal FileTransfer.StopTransfer failed for %s", key, exc_info=True)

    def active_keys(self) -> List[str]:
        with self._lock:
            return sorted(self._active_keys)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            keys = list(self._active_keys)
            self._active_keys.clear()
            portal = self._portal
            owns = self._owns_portal
            self._portal = None
        if portal is not None:
            for key in keys:
                try:
                    portal.call(FILE_TRANSFER_INTERFACE, "StopTransfer", "s", (key,))
                except Exception:
                    pass
            if owns:
                try:
                    portal.close()
                except Exception:
                    pass


class XDNDTarget:
    """X11 XDND v5 target state machine used by Beamer's edge strips to detect outgoing file drags."""

    def __init__(
        self,
        *,
        on_paths: Optional[Callable[[List[str]], None]] = None,
        on_leave: Optional[Callable[[], None]] = None,
        portal_transfer: Optional[PortalFileTransfer] = None,
        require_existing: bool = True,
    ) -> None:
        self.on_paths = on_paths
        self.on_leave = on_leave
        self.portal_transfer = portal_transfer
        self.require_existing = require_existing
        self.source_window: Optional[int] = None
        self.version: int = 0
        self.offered_types: List[str] = []
        self.preferred_type: Optional[str] = None
        self.paths: List[str] = []
        self._selection_requested = False

    def handle_enter(self, source_window: int, version: int, type_names: Sequence[str]) -> bool:
        self.source_window = source_window
        self.version = min(int(version), XDND_VERSION)
        self.offered_types = [t for t in type_names if isinstance(t, str)]
        self.paths = []
        self._selection_requested = False
        if PORTAL_FILE_TRANSFER_MIME in self.offered_types and self.portal_transfer is not None:
            self.preferred_type = PORTAL_FILE_TRANSFER_MIME
        elif URI_LIST_MIME in self.offered_types:
            self.preferred_type = URI_LIST_MIME
        elif GNOME_COPIED_FILES_MIME in self.offered_types:
            self.preferred_type = GNOME_COPIED_FILES_MIME
        else:
            self.preferred_type = None
        return self.preferred_type is not None

    def handle_position(
        self,
        source_window: int,
        x: int,
        y: int,
        timestamp: int,
        action: str = XDND_ACTION_COPY,
        *,
        request_selection: Optional[Callable[[int, str, int], None]] = None,
    ) -> dict:
        accepted = bool(self.source_window == source_window and self.preferred_type is not None)
        if accepted and not self._selection_requested and request_selection is not None:
            self._selection_requested = True
            request_selection(source_window, self.preferred_type, timestamp)
        return {
            "type": "XdndStatus",
            "source_window": source_window,
            "accepted": accepted,
            "action": XDND_ACTION_COPY if accepted else None,
            "position": (x, y),
        }

    def handle_selection_notify(self, mime_type: str, payload: Optional[bytes]) -> List[str]:
        if payload is None or mime_type not in (URI_LIST_MIME, PORTAL_FILE_TRANSFER_MIME, GNOME_COPIED_FILES_MIME):
            return []
        paths = extract_mime_paths(
            [mime_type],
            lambda fmt: payload if fmt == mime_type else None,
            portal_transfer=self.portal_transfer,
            require_existing=self.require_existing,
        )
        self.paths = paths
        if paths and self.on_paths is not None:
            self.on_paths(list(paths))
        return list(paths)

    def handle_leave(self, source_window: int) -> None:
        if self.source_window == source_window:
            self.reset()
            if self.on_leave is not None:
                self.on_leave()

    def handle_drop(self, source_window: int, timestamp: int) -> dict:
        # Edge strips capture the file paths for cross-screen handoff; they never accept local drops.
        self.reset()
        return {
            "type": "XdndFinished",
            "source_window": source_window,
            "accepted": False,
            "action": None,
            "timestamp": timestamp,
        }

    def reset(self) -> None:
        self.source_window = None
        self.version = 0
        self.offered_types = []
        self.preferred_type = None
        self.paths = []
        self._selection_requested = False


class XDNDSource:
    """X11 XDND v5 source state machine used for incoming remote file drags dropped into X11 apps."""

    def __init__(
        self,
        *,
        emit_event: Optional[Callable[[dict], None]] = None,
        portal_transfer: Optional[PortalFileTransfer] = None,
        require_existing: bool = True,
    ) -> None:
        self.emit_event = emit_event or (lambda _event: None)
        self.portal_transfer = portal_transfer
        self.require_existing = require_existing
        self._lock = threading.RLock()
        self.active = False
        self.ident: Optional[str] = None
        self.manifest: List[dict] = []
        self.cancelled: Optional[threading.Event] = None
        self._ended: Optional[Callable[[bool], None]] = None
        self._on_complete: Optional[Callable[[bool], None]] = None
        self._wait_file: Optional[Callable[[str], object]] = None
        self._ended_sent = False
        self.target_window: Optional[int] = None
        self.target_version: int = 0
        self.target_accepted = False
        self.drop_sent = False
        self.resolved_paths: Optional[List[str]] = None
        self._portal_key: Optional[str] = None
        self.offered_types: List[str] = []

    def begin(
        self,
        ident: str,
        manifest: Sequence[dict],
        cancelled: threading.Event,
        started: Callable[[], None],
        ended: Callable[[bool], None],
        wait_file: Callable[[str], object],
        *,
        on_complete: Optional[Callable[[bool], None]] = None,
    ) -> None:
        with self._lock:
            self.active = True
            self.ident = ident
            self.manifest = [dict(entry) for entry in manifest]
            self.cancelled = cancelled
            self._ended = ended
            self._on_complete = on_complete
            self._wait_file = wait_file
            self._ended_sent = False
            self.target_window = None
            self.target_version = 0
            self.target_accepted = False
            self.drop_sent = False
            self.resolved_paths = None
            self._portal_key = None
            types = [URI_LIST_MIME]
            if self.portal_transfer is not None and self.portal_transfer.available():
                types.append(PORTAL_FILE_TRANSFER_MIME)
            self.offered_types = types
        started()

    def update_pointer(
        self,
        target_window: Optional[int],
        x: int,
        y: int,
        timestamp: int,
        *,
        aware_version: int = XDND_VERSION,
    ) -> None:
        with self._lock:
            if not self.active or self.drop_sent:
                return
            if self.cancelled is not None and self.cancelled.is_set():
                self.cancel()
                return
            if target_window != self.target_window:
                if self.target_window is not None:
                    self.emit_event({"type": "XdndLeave", "target_window": self.target_window})
                self.target_window = target_window
                self.target_version = min(int(aware_version), XDND_VERSION) if target_window is not None else 0
                self.target_accepted = False
                if target_window is not None and self.target_version > 0:
                    self.emit_event(
                        {
                            "type": "XdndEnter",
                            "target_window": target_window,
                            "version": self.target_version,
                            "types": list(self.offered_types),
                        }
                    )
            if self.target_window is not None and self.target_version > 0:
                self.emit_event(
                    {
                        "type": "XdndPosition",
                        "target_window": self.target_window,
                        "x": x,
                        "y": y,
                        "timestamp": timestamp,
                        "action": XDND_ACTION_COPY,
                    }
                )

    def handle_status(self, target_window: int, accepted: bool, action: Optional[str] = XDND_ACTION_COPY) -> None:
        with self._lock:
            if self.active and self.target_window == target_window:
                self.target_accepted = bool(accepted and (action in (None, XDND_ACTION_COPY)))

    def drop(self, timestamp: int) -> bool:
        with self._lock:
            if not self.active or self.drop_sent:
                return False
            if self.cancelled is not None and self.cancelled.is_set():
                self.cancel()
                return False
            if self.target_window is None or not self.target_accepted:
                if self.target_window is not None:
                    self.emit_event({"type": "XdndLeave", "target_window": self.target_window})
                self._finish_locked(False)
                return False
            self.drop_sent = True
            self.emit_event(
                {
                    "type": "XdndDrop",
                    "target_window": self.target_window,
                    "timestamp": timestamp,
                }
            )
            return True

    def handle_selection_request(
        self,
        requestor: int,
        mime_type: str,
        *,
        allow_implicit_drop: bool = False,
    ) -> Optional[bytes]:
        with self._lock:
            if not self.active or mime_type not in self.offered_types:
                return None
            if not self.drop_sent:
                if not allow_implicit_drop:
                    return None
                self.drop_sent = True
            manifest = list(self.manifest)
            wait_file = self._wait_file
            cancelled = self.cancelled
            ended = self._ended
            already_ended = self._ended_sent
            if not already_ended:
                self._ended_sent = True
            cached = list(self.resolved_paths) if self.resolved_paths is not None else None
        if not already_ended and ended is not None:
            ended(True)
        if cached is None:
            try:
                cached = resolve_manifest_roots(
                    manifest,
                    wait_file,
                    cancelled=cancelled,
                    require_existing=self.require_existing,
                )
            except Exception:
                LOGGER.warning("XDND source could not resolve promised files for %s", self.ident, exc_info=True)
                with self._lock:
                    self._finish_locked(False, force_ended=True)
                return None
            with self._lock:
                self.resolved_paths = list(cached)
        if mime_type == URI_LIST_MIME:
            return build_uri_list(cached)
        if mime_type == PORTAL_FILE_TRANSFER_MIME and self.portal_transfer is not None:
            with self._lock:
                key = self._portal_key
            if key is None:
                try:
                    key = self.portal_transfer.start_transfer(cached, require_existing=self.require_existing)
                except Exception:
                    LOGGER.warning("Portal FileTransfer failed during XDND selection request", exc_info=True)
                    return None
                with self._lock:
                    self._portal_key = key
            return key.encode("utf-8")
        return None

    def handle_finished(self, target_window: int, accepted: bool) -> None:
        with self._lock:
            if not self.active:
                return
            if self.target_window is not None and target_window and target_window != self.target_window:
                return
            ok = bool(accepted and (self.cancelled is None or not self.cancelled.is_set()))
            self._finish_locked(ok)

    def cancel(self) -> None:
        with self._lock:
            if not self.active:
                return
            if self.target_window is not None:
                self.emit_event({"type": "XdndLeave", "target_window": self.target_window})
            self._finish_locked(False)

    def _finish_locked(self, accepted: bool, *, force_ended: bool = False) -> None:
        ended = self._ended
        on_complete = self._on_complete
        should_notify = (not self._ended_sent) or (force_ended and not accepted)
        self._ended_sent = True
        self.active = False
        self.target_window = None
        self.target_accepted = False
        self.drop_sent = False
        self._on_complete = None
        key, self._portal_key = self._portal_key, None
        # Keep autostop=True portal transfer alive on accepted drop so the target can RetrieveFiles;
        # explicitly stop it when cancelled or refused.
        if not accepted and key is not None and self.portal_transfer is not None:
            self.portal_transfer.stop_transfer(key)
        if should_notify and ended is not None:
            ended(bool(accepted))
        if on_complete is not None:
            on_complete(bool(accepted))


class WaylandDragSurface:
    """Wayland drag-out and drop-in coordinator using ``xdg-desktop-portal`` FileTransfer + URI-list."""

    def __init__(
        self,
        *,
        portal_transfer: Optional[PortalFileTransfer] = None,
        on_paths: Optional[Callable[[List[str]], None]] = None,
        on_leave: Optional[Callable[[], None]] = None,
        require_existing: bool = True,
    ) -> None:
        self.portal_transfer = portal_transfer
        self.on_paths = on_paths
        self.on_leave = on_leave
        self.require_existing = require_existing
        self._lock = threading.RLock()
        self.paths: List[str] = []
        self.active_drag = False
        self.ident: Optional[str] = None
        self.manifest: List[dict] = []
        self.cancelled: Optional[threading.Event] = None
        self._ended: Optional[Callable[[bool], None]] = None
        self._on_complete: Optional[Callable[[bool], None]] = None
        self._wait_file: Optional[Callable[[str], object]] = None
        self._ended_sent = False
        self.drop_committed = False
        self.resolved_paths: Optional[List[str]] = None
        self.portal_key: Optional[str] = None
        self.offered_mimes: List[str] = []

    def on_drag_enter(self, mime_formats: Sequence[str], read_mime: Callable[[str], Optional[bytes]]) -> List[str]:
        paths = extract_mime_paths(
            mime_formats,
            read_mime,
            portal_transfer=self.portal_transfer,
            require_existing=self.require_existing,
        )
        with self._lock:
            self.paths = list(paths)
        if paths and self.on_paths is not None:
            self.on_paths(list(paths))
        return paths

    def on_drag_leave(self) -> None:
        with self._lock:
            self.paths = []
        if self.on_leave is not None:
            self.on_leave()

    def start_drag(
        self,
        ident: str,
        manifest: Sequence[dict],
        cancelled: threading.Event,
        started: Callable[[], None],
        ended: Callable[[bool], None],
        wait_file: Callable[[str], object],
        *,
        on_complete: Optional[Callable[[bool], None]] = None,
    ) -> List[str]:
        with self._lock:
            self.active_drag = True
            self.ident = ident
            self.manifest = [dict(entry) for entry in manifest]
            self.cancelled = cancelled
            self._ended = ended
            self._on_complete = on_complete
            self._wait_file = wait_file
            self._ended_sent = False
            self.drop_committed = False
            self.resolved_paths = None
            self.portal_key = None
            mimes = [URI_LIST_MIME]
            if self.portal_transfer is not None and self.portal_transfer.available():
                mimes.append(PORTAL_FILE_TRANSFER_MIME)
            self.offered_mimes = mimes
        started()
        return list(mimes)

    def retrieve_mime(self, mime_type: str) -> Optional[bytes]:
        """Materialise dropped files when the Wayland compositor/target reads the drag MIME data."""
        with self._lock:
            if not self.active_drag or mime_type not in self.offered_mimes:
                return None
            if self.cancelled is not None and self.cancelled.is_set():
                self._finish_locked(False)
                return None
            manifest = list(self.manifest)
            wait_file = self._wait_file
            cancelled = self.cancelled
            ended = self._ended
            already_ended = self._ended_sent
            if not already_ended:
                self._ended_sent = True
            self.drop_committed = True
            cached = list(self.resolved_paths) if self.resolved_paths is not None else None
        if not already_ended and ended is not None:
            ended(True)
        if cached is None:
            try:
                cached = resolve_manifest_roots(
                    manifest,
                    wait_file,
                    cancelled=cancelled,
                    require_existing=self.require_existing,
                )
            except Exception:
                LOGGER.warning("Wayland drag surface could not resolve promised files for %s", self.ident, exc_info=True)
                with self._lock:
                    self._finish_locked(False, force_ended=True)
                return None
            with self._lock:
                self.resolved_paths = list(cached)
        if mime_type == URI_LIST_MIME:
            return build_uri_list(cached)
        if mime_type == PORTAL_FILE_TRANSFER_MIME and self.portal_transfer is not None:
            with self._lock:
                key = self.portal_key
            if key is None:
                try:
                    key = self.portal_transfer.start_transfer(cached, require_existing=self.require_existing)
                except Exception:
                    LOGGER.warning("Portal FileTransfer failed on Wayland drop", exc_info=True)
                    return None
                with self._lock:
                    self.portal_key = key
            return key.encode("utf-8")
        return None

    def complete_drop(self, accepted: bool = True) -> dict:
        """Finish a Wayland drag-and-drop sequence, returning delivered MIME payloads on success."""
        with self._lock:
            if not self.active_drag:
                return {"accepted": False, "uri_list": b"", "portal_key": None, "paths": []}
            if not accepted or (self.cancelled is not None and self.cancelled.is_set()):
                self._finish_locked(False)
                return {"accepted": False, "uri_list": b"", "portal_key": None, "paths": []}
            wants_portal = PORTAL_FILE_TRANSFER_MIME in self.offered_mimes
        uri_list = self.retrieve_mime(URI_LIST_MIME)
        if uri_list is None:
            return {"accepted": False, "uri_list": b"", "portal_key": None, "paths": []}
        portal_key = None
        if wants_portal:
            raw_key = self.retrieve_mime(PORTAL_FILE_TRANSFER_MIME)
            if raw_key:
                portal_key = raw_key.decode("utf-8")
        with self._lock:
            paths = list(self.resolved_paths or ())
            self._finish_locked(True, keep_portal_key=True)
        return {"accepted": True, "uri_list": uri_list, "portal_key": portal_key, "paths": paths}

    def cancel(self) -> None:
        with self._lock:
            if not self.active_drag:
                return
            self._finish_locked(False)

    def _finish_locked(
        self,
        accepted: bool,
        *,
        force_ended: bool = False,
        keep_portal_key: bool = False,
    ) -> None:
        ended = self._ended
        on_complete = self._on_complete
        should_notify = (not self._ended_sent) or (force_ended and not accepted)
        self._ended_sent = True
        self.active_drag = False
        self.drop_committed = False
        self._on_complete = None
        if not keep_portal_key:
            key, self.portal_key = self.portal_key, None
            if key is not None and self.portal_transfer is not None:
                self.portal_transfer.stop_transfer(key)
        if should_notify and ended is not None:
            ended(bool(accepted))
        if on_complete is not None:
            on_complete(bool(accepted))


class DragInjector:
    """Wraps the active Linux injector (``inject_x11`` or ``inject_portal``) for ``file_drag_v1``."""

    def __init__(self, delegate, adapter) -> None:
        self.delegate, self.adapter = delegate, adapter

    def __getattr__(self, name):
        return getattr(self.delegate, name)

    def inject_mouse_button(self, button: str, down: bool):
        if button == "left" and not down:
            self.adapter.released.set()
        running = self.adapter.native_running.is_set()
        if running:
            LOGGER.info("Native file drag Linux button arrives: %s down=%s", button, down)
        result = self.delegate.inject_mouse_button(button, down)
        if running:
            LOGGER.info("Native file drag Linux button injected: %s down=%s", button, down)
        return result

    def keep_drag(self, peer) -> bool:
        return self.adapter.carry_home(peer)

    def release_all(self):
        with self.adapter.keep_lock:
            buttons = getattr(self.delegate, "_buttons_down", None)
            if self.adapter.keeping:
                if isinstance(buttons, set) and "left" in buttons:
                    buttons.discard("left")
                    try:
                        return self.delegate.release_all()
                    finally:
                        buttons.add("left")
                # On Wayland (inject_portal), buttons live inside Remote; keep left until carry_home releases it.
                return None
            return self.delegate.release_all()


if _HAS_QT and QMimeData is not None:
    class LinuxPromiseMimeData(QMimeData):
        """Lazy ``QMimeData`` that materialises promised files only when dropped on a Linux target."""

        def __init__(self, resolver: Callable[[str], Optional[bytes]], offered_mimes: Sequence[str]):
            super().__init__()
            self._resolver = resolver
            self._offered_mimes = list(offered_mimes)

        @qt_override
        def formats(self):
            return list(self._offered_mimes)

        @qt_override
        def hasFormat(self, mimeType):
            return mimeType in self._offered_mimes

        @qt_override
        def retrieveData(self, mimeType, preferredType):
            if mimeType in self._offered_mimes:
                payload = self._resolver(mimeType)
                if payload is not None:
                    return QByteArray(payload)
            return super().retrieveData(mimeType, preferredType)


    class EdgeTarget(QWidget):
        """Frameless edge strip that captures dragged local file URIs on X11 and Wayland."""

        def __init__(self, adapter):
            flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
            if hasattr(Qt, "X11BypassWindowManagerHint") and adapter.backend == "x11":
                flags |= Qt.X11BypassWindowManagerHint
            super().__init__(None, flags)
            self.adapter = adapter
            self.setAttribute(Qt.WA_ShowWithoutActivating)
            self.setWindowOpacity(0.01)
            self.setAcceptDrops(True)

        @staticmethod
        def _paths_from_mime(mime, portal_transfer=None) -> List[str]:
            formats = list(mime.formats())

            def read_mime(fmt: str) -> Optional[bytes]:
                if not mime.hasFormat(fmt):
                    return None
                return bytes(mime.data(fmt))

            paths = extract_mime_paths(formats, read_mime, portal_transfer=portal_transfer)
            if paths:
                return paths
            urls = [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]
            if urls and len(urls) == len(mime.urls()):
                return _validate_local_paths(urls)
            return []

        @qt_override
        def dragEnterEvent(self, event):
            paths = self._paths_from_mime(event.mimeData(), portal_transfer=self.adapter.portal_transfer)
            if paths:
                self.adapter.paths = paths
                LOGGER.info("Native file drag source detected on Linux (%s): %d items", self.adapter.backend, len(paths))
                event.setDropAction(Qt.CopyAction)
                event.accept()

        @qt_override
        def dragMoveEvent(self, event):
            if self.adapter.paths:
                event.setDropAction(Qt.CopyAction)
                event.accept()

        @qt_override
        def dragLeaveEvent(self, event):
            if not self.adapter.handing_off:
                if self.adapter.paths:
                    LOGGER.info("Native file drag left the Linux edge before handoff")
                self.adapter.paths = []

        @qt_override
        def dropEvent(self, event):
            self.adapter.paths = []
            event.ignore()
else:
    class LinuxPromiseMimeData:  # pragma: no cover - headless fallback when PySide6 is absent
        def __init__(self, resolver: Callable[[str], Optional[bytes]], offered_mimes: Sequence[str]):
            self._resolver = resolver
            self._offered_mimes = list(offered_mimes)

        def formats(self):
            return list(self._offered_mimes)

        def hasFormat(self, mime_type: str) -> bool:
            return mime_type in self._offered_mimes

        def data(self, mime_type: str) -> Optional[bytes]:
            return self._resolver(mime_type) if mime_type in self._offered_mimes else None


    class EdgeTarget:  # pragma: no cover - headless fallback when PySide6 is absent
        def __init__(self, adapter):
            self.adapter = adapter
            self.geometry = (0, 0, 0, 0)
            self.visible = False

        def setGeometry(self, x, y, w, h):
            self.geometry = (x, y, w, h)

        def setVisible(self, visible):
            self.visible = bool(visible)

        def show(self):
            self.visible = True

        def hide(self):
            self.visible = False

        def close(self):
            self.visible = False


class _FallbackSignal:
    """Minimal synchronous signal used when running without an active QApplication."""

    def __init__(self) -> None:
        self._slots: List[Callable] = []

    def connect(self, slot: Callable) -> None:
        self._slots.append(slot)

    def emit(self, *args) -> None:
        for slot in list(self._slots):
            slot(*args)


class _FallbackTimer:
    def __init__(self) -> None:
        self._interval = ACTIVE_TICK_MS
        self._active = False
        self.timeout = _FallbackSignal()

    def setInterval(self, ms: int) -> None:
        self._interval = int(ms)

    def interval(self) -> int:
        return self._interval

    def isActive(self) -> bool:
        return self._active

    def start(self) -> None:
        self._active = True

    def stop(self) -> None:
        self._active = False


def _default_linux_injector(backend: str):
    try:
        import platform_parts

        return platform_parts.injector
    except Exception:
        pass
    try:
        if backend == "x11":
            import inject_x11

            return inject_x11
        import inject_portal

        return inject_portal
    except Exception:
        return None


def _default_linux_desktop(backend: str):
    try:
        import platform_parts

        return platform_parts.desktop
    except Exception:
        pass
    try:
        if backend == "x11":
            import desktop_x11

            return desktop_x11
        import desktop_portal

        return desktop_portal
    except Exception:
        return None


_NativeBase = QObject if (_HAS_QT and QObject is not None) else object


class NativeFileDrag(_NativeBase):
    """Linux native file drag adapter supporting X11 (XDND/Qt) and Wayland (portal FileTransfer)."""

    if _HAS_QT and Signal is not None:
        handoff = Signal(object)
        home = Signal(object)
        woken = Signal()

    def __init__(
        self,
        app,
        *,
        backend: Optional[str] = None,
        portal_transfer: Optional[PortalFileTransfer] = None,
        xdnd_target: Optional[XDNDTarget] = None,
        xdnd_source: Optional[XDNDSource] = None,
        wayland_surface: Optional[WaylandDragSurface] = None,
        injector=None,
        desktop=None,
        clock: Callable[[], float] = time.monotonic,
        require_existing: bool = True,
    ) -> None:
        self._qt_active = bool(_HAS_QT and QApplication is not None and QApplication.instance() is not None)
        if _HAS_QT and QObject is not None:
            super().__init__(app if isinstance(app, QObject) else None)
        self.app = app
        self.backend = backend or detect_backend()
        self.clock = clock
        self._injector_override = injector
        self._desktop_override = desktop
        self.require_existing = require_existing
        self.paths: List[str] = []
        self.targets: List[EdgeTarget] = []
        self.handing_off = False
        self.keeping = False
        self.keep_lock = threading.Lock()
        self._probe = None
        self.released = threading.Event()
        self.active_cancel: Optional[threading.Event] = None
        self.native_running = threading.Event()
        self._run: Optional[dict] = None
        self._shielded = False
        self._closed = False
        self.phone_zone = None

        self.portal_transfer = portal_transfer if portal_transfer is not None else PortalFileTransfer()
        self.xdnd_target = xdnd_target or XDNDTarget(
            on_paths=self._on_backend_paths,
            on_leave=self._on_backend_leave,
            portal_transfer=self.portal_transfer,
            require_existing=require_existing,
        )
        self.xdnd_source = xdnd_source or XDNDSource(
            portal_transfer=self.portal_transfer,
            require_existing=require_existing,
        )
        self.wayland_surface = wayland_surface or WaylandDragSurface(
            portal_transfer=self.portal_transfer,
            on_paths=self._on_backend_paths,
            on_leave=self._on_backend_leave,
            require_existing=require_existing,
        )

        self.service = FileDrag(
            app.files,
            app._send_file_to,
            lambda peer: app._files_peer_caps.get(peer, ()),
            lambda: app.server.owner,
            self,
            clock=clock,
            source_ready=lambda peer: app.sender._owner.file_drag_ready(peer),
            came_home=self._came_home,
            on_activity=self.wake,
        )

        if self._qt_active:
            self.handoff.connect(self._handoff)
            self.home.connect(self._carry_home)
            self.woken.connect(self._resume)
            self.timer = QTimer(self)
            self.timer.setInterval(ACTIVE_TICK_MS)
            self.timer.timeout.connect(self.tick)
        else:
            if not _HAS_QT:
                self.handoff = _FallbackSignal()
                self.home = _FallbackSignal()
                self.woken = _FallbackSignal()
                self.handoff.connect(self._handoff)
                self.home.connect(self._carry_home)
                self.woken.connect(self._resume)
            else:
                self.handoff.connect(self._handoff)
                self.home.connect(self._carry_home)
                self.woken.connect(self._resume)
            self.timer = _FallbackTimer()
            self.timer.setInterval(ACTIVE_TICK_MS)
            self.timer.timeout.connect(self.tick)

        if self._drag_possible():
            self.timer.start()

    def _injector(self):
        if self._injector_override is not None:
            return self._injector_override
        server = getattr(self.app, "server", None)
        inj = getattr(server, "_injector", None)
        if isinstance(inj, DragInjector):
            return inj.delegate
        if inj is not None:
            return inj
        return _default_linux_injector(self.backend)

    def _desktop(self):
        if self._desktop_override is not None:
            return self._desktop_override
        sender = getattr(self.app, "sender", None)
        getter = getattr(sender, "_desktop_module", None)
        if callable(getter):
            return getter()
        return _default_linux_desktop(self.backend)

    def _schedule(self, delay_ms: int, callback: Callable[[], None]) -> None:
        if self._qt_active and QTimer is not None:
            QTimer.singleShot(delay_ms, callback)
        else:
            callback()

    def _on_backend_paths(self, paths: List[str]) -> None:
        if not self.handing_off:
            self.paths = list(paths)

    def _on_backend_leave(self) -> None:
        if not self.handing_off:
            self.paths = []

    def _came_home(self, peer) -> bool:
        sender = getattr(self.app, "sender", None)
        owner = getattr(sender, "_owner", None)
        if owner is None or not hasattr(owner, "home_drag"):
            return False
        lock = getattr(sender, "_lock", None)
        if lock is not None:
            with lock:
                return bool(owner.home_drag(peer))
        return bool(owner.home_drag(peer))

    def _drag_possible(self) -> bool:
        """A drag needs a peer that can take files, a phone zone, or work already in flight."""
        return bool(
            self.phone_zone is not None
            or self.handing_off
            or self.keeping
            or self.native_running.is_set()
            or self.service.active()
            or any(self.service.capable(peer) for peer in list(self.app._files_peer_caps))
        )

    def wake(self) -> None:
        """Start ticking again after something made a drag possible; safe from any thread."""
        if not self._closed:
            self.woken.emit()

    def _resume(self) -> None:
        if not self.timer.isActive() and not self._closed:
            self.timer.start()

    def capture(self) -> bool:
        return bool(
            self.app.sender.input_mode != "keyboard"
            and self.paths
            and not self.handing_off
            and not (self.phone_zone is not None and self.phone_zone.owns_drag)
        )

    def cross(self, peer, edge, offset, display, side) -> bool:
        if not self.capture() or not self.service.capable(peer):
            return False
        self.handing_off = True
        LOGGER.info("Native file drag Linux (%s) handoff requested: %d items", self.backend, len(self.paths))
        self.handoff.emit((peer, edge, offset, display, side, list(self.paths)))
        return True

    def _handoff(self, args) -> None:
        if self.app.sender.input_mode == "keyboard":
            self.handing_off = False
            return
        peer, edge, offset, display, side, paths = args
        self.paths = []
        self.xdnd_target.reset()
        self.wayland_surface.paths = []
        for target in self.targets:
            target.hide()
        injector = self._injector()
        if injector is not None:
            # Escape cancels the local file manager's XDND/Wayland grab while the physical button stays held.
            injector.inject_key("esc", True)
            injector.inject_key("esc", False)
        self._schedule(ACTIVE_TICK_MS, lambda: self._switch(peer, edge, offset, display, side, paths))

    def _switch(self, peer, edge, offset, display, side, paths) -> None:
        try:
            if self.app.sender.input_mode == "keyboard":
                return
            if self.backend == "x11":
                desktop = self._desktop()
                if desktop is not None and not desktop.button_down("left"):
                    LOGGER.info("Native file drag Linux (x11) handoff stopped: left button released")
                    return
            elif self.released.is_set():
                LOGGER.info("Native file drag Linux (wayland) handoff stopped: left button released")
                return
            if not self.app.sender.go(peer, edge, offset, display, side):
                LOGGER.info("Native file drag Linux (%s) handoff stopped: input switch refused", self.backend)
                return
            if self.service.begin(peer, paths):
                with self.app.sender._lock:
                    self.app.sender._owner.continue_file_drag()
        finally:
            self.handing_off = False

    def carry_home(self, peer) -> bool:
        """Link thread, under the receiver's lock: take a file drag held on this Linux machine home."""
        if (
            self.native_running.is_set()
            or self.handing_off
            or self.keeping
            or not self.service.capable(peer)
        ):
            return False
        if self.backend == "wayland" and not self.paths and not self.wayland_surface.paths:
            # Wayland cannot spawn an arbitrary positioned global probe window under the pointer.
            return False
        self.keeping = self.handing_off = True
        if self.backend == "x11":
            self.paths = []
        self.home.emit(peer)
        return True

    def _carry_home(self, peer) -> None:
        injector = self._injector()
        if self.backend == "wayland":
            paths = list(self.paths or self.wayland_surface.paths)
            if paths and injector is not None:
                injector.inject_key("esc", True)
                injector.inject_key("esc", False)
            self._schedule(ACTIVE_TICK_MS if paths else 0, lambda: self._let_go_home(peer, paths))
            return

        if self._qt_active and QCursor is not None:
            point = QCursor.pos()
            if self._probe is None:
                self._probe = EdgeTarget(self)
            self._probe.setGeometry(point.x() - 8, point.y() - 8, 16, 16)
            self._probe.show()
        if injector is not None:
            injector.inject_mouse_move(0, 0)
        began = self.clock()

        def look():
            if not self.paths and self._qt_active and self.clock() - began < PROBE_MS / 1000.0:
                if injector is not None:
                    injector.inject_mouse_move(0, 0)
                self._schedule(ACTIVE_TICK_MS, look)
                return
            paths = list(self.paths or self.xdnd_target.paths)
            if self._probe is not None:
                self._probe.hide()
            LOGGER.info("Native file drag Linux carry home: %d items under the kept press", len(paths))
            if paths and injector is not None:
                injector.inject_key("esc", True)
                injector.inject_key("esc", False)
            self._schedule(ACTIVE_TICK_MS if paths else 0, lambda: self._let_go_home(peer, paths))

        self._schedule(ACTIVE_TICK_MS, look)

    def _let_go_home(self, peer, paths: List[str]) -> None:
        injector = self._injector()
        try:
            with self.keep_lock:
                if injector is not None:
                    buttons = getattr(injector, "_buttons_down", None)
                    if buttons is None or "left" in buttons:
                        injector.inject_mouse_button("left", False)
        finally:
            self.paths = []
            self.wayland_surface.paths = []
            self.keeping = self.handing_off = False
        if paths:
            self.service.begin(peer, paths, home=True)

    @qt_override
    def eventFilter(self, watched, event) -> bool:
        if DRAG_EVENTS and event.type() in DRAG_EVENTS and self.native_running.is_set():
            event.ignore()
            return True
        return False

    def _shield(self, on: bool) -> None:
        if not self._qt_active or QApplication is None:
            return
        app = QApplication.instance()
        if app is not None and on != self._shielded:
            self._shielded = on
            (app.installEventFilter if on else app.removeEventFilter)(self)

    def _watch_hang(self, now: Optional[float] = None) -> None:
        run = self._run
        if run is None or run["read"] or not run["decided"] or not self.native_running.is_set():
            return
        now = self.clock() if now is None else now
        run["released_at"] = run["released_at"] or now
        if now - run["released_at"] > DROP_HANG_S:
            LOGGER.warning(
                "Native file drag Linux (%s) drop target neither returned nor read %d s after drop; ending drag",
                self.backend,
                DROP_HANG_S,
            )
            run["abandoned"] = True
            self._run = None
            self.native_running.clear()
            run["ended"](False)

    def tick(self) -> None:
        self.service.tick()
        self._wake_cancelled()
        self._watch_hang()
        self._shield(self.native_running.is_set())
        sender = self.app.sender
        desktop = self._desktop()
        button_down = bool(desktop.button_down("left")) if desktop is not None else False
        if self.phone_zone is not None and self._qt_active and QCursor is not None:
            phone_armed = self.phone_zone.tick(button_down, QCursor.pos())
        else:
            phone_armed = False
        if self.phone_zone is not None and self.phone_zone.owns_drag:
            self.paths = []
            for target in self.targets:
                target.hide()
            return

        if sender.redirecting or self.native_running.is_set():
            visible = False
        elif self.backend == "x11":
            visible = bool(
                sender.input_mode != "keyboard"
                and not sender.edges_held
                and not self.handing_off
                and button_down
                and not phone_armed
                and any(self.service.capable(peer) for peer, _ in sender._models)
            )
        else:
            # Wayland cannot globally poll button_down or place global borderless windows.
            visible = False

        busy = visible or self.handing_off or self.native_running.is_set() or bool(self.paths)
        interval = ACTIVE_TICK_MS if busy else IDLE_TICK_MS
        if self.timer.interval() != interval:
            self.timer.setInterval(interval)

        if not visible:
            for target in self.targets:
                target.hide()
            if self.backend == "x11" and not self.handing_off:
                self.paths = []
            if not self._drag_possible():
                self.timer.stop()
            return

        if not self._qt_active or QApplication is None or QCursor is None:
            return
        screens = QApplication.screens()
        while len(self.targets) < len(screens) * 4:
            self.targets.append(EdgeTarget(self))
        point = QCursor.pos()
        edges = {model.edge for peer, model in sender._models if self.service.capable(peer)}
        index = 0
        for screen in screens:
            r = screen.geometry()
            for edge, (x, y, w, h) in zip(
                ("left", "right", "top", "bottom"),
                (
                    (r.left(), r.top(), 2, r.height()),
                    (r.right() - 1, r.top(), 2, r.height()),
                    (r.left(), r.top(), r.width(), 2),
                    (r.left(), r.bottom() - 1, r.width(), 2),
                ),
            ):
                target = self.targets[index]
                target.setGeometry(x, y, w, h)
                target.setVisible(bool(edge in edges and r.adjusted(-3, -3, 3, 3).contains(point)))
                index += 1
        for target in self.targets[index:]:
            target.hide()

    def start(self, ident, manifest, cancelled, started, ended, wait_file) -> None:
        """Start an incoming native Linux drag session (XDND on X11, portal/Wayland surface on Wayland)."""
        self.released = threading.Event()
        self.active_cancel = cancelled
        released = self.released
        current = self._run = {
            "id": ident,
            "released": released,
            "released_at": None,
            "decided": False,
            "read": False,
            "abandoned": False,
            "ended": ended,
            "pressed": False,
        }
        self.native_running.set()
        self.wake()
        self._shield(True)
        injector = self._injector()

        def safe_ended(dropped: bool) -> None:
            current["decided"] = True
            if dropped:
                current["read"] = True
            ended(bool(dropped) and not cancelled.is_set())

        def on_complete(_accepted: bool) -> None:
            current["decided"] = True
            self._cleanup_run(current, injector)

        def safe_wait_file(relative: str):
            current["read"] = True
            return wait_file(relative)

        if not released.is_set() and injector is not None:
            injector.inject_mouse_button("left", True)
            current["pressed"] = True

        if self.backend == "wayland":
            self.wayland_surface.start_drag(
                ident,
                manifest,
                cancelled,
                started,
                safe_ended,
                safe_wait_file,
                on_complete=on_complete,
            )
            if self._qt_active and QDrag is not None and QWidget is not None:
                self._schedule(
                    0,
                    lambda: self._run_qt_drag(
                        current,
                        self.wayland_surface.offered_mimes,
                        self.wayland_surface.retrieve_mime,
                        self.wayland_surface.complete_drop,
                        cancelled,
                    ),
                )
        else:
            self.xdnd_source.begin(
                ident,
                manifest,
                cancelled,
                started,
                safe_ended,
                safe_wait_file,
                on_complete=on_complete,
            )
            if self._qt_active and QDrag is not None and QWidget is not None:
                self._schedule(
                    0,
                    lambda: self._run_qt_drag(
                        current,
                        self.xdnd_source.offered_types,
                        lambda mime: self.xdnd_source.handle_selection_request(0, mime, allow_implicit_drop=True),
                        lambda accepted: self.xdnd_source.handle_finished(0, accepted),
                        cancelled,
                    ),
                )

    def _run_qt_drag(self, current, offered_mimes, resolver, finish_cb, cancelled) -> None:
        if self._run is not current or not self.native_running.is_set() or cancelled.is_set():
            finish_cb(False)
            return
        anchor = QWidget(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
        try:
            drag = QDrag(anchor)
            mime = LinuxPromiseMimeData(resolver, offered_mimes)
            drag.setMimeData(mime)
            action = drag.exec(Qt.CopyAction)
            finish_cb(bool(action == Qt.CopyAction and not cancelled.is_set()))
        except Exception:
            LOGGER.exception("Linux Qt native file drag failed")
            finish_cb(False)
        finally:
            anchor.close()

    def _cleanup_run(self, current: dict, injector) -> None:
        try:
            if current.get("pressed") and not current.get("abandoned") and injector is not None:
                buttons = getattr(injector, "_buttons_down", None)
                if buttons is None or "left" in buttons:
                    injector.inject_mouse_button("left", False)
                current["pressed"] = False
        except Exception:
            LOGGER.exception("Native file drag Linux cleanup failed")
        finally:
            if not current.get("abandoned"):
                self.native_running.clear()
            if self._run is current:
                self._run = None

    def _wake_cancelled(self) -> None:
        if self.active_cancel is not None and self.active_cancel.is_set() and self.native_running.is_set():
            if self.backend == "wayland":
                self.wayland_surface.cancel()
            else:
                self.xdnd_source.cancel()
            injector = self._injector()
            if injector is not None:
                injector.inject_mouse_move(0, 0)

    def close(self) -> None:
        self._closed = True
        self.service.close()
        self._wake_cancelled()
        self.timer.stop()
        self._shield(False)
        if self.phone_zone is not None:
            self.phone_zone.close()
        self.xdnd_target.reset()
        self.xdnd_source.cancel()
        self.wayland_surface.cancel()
        self.portal_transfer.close()
        for target in self.targets + ([self._probe] if self._probe is not None else []):
            target.close()
        self.targets = []
        self._probe = None
