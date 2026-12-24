"""The clipboard on Wayland, through the portal Clipboard on inject_portal's RemoteDesktop session,
with an unsandboxed Wayland data-control fallback when the desktop portal omits Clipboard (such as
Pop!_OS 24.04 COSMIC): the same four functions as clipboard_x11.py.

A Wayland desktop gives the clipboard only to the focused app, so a background app reaches it
through the portal, which GNOME ties to a remote control session: the one the injector opens,
which the desktop asks about once. When the desktop portal does not offer Clipboard and Beamer
runs outside a Flatpak sandbox, Beamer falls back to Wayland data-control
(`ext_data_control_manager_v1` / `zwlr_data_control_manager_v1`, or `wl-copy`/`wl-paste`). When
running inside a Flatpak sandbox without portal Clipboard, Beamer surfaces an explicit Readiness
diagnostic recommending the native Linux .deb package.

Another app's copy is read from an fd handed over by the portal or data-control compositor, on the
caller's thread, so a slow app costs one clipboard sync and never blocks input. Beamer's own copy
is offered as text, rich representations and PNG and written to each app that pastes it. Ownership
is tracked so Beamer's own writes are never echoed back."""

from core.i18n import N_

import array
from collections import deque
import logging
import os
import queue
import select
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Set, Tuple

import inject_portal
from core.clipboard import (MAX_BUNDLE_BYTES, MAX_REPRESENTATION_BYTES, SUPPORTED_REPRESENTATIONS,
                            local_files_from_uri_list, normalise_bundle, privacy_reason)

LOGGER = logging.getLogger(__name__)

TEXT_MIMES = ("text/plain;charset=utf-8", "text/plain", "UTF8_STRING", "STRING", "TEXT")
PNG_MIME = "image/png"
TIMEOUT_SECONDS = 2.0
# Each wait in set_contents, which runs on the link's reader: two stay under the sender's 1.5 s
# wait for an acknowledgement (core/link.py ACK_STALL_SECONDS).
SET_SECONDS = 0.5
SETUP_SECONDS = 2.0
TICK_SECONDS = 0.1
MAX_BYTES = 64 * 1024 * 1024
MAX_WAYLAND_BUFFER = 256 * 1024
_ANY_STAMP = object()
PRIVACY_FORMATS = ("x-kde-passwordManagerHint", "application/x-kde-passwordManagerHint",
                   "org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType",
                   "application/x-nspasteboard-concealed", "application/x-nspasteboard-transient")

EXT_DATA_CONTROL_MANAGER = "ext_data_control_manager_v1"
WLR_DATA_CONTROL_MANAGER = "zwlr_data_control_manager_v1"
DATA_CONTROL_MANAGERS = (EXT_DATA_CONTROL_MANAGER, WLR_DATA_CONTROL_MANAGER)

_synced: Optional[int] = None
_stamp_lock = threading.Lock()
_stamp_counter = 0
_fallback_lock = threading.RLock()
_fallback: Optional[object] = None


def _next_stamp() -> int:
    global _stamp_counter
    with _stamp_lock:
        remote = inject_portal._remote
        if remote is not None and isinstance(getattr(remote, "stamp", None), int):
            if remote.stamp > _stamp_counter:
                _stamp_counter = remote.stamp
        _stamp_counter += 1
        return _stamp_counter


def _wl_uint(value: int) -> bytes:
    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
        raise ValueError("Wayland unsigned value is outside its range")
    return struct.pack("=I", value)


def _wl_string(value: str) -> bytes:
    data = value.encode("utf-8") + b"\0"
    return _wl_uint(len(data)) + data + b"\0" * (-len(data) % 4)


def _wl_read_string(body: bytes, offset: int = 0) -> Tuple[str, int]:
    if len(body) < offset + 4:
        raise RuntimeError("Malformed Wayland string length")
    (length,) = struct.unpack_from("=I", body, offset)
    if length == 0:
        raise RuntimeError("Empty Wayland string without NUL terminator")
    start = offset + 4
    end = start + length
    padded = start + ((length + 3) & ~3)
    if len(body) < padded or body[end - 1] != 0:
        raise RuntimeError("Malformed Wayland string payload")
    return body[start:end - 1].decode("utf-8", "replace"), padded


def _connect_wayland_socket(environ=None) -> socket.socket:
    values = os.environ if environ is None else environ
    name = values.get("WAYLAND_DISPLAY")
    if not name:
        raise RuntimeError("No WAYLAND_DISPLAY set")
    if not os.path.isabs(name):
        runtime = values.get("XDG_RUNTIME_DIR")
        if not runtime:
            raise RuntimeError("No XDG_RUNTIME_DIR set")
        name = os.path.join(runtime, name)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(SETUP_SECONDS)
        sock.connect(name)
    except Exception:
        sock.close()
        raise
    return sock


class _DataControlEnded(Exception):
    pass


class WaylandDataControlBackend:
    """Unsandboxed Wayland clipboard backend speaking `ext-data-control-v1` or
    `zwlr-data-control-v1` directly over the Wayland display socket.

    One dedicated daemon thread owns the socket, object table and selection events. Callers ask
    it for offered MIME types, pipe fds for reading, or selection writes without touching the
    socket from other threads."""

    def __init__(self, connect: Optional[Callable[[], socket.socket]] = None) -> None:
        self._connect = connect or _connect_wayland_socket
        self._socket: Optional[socket.socket] = None
        self._next_id = 2
        self._buffer = b""
        self._received_fds: deque[int] = deque()
        self._globals: Dict[str, Tuple[int, int]] = {}
        self._bound: Set[int] = set()
        self._callbacks: Set[int] = set()
        self._registry_id: Optional[int] = None
        self._seat_id: Optional[int] = None
        self._manager_id: Optional[int] = None
        self._device_id: Optional[int] = None
        self._pending_offers: Dict[int, List[str]] = {}
        self._selection_offer: Optional[int] = None
        self._sources: Set[int] = set()
        self._destroyed_sources: Set[int] = set()
        self._source_id: Optional[int] = None
        self._own_offer_mimes: frozenset[str] = frozenset()
        self._own_echo_pending = False
        self.protocol_name = ""
        self.backend_name = "wayland-data-control"

        self._commands: "queue.Queue" = queue.Queue()
        self._wake_read, self._wake_write = os.pipe()
        os.set_blocking(self._wake_read, False)
        os.set_blocking(self._wake_write, False)
        self._pipes_closed = False
        self._pipe_lock = threading.Lock()

        self._stopping = threading.Event()
        self._setup_done = threading.Event()
        self._setup_error: Optional[BaseException] = None
        self.ready = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self.offered: List[str] = []
        self.ours = False
        self.changes = 0
        self.stamp = _next_stamp()
        self.clipboard_write_stamp: Optional[int] = None
        self.offer: Dict[str, bytes] = {}

    def start(self, timeout: float = SETUP_SECONDS) -> None:
        self._thread = threading.Thread(target=self._run, name="Beamer-wayland-clipboard", daemon=True)
        self._thread.start()
        if not self._setup_done.wait(timeout):
            self.stop()
            raise RuntimeError("Timed out starting Wayland data-control clipboard")
        if self._setup_error is not None:
            error = self._setup_error
            self.stop()
            raise RuntimeError(str(error)) from error

    def stop(self) -> None:
        self._stopping.set()
        self._wake()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._close_pipes()

    def ask(self, work: Callable[["WaylandDataControlBackend"], object], default=None,
            timeout: float = TIMEOUT_SECONDS, discard: Optional[Callable[[object], None]] = None):
        if self._stopping.is_set() or not self.ready.is_set():
            return default
        answer = inject_portal._Answer(discard)
        self._commands.put((work, answer))
        self._wake()
        return answer.wait(timeout, default)

    def _wake(self) -> None:
        with self._pipe_lock:
            if self._pipes_closed:
                return
            try:
                os.write(self._wake_write, b"x")
            except (BlockingIOError, OSError):
                pass

    def _close_pipes(self) -> None:
        with self._pipe_lock:
            if self._pipes_closed:
                return
            self._pipes_closed = True
            for fd in (self._wake_read, self._wake_write):
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _id(self) -> int:
        if self._next_id >= 0xFF000000:
            raise RuntimeError("Wayland data-control connection exhausted its object IDs")
        value = self._next_id
        self._next_id += 1
        return value

    def _send(self, obj: int, opcode: int, body: bytes = b"", fd: Optional[int] = None) -> None:
        if self._socket is None:
            raise RuntimeError("Wayland data-control connection is closed")
        size = len(body) + 8
        if size > 65535:
            raise ValueError("Wayland data-control request is too large")
        packet = struct.pack("=II", obj, (size << 16) | opcode) + body
        if fd is None:
            self._socket.sendall(packet)
            return
        sent = self._socket.sendmsg(
            [packet],
            [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))],
        )
        if sent < len(packet):
            self._socket.sendall(packet[sent:])

    def _bind(self, interface: str) -> int:
        name, version = self._globals[interface]
        if version < 1:
            raise RuntimeError(f"Wayland interface {interface} has no supported version")
        obj_id = self._id()
        self._send(self._registry_id, 0, _wl_uint(name) + _wl_string(interface) + _wl_uint(1) + _wl_uint(obj_id))
        self._bound.add(name)
        return obj_id

    def _destroy_offer(self, offer_id: Optional[int]) -> None:
        if offer_id is None or offer_id == 0 or self._socket is None:
            return
        try:
            self._send(offer_id, 1)
        except (OSError, RuntimeError):
            pass

    def _destroy_source(self, source_id: Optional[int]) -> None:
        if source_id is None or source_id not in self._sources:
            return
        self._sources.discard(source_id)
        self._destroyed_sources.add(source_id)
        if self._socket is None:
            return
        try:
            self._send(source_id, 1)
        except (OSError, RuntimeError):
            pass

    def _recv_once(self) -> None:
        cmsg_space = socket.CMSG_SPACE(64 * array.array("i").itemsize)
        data, ancdata, flags, _addr = self._socket.recvmsg(65536, cmsg_space)
        for level, kind, raw in ancdata:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                fds = array.array("i")
                usable = len(raw) - (len(raw) % fds.itemsize)
                fds.frombytes(raw[:usable])
                self._received_fds.extend(fds)
        if flags & getattr(socket, "MSG_CTRUNC", 0):
            raise RuntimeError("Wayland clipboard ancillary data was truncated")
        if not data:
            raise _DataControlEnded("The Wayland clipboard connection closed")
        self._buffer += data
        if len(self._buffer) > MAX_WAYLAND_BUFFER:
            raise RuntimeError("Wayland clipboard event buffer exceeded its limit")

    def _drain(self) -> None:
        self._dispatch_events()
        while self._socket is not None and select.select([self._socket], [], [], 0)[0]:
            self._recv_once()
            self._dispatch_events()

    def _roundtrip(self, timeout: float = SETUP_SECONDS) -> None:
        callback = self._id()
        self._callbacks.add(callback)
        self._send(1, 0, _wl_uint(callback))
        deadline = time.monotonic() + timeout
        while callback in self._callbacks:
            self._drain()
            if callback not in self._callbacks:
                break
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([self._socket], [], [], left)[0]:
                raise RuntimeError("The Wayland compositor did not answer clipboard setup")

    def _dispatch_events(self) -> None:
        while len(self._buffer) >= 8:
            obj, word = struct.unpack_from("=II", self._buffer)
            size, opcode = word >> 16, word & 0xFFFF
            if size < 8 or size % 4:
                raise RuntimeError("Malformed Wayland clipboard event")
            if len(self._buffer) < size:
                return
            body, self._buffer = self._buffer[8:size], self._buffer[size:]
            self._handle_event(obj, opcode, body)

    def _handle_event(self, obj: int, opcode: int, body: bytes) -> None:
        if obj == 1:
            if opcode == 0:
                if len(body) >= 12:
                    target_id, code = struct.unpack_from("=II", body)
                    message, _ = _wl_read_string(body, 8)
                    raise RuntimeError(f"Wayland protocol error {code} on object {target_id}: {message}")
                raise RuntimeError("Wayland compositor refused clipboard access")
            if opcode == 1 and len(body) >= 4:
                self._destroyed_sources.discard(struct.unpack_from("=I", body)[0])
            return
        if obj == self._registry_id:
            if opcode == 0:
                if len(body) < 12:
                    raise RuntimeError("Malformed Wayland registry global event")
                (name,) = struct.unpack_from("=I", body, 0)
                interface, next_offset = _wl_read_string(body, 4)
                if len(body) < next_offset + 4:
                    raise RuntimeError("Malformed Wayland registry version")
                (version,) = struct.unpack_from("=I", body, next_offset)
                self._globals.setdefault(interface, (name, version))
            elif opcode == 1 and len(body) >= 4:
                (name,) = struct.unpack_from("=I", body, 0)
                if name in self._bound:
                    raise _DataControlEnded("The Wayland compositor removed a clipboard global")
            return
        if obj in self._callbacks and opcode == 0:
            self._callbacks.discard(obj)
            return
        if obj == self._device_id:
            if opcode == 0 and len(body) >= 4:
                (offer_id,) = struct.unpack_from("=I", body, 0)
                self._pending_offers[offer_id] = []
            elif opcode == 1 and len(body) >= 4:
                (offer_id,) = struct.unpack_from("=I", body, 0)
                self._on_selection(offer_id)
            elif opcode == 2:
                raise _DataControlEnded("The Wayland compositor ended clipboard data control")
            elif opcode == 3 and len(body) >= 4:
                # Primary (middle-click) selection is not synced; destroy its offer immediately.
                (offer_id,) = struct.unpack_from("=I", body, 0)
                self._pending_offers.pop(offer_id, None)
                if offer_id != 0 and offer_id != self._selection_offer:
                    self._destroy_offer(offer_id)
            return
        if obj in self._pending_offers and opcode == 0:
            mime, _ = _wl_read_string(body, 0)
            self._pending_offers[obj].append(mime)
            return
        if obj in self._destroyed_sources:
            if opcode == 0 and self._received_fds:
                os.close(self._received_fds.popleft())
            return
        if obj in self._sources:
            if opcode == 0:
                mime, _ = _wl_read_string(body, 0)
                fd = self._received_fds.popleft() if self._received_fds else None
                if fd is not None:
                    self._on_source_send(obj, mime, fd)
            elif opcode == 1:
                self._destroy_source(obj)
                if obj == self._source_id:
                    self._source_id = None
                    self._own_echo_pending = False
                    self.ours = False

    def _on_selection(self, offer_id: int) -> None:
        previous = self._selection_offer
        if previous is not None and previous != offer_id:
            self._destroy_offer(previous)
        if offer_id == 0:
            self._selection_offer = None
            self.offered = []
            self.ours = False
            self._own_echo_pending = False
            self.changes += 1
            self.stamp = _next_stamp()
            return
        mimes = self._pending_offers.pop(offer_id, [])
        self._selection_offer = offer_id
        if (self._own_echo_pending and self._source_id is not None
                and frozenset(mimes) == self._own_offer_mimes):
            self._own_echo_pending = False
            self.ours = True
            return
        self._own_echo_pending = False
        self.ours = False
        self.offered = list(mimes)
        self.changes += 1
        self.stamp = _next_stamp()

    def _on_source_send(self, source_id: int, mime: str, fd: int) -> None:
        if source_id != self._source_id:
            try:
                os.close(fd)
            except OSError:
                pass
            return
        data = self.offer.get(mime)
        if data is None:
            try:
                os.close(fd)
            except OSError:
                pass
            return
        stopping = self._stopping
        threading.Thread(
            target=inject_portal._write_all,
            args=(fd, data, inject_portal.WRITE_SECONDS, stopping),
            name="Beamer-wl-clipboard-write",
            daemon=True,
        ).start()

    def open_selection(self, mime: str) -> Optional[int]:
        """Request `mime` from the active Wayland offer and return the read-end pipe fd."""
        if self._selection_offer is None or self.ours:
            return None
        read_fd, write_fd = os.pipe()
        try:
            self._send(self._selection_offer, 0, _wl_string(mime), fd=write_fd)
        except Exception:
            os.close(read_fd)
            raise
        finally:
            os.close(write_fd)
        return read_fd

    def set_selection(self, offer: Dict[str, bytes]) -> bool:
        """Take ownership of the Wayland clipboard with `offer` ({mime: bytes})."""
        if not offer or self._manager_id is None or self._device_id is None:
            return False
        source_id = self._id()
        self._send(self._manager_id, 0, _wl_uint(source_id))
        for mime in offer:
            self._send(source_id, 0, _wl_string(mime))
        self._send(self._device_id, 0, _wl_uint(source_id))
        old_source = self._source_id
        self._sources.add(source_id)
        self._source_id = source_id
        self.offer = dict(offer)
        self._own_offer_mimes = frozenset(offer.keys())
        self._own_echo_pending = True
        self.ours = True
        self.stamp = _next_stamp()
        self.clipboard_write_stamp = self.stamp
        if old_source is not None and old_source != source_id:
            self._destroy_source(old_source)
        return True

    def _setup(self) -> None:
        self._socket = self._connect()
        self._socket.settimeout(SETUP_SECONDS)
        self._registry_id = self._id()
        self._send(1, 1, _wl_uint(self._registry_id))
        self._roundtrip()
        if "wl_seat" not in self._globals:
            raise RuntimeError("This Wayland compositor exposes no wl_seat")
        manager_iface = next((name for name in DATA_CONTROL_MANAGERS if name in self._globals), None)
        if manager_iface is None:
            raise RuntimeError("This Wayland compositor exposes no data-control clipboard protocol")
        self.protocol_name = manager_iface
        self.backend_name = manager_iface
        self._seat_id = self._bind("wl_seat")
        self._manager_id = self._bind(manager_iface)
        self._device_id = self._id()
        # get_data_device(id: new_id, seat: object)
        self._send(self._manager_id, 1, _wl_uint(self._device_id) + _wl_uint(self._seat_id))
        self._roundtrip()

    def _run_commands(self) -> None:
        while True:
            try:
                work, answer = self._commands.get_nowait()
            except queue.Empty:
                return
            try:
                answer.give(True, work(self))
            except Exception:
                LOGGER.exception("Could not answer a Wayland clipboard request")
                answer.give(False, None)

    def _run(self) -> None:
        try:
            try:
                self._setup()
            except BaseException as exc:
                self._setup_error = exc
                self._setup_done.set()
                return
            self.ready.set()
            self._setup_done.set()
            while not self._stopping.is_set():
                if self._commands.empty():
                    ready, _, _ = select.select([self._socket, self._wake_read], [], [], TICK_SECONDS)
                    if self._wake_read in ready:
                        try:
                            while os.read(self._wake_read, 256):
                                pass
                        except BlockingIOError:
                            pass
                if self._stopping.is_set():
                    break
                self._drain()
                self._run_commands()
        except _DataControlEnded as exc:
            if not self._stopping.is_set():
                LOGGER.info("%s", exc)
        except Exception:
            if not self._stopping.is_set():
                LOGGER.exception("Wayland data-control clipboard stopped")
        finally:
            self._teardown()

    def _teardown(self) -> None:
        self.ready.clear()
        self._setup_done.set()
        if self._socket is not None:
            try:
                if self._selection_offer is not None:
                    self._destroy_offer(self._selection_offer)
                for pending_id in list(self._pending_offers):
                    self._destroy_offer(pending_id)
                for source_id in list(self._sources):
                    self._destroy_source(source_id)
                if self._device_id is not None:
                    self._send(self._device_id, 1)
                if self._manager_id is not None:
                    self._send(self._manager_id, 2)
            except (OSError, RuntimeError):
                pass
            try:
                self._socket.close()
            except OSError:
                pass
            self._socket = None
        while self._received_fds:
            fd = self._received_fds.popleft()
            try:
                os.close(fd)
            except OSError:
                pass
        while True:
            try:
                _work, answer = self._commands.get_nowait()
            except queue.Empty:
                break
            answer.give(False, None)
        self._close_pipes()


class WlClipboardBackend:
    """Unsandboxed Wayland clipboard fallback backed by `wl-copy` and `wl-paste`."""

    backend_name = "wl-clipboard"

    def __init__(self, wl_copy: Optional[str] = None, wl_paste: Optional[str] = None,
                 popen=subprocess.Popen, run=subprocess.run) -> None:
        self._wl_copy = wl_copy if wl_copy is not None else shutil.which("wl-copy")
        self._wl_paste = wl_paste if wl_paste is not None else shutil.which("wl-paste")
        self._popen = popen
        self._run = run
        self._lock = threading.RLock()
        self._stopping = threading.Event()
        self.ready = threading.Event()
        self._watch_proc = None
        self._copy_proc = None
        self._watch_thread: Optional[threading.Thread] = None
        self._own_echo_pending = False

        self.offered: List[str] = []
        self.ours = False
        self.changes = 0
        self.stamp = _next_stamp()
        self.clipboard_write_stamp: Optional[int] = None

    def start(self, timeout: float = SETUP_SECONDS) -> None:
        if not self._wl_copy or not self._wl_paste:
            raise RuntimeError("wl-copy and wl-paste are not installed")
        self.offered = self._list_types(timeout=min(timeout, TIMEOUT_SECONDS))
        self.ready.set()
        self._start_watcher()

    def _list_types(self, timeout: float = TIMEOUT_SECONDS) -> List[str]:
        result = self._run(
            [self._wl_paste, "--list-types"],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if result.returncode == 0:
            text = result.stdout.decode("utf-8", "replace")
            return [line.strip() for line in text.splitlines() if line.strip()]
        stderr = result.stderr.decode("utf-8", "replace").strip()
        if result.returncode == 1 and (not stderr or "nothing is copied" in stderr.lower()):
            return []
        raise RuntimeError(f"wl-paste failed: {stderr or result.returncode}")

    def _start_watcher(self) -> None:
        printf_bin = shutil.which("printf")
        if printf_bin:
            cmd = [self._wl_paste, "--watch", printf_bin, "x\\n"]
        else:
            cmd = [self._wl_paste, "--watch", sys.executable, "-c", "print('x', flush=True)"]
        try:
            proc = self._popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return
        self._watch_proc = proc
        self._watch_thread = threading.Thread(target=self._watch_loop, args=(proc,),
                                              name="Beamer-wl-clipboard-watch", daemon=True)
        self._watch_thread.start()

    def _watch_loop(self, proc) -> None:
        stdout = getattr(proc, "stdout", None)
        if stdout is None:
            return
        try:
            for _line in stdout:
                if self._stopping.is_set():
                    break
                with self._lock:
                    copy_alive = self._copy_proc is not None and self._copy_proc.poll() is None
                    if self._own_echo_pending and copy_alive:
                        self._own_echo_pending = False
                        self.ours = True
                        continue
                try:
                    offered = self._list_types(timeout=TIMEOUT_SECONDS)
                except Exception:
                    continue
                with self._lock:
                    self._own_echo_pending = False
                    self.ours = False
                    self.offered = offered
                    self.changes += 1
                    self.stamp = _next_stamp()
        except Exception:
            if not self._stopping.is_set():
                LOGGER.debug("wl-paste watcher ended")

    def ask(self, work: Callable[["WlClipboardBackend"], object], default=None,
            timeout: float = TIMEOUT_SECONDS, discard: Optional[Callable[[object], None]] = None):
        if self._stopping.is_set() or not self.ready.is_set():
            return default
        with self._lock:
            return work(self)

    def read_selection(self, mime: str, changes=None, maximum: int = MAX_REPRESENTATION_BYTES) -> Optional[bytes]:
        with self._lock:
            if changes is not None and (self.changes != changes or self.ours):
                return None
        proc = self._popen(
            [self._wl_paste, "--no-newline", "--type", mime],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            limit = min(MAX_BYTES, maximum)
            chunks = []
            size = 0
            deadline = time.monotonic() + TIMEOUT_SECONDS
            fd = proc.stdout.fileno()
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    proc.kill()
                    proc.wait(timeout=1.0)
                    raise OSError("the clipboard transfer timed out")
                ready, _, _ = select.select([fd], [], [], left)
                if not ready:
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    proc.kill()
                    proc.wait(timeout=1.0)
                    LOGGER.warning("The clipboard is larger than Beamer sends; leaving it")
                    raise OverflowError("Clipboard exceeds the size limit")
                chunks.append(chunk)
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            if proc.returncode != 0:
                raise OSError("the clipboard transfer failed")
            return b"".join(chunks)
        except Exception:
            if proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            raise
        finally:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def _stop_proc(self, proc) -> None:
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
        for stream in (getattr(proc, "stdin", None), getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
            if stream is not None and not getattr(stream, "closed", False):
                try:
                    stream.close()
                except OSError:
                    pass

    def set_selection(self, offer: Dict[str, bytes]) -> bool:
        if not offer:
            return False
        if PNG_MIME in offer and "text/plain" not in offer and "text/plain;charset=utf-8" not in offer:
            mime = PNG_MIME
        elif "text/plain;charset=utf-8" in offer:
            mime = "text/plain;charset=utf-8"
        elif "text/plain" in offer:
            mime = "text/plain"
        else:
            mime = next(iter(offer))
        data = offer[mime]
        with self._lock:
            self._stop_proc(self._copy_proc)
            self._copy_proc = None
            proc = self._popen(
                [self._wl_copy, "--foreground", "--type", mime],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                if proc.stdin is not None:
                    proc.stdin.write(data)
                    proc.stdin.close()
            except Exception:
                self._stop_proc(proc)
                raise
            self._copy_proc = proc
            self.ours = True
            self._own_echo_pending = True
            self.stamp = _next_stamp()
            self.clipboard_write_stamp = self.stamp
            return True

    def stop(self) -> None:
        self._stopping.set()
        self.ready.clear()
        with self._lock:
            watch = self._watch_proc
            copy = self._copy_proc
            self._watch_proc = None
            self._copy_proc = None
        self._stop_proc(watch)
        self._stop_proc(copy)
        thread = self._watch_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)


_data_control_factory: Callable[[], object] = WaylandDataControlBackend
_wl_clipboard_factory: Callable[[], object] = WlClipboardBackend


def _active_fallback():
    with _fallback_lock:
        backend = _fallback
    if backend is not None and backend.ready.is_set():
        return backend
    return None


def active_backend_name() -> str:
    """Name of the active Wayland clipboard backend: 'portal', a fallback name, or 'unavailable'."""
    backend = _active_fallback()
    if backend is not None:
        return getattr(backend, "backend_name", "wayland-data-control")
    session = inject_portal._remote
    if session is not None and session.ready.is_set() and getattr(session, "clipboard_enabled", True):
        return "portal"
    return "unavailable"


def stop_fallback() -> None:
    """Stop any active unsandboxed Wayland data-control fallback backend cleanly."""
    global _fallback
    with _fallback_lock:
        backend = _fallback
        _fallback = None
    if backend is not None:
        try:
            backend.stop()
        except Exception:
            LOGGER.exception("Could not stop the Wayland clipboard fallback")


def _start_unsandboxed_fallback():
    for factory in (_data_control_factory, _wl_clipboard_factory):
        if factory is None:
            continue
        backend = None
        try:
            backend = factory()
            backend.start()
            return backend
        except Exception as exc:
            LOGGER.info("Wayland clipboard fallback %s unavailable: %s",
                        getattr(factory, "__name__", repr(factory)), exc)
            if backend is not None:
                try:
                    backend.stop()
                except Exception:
                    pass
    return None


def on_portal_clipboard_state(enabled: bool, *, environ=None) -> str:
    """React to RemoteDesktop portal clipboard availability.

    When the desktop portal declines or omits `org.freedesktop.portal.Clipboard` (such as Pop!_OS
    24.04 COSMIC), activate the unsandboxed Wayland data-control fallback when running outside
    Flatpak, or surface an explicit Readiness diagnostic recommending the native `.deb` package
    when running inside Flatpak."""
    global _fallback
    import platform_parts

    if enabled:
        stop_fallback()
        platform_parts.report_readiness_diagnostic("clipboard", None)
        return "portal"

    stop_fallback()
    if platform_parts.is_flatpak_sandbox(environ):
        diagnostic = platform_parts.wayland_clipboard_diagnostic(False, sandboxed=True, environ=environ)
        platform_parts.report_readiness_diagnostic("clipboard", diagnostic)
        if diagnostic is not None:
            LOGGER.warning("%s", diagnostic.detail)
        return "flatpak_blocked"

    backend = _start_unsandboxed_fallback()
    if backend is not None:
        with _fallback_lock:
            _fallback = backend
        platform_parts.report_readiness_diagnostic("clipboard", None)
        name = getattr(backend, "backend_name", "wayland-data-control")
        LOGGER.info("Portal clipboard unavailable; using unsandboxed Wayland fallback (%s)", name)
        return name

    diagnostic = platform_parts.wayland_clipboard_diagnostic(
        False, sandboxed=False, data_control_available=False, environ=environ,
    )
    platform_parts.report_readiness_diagnostic("clipboard", diagnostic)
    if diagnostic is not None:
        LOGGER.warning("%s", diagnostic.detail)
    return "unavailable"


def _read_fd(fd: int, timeout: float = TIMEOUT_SECONDS, maximum: int = MAX_REPRESENTATION_BYTES, *, strict=False) -> Optional[bytes]:
    """All an app writes into `fd` until it closes it, within `timeout`; None if it did not finish."""
    chunks = []
    size = 0
    deadline = time.monotonic() + timeout
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                LOGGER.warning("The app holding the clipboard did not hand it over in time")
                if strict:
                    raise OSError("the clipboard transfer timed out")
                return None
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                return b"".join(chunks)
            size += len(chunk)
            if size > min(MAX_BYTES, maximum):
                LOGGER.warning("The clipboard is larger than Beamer sends; leaving it")
                if strict:
                    raise OverflowError("Clipboard exceeds the size limit")
                return None
            chunks.append(chunk)
    finally:
        os.close(fd)


def _read(mime: str, changes=None, maximum=MAX_REPRESENTATION_BYTES) -> Optional[bytes]:
    backend = _active_fallback()
    if backend is not None:
        reader = getattr(backend, "read_selection", None)
        if reader is not None:
            return reader(mime, changes, maximum)

        def open_fallback(session):
            if changes is not None and (session.changes != changes or session.ours):
                return None
            return session.open_selection(mime)

        fd = backend.ask(open_fallback, discard=os.close)
        if fd is None:
            raise OSError("the clipboard transfer could not be opened")
        return _read_fd(fd, TIMEOUT_SECONDS, maximum, strict=True)

    def open_selection(session):
        if changes is not None and (session.changes != changes or session.ours):
            return None
        return session.open_selection(mime)
    fd = inject_portal.remote().ask(open_selection, discard=os.close)
    if fd is None:
        raise OSError("the clipboard transfer could not be opened")
    return _read_fd(fd, TIMEOUT_SECONDS, maximum, strict=True)


def _offered() -> Optional[Tuple[list, bool, int]]:
    backend = _active_fallback()
    if backend is not None:
        return backend.ask(lambda session: (list(session.offered), session.ours, session.changes), default=None)

    def read_offer(session):
        if not getattr(session, "clipboard_enabled", True):
            return None
        return (list(session.offered), session.ours, session.changes)

    return inject_portal.remote().ask(read_offer, default=None)


def _contents(offered: list) -> Tuple[Optional[str], Optional[bytes]]:
    if privacy_reason(offered):
        return None, None
    text = png = None
    failed = False
    mime = next((m for m in TEXT_MIMES if m in offered), None)
    if mime is not None:
        try:
            data = _read(mime)
            if data:
                text = data.decode("utf-8", "replace").replace("\r\n", "\n")
        except Exception:
            failed = True
            LOGGER.exception("Could not read the clipboard text")
    if PNG_MIME in offered:
        try:
            png = _read(PNG_MIME) or None
        except Exception:
            failed = True
            LOGGER.exception("Could not read the clipboard image")
    if failed and text is None and png is None:
        raise OSError("the clipboard provider could not be read")
    return text or None, png


def _empty_bundle(reason=""):
    return {"representations": {}, "files": [], "blocked": bool(reason), "reason": reason}


def legacy_bundle(bundle):
    from clipboard_x11 import legacy_bundle as qt_legacy_bundle
    return qt_legacy_bundle(bundle)


def get_bundle(exclusions=(), *, strict=False):
    """The portal or Wayland data-control backend exposes MIME types and ownership by this
    session, never the source app's identity. App exclusions cannot be resolved on Wayland;
    privacy markers are enforced before any content is read. Files are local references for the
    separate consented transfer flow."""
    try:
        offered_state = _offered()
        if offered_state is None:
            if strict:
                raise OSError("the portal clipboard is unavailable")
            return _empty_bundle()
        offered, ours, changes = offered_state
        if ours:
            return _empty_bundle()
        # Presence is deliberately conservative, including an unreadable password-manager hint.
        reason = privacy_reason(offered, exclusions=exclusions)
        if reason:
            return _empty_bundle(reason)
        has_file_urls = "text/uri-list" in offered
        representations = {}
        total = 0
        for name in (() if has_file_urls else SUPPORTED_REPRESENTATIONS):
            aliases = TEXT_MIMES if name == "text/plain" else (("text/rtf", "application/rtf") if name == "text/rtf" else (name,))
            source = next((alias for alias in aliases if alias in offered), None)
            if source is None:
                continue
            payload = _read(source, changes, min(MAX_REPRESENTATION_BYTES, MAX_BUNDLE_BYTES - total))
            if payload is None:
                return _empty_bundle(N_("Clipboard changed or could not be read safely"))
            if name == "text/plain":
                payload = payload.decode("utf-8", "replace").replace("\r\n", "\n").encode("utf-8")
            representations[name] = payload
            total += len(payload)
        files = []
        if has_file_urls:
            data = _read("text/uri-list", changes)
            if data is None:
                return _empty_bundle(N_("Clipboard changed or could not be read safely"))
            files = local_files_from_uri_list(data)
        after_state = _offered()
        if after_state is None:
            return _empty_bundle(N_("Clipboard changed while reading"))
        after, ours_after, changes_after = after_state
        if ours_after or changes_after != changes or after != offered:
            return _empty_bundle(N_("Clipboard changed while reading"))
        return normalise_bundle({"representations": representations, "files": files})
    except OverflowError:
        return _empty_bundle(N_("Clipboard exceeds the size limit"))
    except Exception:
        if strict:
            raise OSError("the portal clipboard could not be read")
        LOGGER.warning("Could not read the clipboard bundle")
        return _empty_bundle()


def read_bundle(exclusions=()):
    return get_bundle(exclusions, strict=True)


def set_bundle(bundle):
    return _publish_bundle(bundle)


def set_bundle_if_unchanged(bundle, expected_stamp, allowed=lambda: True):
    return _publish_bundle(bundle, expected_stamp, allowed)


def _publish_bundle(bundle, expected_stamp=_ANY_STAMP, allowed=lambda: True):
    global _synced
    try:
        bundle = normalise_bundle(bundle)
        if bundle.get("blocked") or not bundle["representations"]:
            return False
        offer = dict(bundle["representations"])
        if "text/plain" in offer:
            data = offer["text/plain"].replace(b"\r\n", b"\n")
            offer.update({name: data for name in ("text/plain", "text/plain;charset=utf-8", "UTF8_STRING")})

        def publish(session):
            if (expected_stamp is not _ANY_STAMP and session.stamp != expected_stamp) or not allowed():
                return False, session.changes
            return session.set_selection(offer), session.changes

        backend = _active_fallback()
        if backend is not None:
            result = backend.ask(publish, default=(False, None))
        else:
            result = inject_portal.remote().ask(publish, default=(False, None))
        written, changes = result
        if written:
            _synced = changes
        return bool(written)
    except Exception:
        LOGGER.warning("Could not set the clipboard bundle")
        return False


def get_contents() -> Tuple[Optional[str], Optional[bytes]]:
    """(text, png) another app has on the clipboard, either None when absent; both None when it
    is Beamer's own, or the clipboard cannot be reached. Never raises."""
    try:
        for _ in range(3):
            before = _offered()
            bundle = get_bundle()
            if _offered() != before:
                continue
            representations = bundle["representations"]
            text = representations.get("text/plain")
            return (text.decode("utf-8") or None) if text is not None else None, representations.get(PNG_MIME)
        return None, None
    except Exception:
        LOGGER.exception("Could not read the clipboard")
        return None, None


def read_contents() -> Tuple[Optional[str], Optional[bytes]]:
    """Like get_contents, but raise OSError if the portal or transfer is unavailable."""
    offered = _offered()
    if offered is None:
        raise OSError("the portal clipboard is unavailable")
    formats, ours, _changes = offered
    return (None, None) if ours else _contents(formats)


def changed_contents() -> Tuple[Optional[str], Optional[bytes]]:
    """get_contents(), or (None, None) when no other app has copied since the clipboard was last
    sent or written. Either way it counts as sent from here on."""
    global _synced
    try:
        offered_state = _offered()
        if offered_state is None:
            return None, None
        offered, ours, changes = offered_state
        if ours or changes == _synced:
            return None, None
        text, png = get_contents()
        if text is not None or png is not None:
            _synced = changes
        return text, png
    except Exception:
        LOGGER.exception("Could not read the clipboard")
        return None, None


def change_stamp() -> Optional[int]:
    """A number that moves whenever the clipboard changes, Beamer's own writes included, or None
    while the session is not up. Read without waiting: the sender asks under its lock."""
    backend = _active_fallback()
    if backend is not None:
        return backend.stamp
    session = inject_portal._remote
    if session is None or not session.ready.is_set() or not getattr(session, "clipboard_enabled", True):
        return None
    return session.stamp


def write_stamp() -> Optional[int]:
    """The generation Beamer wrote, unaffected by a newer app's clipboard change."""
    backend = _active_fallback()
    if backend is not None:
        return backend.clipboard_write_stamp
    session = inject_portal._remote
    if session is None or not session.ready.is_set() or not getattr(session, "clipboard_enabled", True):
        return None
    return session.clipboard_write_stamp


def forget_sync() -> None:
    global _synced
    _synced = None


def set_contents(text: Optional[str], png: Optional[bytes]) -> bool:
    """Offer `text` and/or `png` as this machine's clipboard. False when there is nothing to set or
    the clipboard cannot be reached. Never raises, and never waits for the session to start: the
    link's reader calls this, and a consent dialog holding the session up would stop it reading
    (and acknowledging) input for as long as the sender tolerates."""
    global _synced
    offer = {}
    if text is not None:
        data = text.replace("\r\n", "\n").encode("utf-8")
        offer.update({"text/plain;charset=utf-8": data, "text/plain": data, "UTF8_STRING": data})
    if png is not None:
        offer[PNG_MIME] = png
    if not offer:
        return False

    backend = _active_fallback()
    if backend is not None:
        try:
            written, changes = backend.ask(
                lambda session: (session.set_selection(offer), session.changes),
                default=(False, None),
                timeout=SET_SECONDS,
            )
        except Exception:
            LOGGER.exception("Could not set the clipboard")
            return False
        if written:
            _synced = changes
        return bool(written)

    session = inject_portal._remote
    if session is None or not session.ready.is_set() or not getattr(session, "clipboard_enabled", True):
        return False
    try:
        def publish(session):
            return session.set_selection(offer), session.changes

        written, changes = inject_portal.remote().ask(publish, default=(False, None), timeout=SET_SECONDS)
    except Exception:
        LOGGER.exception("Could not set the clipboard")
        return False
    if written:
        _synced = changes
    return written
