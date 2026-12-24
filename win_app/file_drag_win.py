"""Windows native edge targets and virtual-file OLE drag sources.

Qt owns the source IDropTarget; OLE destination drags run in a dedicated STA so Explorer waiting
for a promise cannot block Beamer's consent controls or its input receiver.
"""
import logging
import ctypes
import ctypes.wintypes
from datetime import datetime, timezone
from pathlib import Path
import struct
import threading
import time
import queue

import pythoncom
import pywintypes
import win32clipboard
from win32com.server.exception import COMException
from win32com.server.util import NewEnum, wrap
from win32com.shell import shellcon
from PySide6.QtCore import QEvent, QObject, QTimer, Qt, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QWidget

from core.file_drag import FileDrag
from core import protocol
from core.drop_helper_protocol import notice_message, paths_message
from file_drag_selection import windows_drag_paths
from core.i18n import tr
import input_injector
import theme

LOGGER = logging.getLogger("Beamer")
DESCRIPTOR = win32clipboard.RegisterClipboardFormat("FileGroupDescriptorW")
CONTENTS = win32clipboard.RegisterClipboardFormat("FileContents")
IN_DRAG_LOOP = win32clipboard.RegisterClipboardFormat(shellcon.CFSTR_INDRAGLOOP)
IDLE_TICK_MS = 150
# How long a carry home waits for Explorer's drag to reach the probe under the pointer.
PROBE_MS = 600
# A target that took the drop and neither returned nor read in this long is hung; the drag ends
# without it so a later drag can start. Explorer reads inside Drop, so a read disarms this.
DROP_HANG_S = 10
# Explorer takes the drop, reads the descriptor, then waits for a button release on its own
# thread before it reads the contents; the forwarded release went to OLE's capture instead. Live, it
# read only after the next click's release (13:15:03, 14:11:35). A lone release this long after an
# unread drop ends that wait; it presses nothing, so it clicks nothing.
DROP_NUDGE_S = .3
DRAG_EVENTS = (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop)
COPY = 1
DROP = 0x00040100
CANCEL = 0x00040101
DEFAULT_CURSORS = 0x00040102


def descriptors(manifest):
    records = []
    for entry in manifest:
        name = entry["path"].replace("/", "\\").encode("utf-16-le")
        if len(name) > 518:
            raise ValueError("The Windows drag filename exceeds 259 UTF-16 units")
        size = entry.get("size", 0)
        # FILEDESCRIPTORW: flags, CLSID, SIZEL, POINTL, attributes, three FILETIMEs, size, name.
        records.append(struct.pack("<I16s4iI6I2I520s", 0x80000044, bytes(16), 0, 0, 0, 0,
                                   0x10 if entry["kind"] == "dir" else 0x80,
                                   0, 0, 0, 0, 0, 0, size >> 32, size & 0xffffffff, name))
    return struct.pack("<I", len(records)) + b"".join(records)


class PromiseStream:
    _com_interfaces_ = [pythoncom.IID_IStream]
    _public_methods_ = ["Read", "Seek", "Stat", "Clone", "CopyTo", "Write", "SetSize",
                        "Commit", "Revert", "LockRegion", "UnlockRegion"]

    def __init__(self, entry, wait_file, dropped):
        self.entry, self.wait_file, self.dropped = entry, wait_file, dropped
        self.position = 0

    def Read(self, count):
        if count < 0:
            raise ValueError("Invalid stream read length")
        if count == 0:
            return b""
        if min(count, max(0, self.entry["size"] - self.position)) > 16 * 1024 * 1024:
            raise COMException(scode=-2147287010, desc="File promise read is too large")
        # A contents request commits the drop destination; it does not accept the transfer or
        # report copy completion. Otherwise returning home while Explorer waits cancels the drop.
        self.dropped(True)
        try:
            path = self.wait_file(self.entry["path"])
            with open(path, "rb") as stream:
                stream.seek(self.position)
                data = stream.read(min(count, max(0, self.entry["size"] - self.position)))
        except Exception:
            self.dropped(False)
            raise
        self.position += len(data)
        return data

    def Seek(self, offset, origin):
        position = offset + (0 if origin == 0 else self.position if origin == 1 else self.entry["size"] if origin == 2 else -1)
        if origin not in (0, 1, 2) or position < 0:
            raise ValueError("Invalid stream position")
        self.position = position
        return position

    def Stat(self, flags):
        stamp = datetime(1970, 1, 1, tzinfo=timezone.utc)
        return (None if flags & 1 else self.entry["path"], 2, self.entry["size"], stamp, stamp,
                stamp, 0, 0, pythoncom.IID_NULL, 0, 0)

    def Clone(self):
        other = PromiseStream(self.entry, self.wait_file, self.dropped)
        other.position = self.position
        return wrap(other, pythoncom.IID_IStream)

    def CopyTo(self, target, count):
        copied = 0
        while copied < count:
            data = self.Read(min(count - copied, 1024 * 1024))
            if not data:
                break
            written = target.Write(data)
            if written != len(data):
                raise OSError("The drop target could not write the file")
            copied += written
        return copied, copied

    def Write(self, data):
        raise COMException(scode=-2147287035, desc="Read-only file promise")

    def SetSize(self, size):
        return self.Write(b"")

    def Commit(self, flags):
        return None

    def Revert(self):
        return None

    def LockRegion(self, offset, count, flags):
        return None

    def UnlockRegion(self, offset, count, flags):
        return None


class VirtualFiles:
    _com_interfaces_ = [pythoncom.IID_IDataObject]
    _public_methods_ = ["GetData", "GetDataHere", "QueryGetData", "GetCanonicalFormatEtc",
                        "SetData", "EnumFormatEtc", "DAdvise", "DUnadvise", "EnumDAdvise"]

    def __init__(self, manifest, wait_file, dropped, released=None):
        self.manifest, self.wait_file, self.dropped = manifest, wait_file, dropped
        self.released = released or threading.Event()
        self.descriptor = descriptors(manifest)
        self._traced = set()

    def _trace(self, method, cf):
        # Record which calls a target makes and when, so a drop that waits shows where it stopped.
        if (method, cf) not in self._traced:
            self._traced.add((method, cf))
            LOGGER.info("Native file drag Windows target calls %s cf=%s released=%s", method, cf,
                        self.released.is_set())

    def QueryGetData(self, fmt):
        cf, target, aspect, index, medium = fmt
        if (target is None and aspect == pythoncom.DVASPECT_CONTENT and
                ((cf in (DESCRIPTOR, IN_DRAG_LOOP) and index == -1 and medium & pythoncom.TYMED_HGLOBAL)
                 or (cf == CONTENTS and 0 <= index < len(self.manifest)
                     and self.manifest[index]["kind"] == "file" and medium & pythoncom.TYMED_ISTREAM))):
            return 0
        raise COMException(scode=-2147221404, desc="Unsupported file format")

    def GetData(self, fmt):
        self._trace("GetData", fmt[0])
        self.QueryGetData(fmt)
        result = pythoncom.STGMEDIUM()
        if fmt[0] == IN_DRAG_LOOP:
            result.set(pythoncom.TYMED_HGLOBAL, struct.pack("<I", int(not self.released.is_set())))
        elif fmt[0] == DESCRIPTOR:
            result.set(pythoncom.TYMED_HGLOBAL, self.descriptor)
        else:
            stream = PromiseStream(self.manifest[fmt[3]], self.wait_file, self.dropped)
            result.set(pythoncom.TYMED_ISTREAM, wrap(stream, pythoncom.IID_IStream))
        return result

    def EnumFormatEtc(self, direction):
        if direction != pythoncom.DATADIR_GET:
            raise COMException(scode=-2147467263, desc="Read-only file promise")
        formats = [(DESCRIPTOR, None, pythoncom.DVASPECT_CONTENT, -1, pythoncom.TYMED_HGLOBAL)]
        formats.append((IN_DRAG_LOOP, None, pythoncom.DVASPECT_CONTENT, -1, pythoncom.TYMED_HGLOBAL))
        formats.extend((CONTENTS, None, pythoncom.DVASPECT_CONTENT, i, pythoncom.TYMED_ISTREAM)
                       for i, entry in enumerate(self.manifest) if entry["kind"] == "file")
        return NewEnum(formats, iid=pythoncom.IID_IEnumFORMATETC)

    def GetCanonicalFormatEtc(self, fmt):
        return fmt

    def GetDataHere(self, *args):
        raise COMException(scode=-2147467263, desc="Not supported")

    def SetData(self, fmt, medium, release):
        self._trace("SetData", fmt[0])
        # Targets report their effect here: Qt on every Drop, the shell on DragEnter. Refusing
        # makes pywin32 free a medium the caller frees too, corrupting the heap (0xc0000374).
        # Taking it and dropping it is the COM contract when release is set.
        return None

    DAdvise = GetDataHere
    DUnadvise = GetDataHere
    EnumDAdvise = GetDataHere


def _input_state():
    """Record Windows' pointer state for the drag log."""
    user32 = ctypes.windll.user32
    point = ctypes.wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    under = user32.WindowFromPoint(point)
    name = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(under, name, 64)
    return "cursor=(%d,%d) async_left=%s under=%s thread=%d capture=%s" % (
        point.x, point.y, bool(user32.GetAsyncKeyState(0x01) & 0x8000), name.value,
        threading.get_ident(), user32.GetCapture())


WS_POPUP = 0x80000000
SS_NOTIFY = 0x0100
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x8, 0x80, 0x80000, 0x08000000
SW_SHOWNOACTIVATE = 4
LWA_ALPHA = 2
MK_LBUTTON = 0x1


def _user32():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.CreateWindowExW.restype = ctypes.wintypes.HWND
    user32.CreateWindowExW.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.LPCWSTR, ctypes.wintypes.LPCWSTR,
                                       ctypes.wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       ctypes.wintypes.HWND, ctypes.wintypes.HMENU, ctypes.wintypes.HINSTANCE,
                                       ctypes.c_void_p]
    user32.GetForegroundWindow.restype = ctypes.wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [ctypes.wintypes.HWND, ctypes.c_void_p]
    user32.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD
    user32.AttachThreadInput.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.DWORD, ctypes.wintypes.BOOL]
    return user32


def _attach_foreground_input():
    """Joins this thread's input to the foreground thread's, so OLE's capture here receives the
    pointer wherever it goes. Returns the pair to detach, or None."""
    user32 = _user32()
    foreground = user32.GetForegroundWindow()
    theirs = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    ours = ctypes.windll.kernel32.GetCurrentThreadId()
    if not theirs or theirs == ours or not user32.AttachThreadInput(ours, theirs, True):
        return None
    return ours, theirs


def _detach_input(pair):
    _user32().AttachThreadInput(pair[0], pair[1], False)


def _press_window():
    """A near-invisible window of this thread under the pointer, which takes the injected press
    instead of the taskbar or whatever app lies beneath; it never activates."""
    user32 = _user32()
    point = ctypes.wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    hwnd = user32.CreateWindowExW(WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE,
                                  "STATIC", None, WS_POPUP | SS_NOTIFY, point.x - 8, point.y - 8, 16, 16,
                                  None, None, None, None)
    if not hwnd:
        LOGGER.warning("Native file drag Windows press window failed: error %d", ctypes.get_last_error())
        return None
    user32.SetLayeredWindowAttributes(hwnd, 0, 1, LWA_ALPHA)
    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    return hwnd


def _destroy_window(hwnd):
    if hwnd:
        _user32().DestroyWindow(hwnd)


class DropSource:
    _com_interfaces_ = [pythoncom.IID_IDropSource]
    _public_methods_ = ["QueryContinueDrag", "GiveFeedback"]

    def __init__(self, cancelled, released):
        self.cancelled, self.released = cancelled, released
        self.calls, self._last, self._effect = 0, None, None
        self.first_query = self.decided = None

    def QueryContinueDrag(self, escape, key_state):
        if self.first_query is not None and key_state & MK_LBUTTON:
            # The press has landed on the press window, so the window can go.
            first, self.first_query = self.first_query, None
            first()
        result = CANCEL if escape or self.cancelled.is_set() else DROP if self.released.is_set() else 0
        if result and self.decided is not None:
            decided, self.decided = self.decided, None
            decided()
        self.calls += 1
        seen = (bool(escape), key_state, result)
        if seen != self._last:
            self._last = seen
            LOGGER.info("Native file drag Windows QueryContinueDrag #%d: escape=%s key_state=0x%x result=0x%x %s",
                        self.calls, bool(escape), key_state, result, _input_state())
        return result

    def GiveFeedback(self, effect):
        if effect != self._effect:
            self._effect = effect
            LOGGER.info("Native file drag Windows GiveFeedback: effect=0x%x after %d queries", effect, self.calls)
        return DEFAULT_CURSORS


class DragInjector:
    def __init__(self, delegate, adapter):
        self.delegate, self.adapter = delegate, adapter

    def __getattr__(self, name):
        return getattr(self.delegate, name)

    def inject_mouse_button(self, button, down):
        if button == "left" and not down:
            self.adapter.released.set()
        running = self.adapter.native_running.is_set()
        if running:
            LOGGER.info("Native file drag Windows button arrives: %s down=%s %s", button, down, _input_state())
        result = self.delegate.inject_mouse_button(button, down)
        if running:
            LOGGER.info("Native file drag Windows button injected: %s down=%s %s", button, down, _input_state())
        return result

    def keep_drag(self, peer):
        return self.adapter.carry_home(peer)

    def release_all(self):
        # The backstop must not let go of the press a carry home still holds. Under the adapter's
        # lock, so the carry cannot look for the press while it is hidden here and skip its release.
        with self.adapter.keep_lock:
            kept = self.adapter.keeping and "left" in input_injector._buttons_down
            if kept:
                input_injector._buttons_down.discard("left")
            try:
                return self.delegate.release_all()
            finally:
                if kept:
                    input_injector._buttons_down.add("left")


class EdgeTarget(QWidget):
    def __init__(self, adapter):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.adapter = adapter
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowOpacity(.01)
        self.setAcceptDrops(True)

    @theme.qt_override
    def dragEnterEvent(self, event):
        paths = windows_drag_paths(event.mimeData())
        if paths:
            self.adapter.paths = paths
            LOGGER.info("Native file drag source detected on Windows: %d items", len(paths))
            event.setDropAction(Qt.CopyAction)
            event.accept()

    @theme.qt_override
    def dragMoveEvent(self, event):
        if self.adapter.paths:
            event.setDropAction(Qt.CopyAction)
            event.accept()

    @theme.qt_override
    def dragLeaveEvent(self, event):
        if not self.adapter.handing_off:
            if self.adapter.paths:
                LOGGER.info("Native file drag left the Windows edge before handoff")
            self.adapter.paths = []

    @theme.qt_override
    def dropEvent(self, event):
        self.adapter.paths = []
        event.ignore()


HELPER_RETRY_MAX_SECONDS = 60


class NativeFileDrag(QObject):
    _closed = False
    handoff = Signal(object)
    home = Signal(object)
    woken = Signal()

    def __init__(self, app):
        super().__init__(app)
        self.app, self.paths, self.targets = app, [], []
        self.handing_off = self.keeping = False
        self.keep_lock = threading.Lock()
        self._probe = None
        self.released = threading.Event()
        self.active_cancel = None
        self.native_running = threading.Event()
        self._run = None
        self._shielded = False
        self.phone_zone = None
        self.drop_helper = None
        self._helper_retry_at = 0
        self._helper_generation = 0
        self._helper_probe = None
        self._start_helper()
        self.service = FileDrag(app.files, app._send_file_to, lambda peer: app._files_peer_caps.get(peer, ()),
                                lambda: app.server.owner, self,
                                source_ready=lambda peer: app.sender._owner.file_drag_ready(peer),
                                source_context=self.drop_helper.source_context if self.drop_helper else None)
        self.handoff.connect(self._handoff)
        self.home.connect(self._carry_home)
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self.tick)
        self.woken.connect(self._resume)
        if self._drag_possible():
            self.timer.start()

    def _drag_possible(self):
        """A drag needs a peer that can take files, a phone zone, or work already in flight."""
        return bool(self.phone_zone is not None or self.handing_off or self.keeping
                    or self.native_running.is_set() or self.service.active()
                    or any(self.service.capable(peer) for peer in list(self.app._files_peer_caps)))

    def wake(self):
        """Start ticking again after something made a drag possible; safe from any thread."""
        self.woken.emit()

    def _resume(self):
        if not self._closed and not self.timer.isActive():
            self.timer.start()

    def capture(self):
        return bool(not self._closed and self.app.sender.input_mode != "keyboard"
                    and self.paths and not self.handing_off
                    and not (self.phone_zone is not None and self.phone_zone.owns_drag))

    def cross(self, peer, edge, offset, display, side):
        if not self.capture() or not self.service.capable(peer):
            return False
        self.handing_off = True
        LOGGER.info("Native file drag Windows handoff requested: %d items", len(self.paths))
        self.handoff.emit((peer, edge, offset, display, side, list(self.paths)))
        return True

    def _handoff(self, args):
        if self._closed or self.app.sender.input_mode == "keyboard":
            self.handing_off = False
            return
        peer, edge, offset, display, side, paths = args
        self.paths = []
        self._reset_helper()
        for target in self.targets:
            target.hide()
        input_injector.inject_key("esc", True)
        input_injector.inject_key("esc", False)
        # Escape ends Explorer's OLE loop; the physical left button remains held.
        QTimer.singleShot(30, lambda: self._switch(peer, edge, offset, display, side, paths))

    def _switch(self, peer, edge, offset, display, side, paths):
        try:
            if self._closed or self.app.sender.input_mode == "keyboard":
                return
            if not self.app.sender._desktop_module().button_down("left"):
                LOGGER.info("Native file drag Windows handoff stopped: left button released")
                return
            if not self.app.sender.go(peer, edge, offset, display, side):
                LOGGER.info("Native file drag Windows handoff stopped: input switch refused")
                return
            if self.service.begin(peer, paths):
                with self.app.sender._lock:
                    self.app.sender._owner.continue_file_drag()
        finally:
            self.handing_off = False

    def carry_home(self, peer):
        """Link thread, under the receiver's lock: `peer` took its input home and left its held
        press here. True when this adapter releases it, after taking any file drag under it home."""
        if self._closed or not self.service.capable(peer):
            return False
        with self.keep_lock:
            if (self._closed or self.native_running.is_set() or self.handing_off or self.keeping
                    or hasattr(self, 'drop_helper') and (self.drop_helper is None or self.drop_helper.closed.is_set())):
                return False
            self.keeping = self.handing_off = True
            self.paths = []
        self.home.emit(peer)
        return True

    def _carry_home(self, peer):
        if self._closed:
            return
        # Explorer's drag is still live under the kept press. A target under the pointer reads its
        # files, as the edge targets do for this PC's own mouse; a zero move makes OLE look again.
        point = QCursor.pos()
        # Chosen once: polling may start a helper mid-look, which must not strand the probe shown.
        via_helper = hasattr(self, 'drop_helper')
        if via_helper:
            self._reset_helper()
            self._helper_probe = [point.x() - 8, point.y() - 8, 16, 16]
            self._helper_targets([])
        else:
            if self._probe is None:
                self._probe = EdgeTarget(self)
            self._probe.setGeometry(point.x() - 8, point.y() - 8, 16, 16)
            self._probe.show()
        input_injector.inject_mouse_move(0, 0)
        began = time.monotonic()

        def look():
            if self._closed:
                return
            if via_helper:
                self._poll_helper()
            if not self.paths and time.monotonic() - began < PROBE_MS / 1000:
                input_injector.inject_mouse_move(0, 0)
                QTimer.singleShot(30, look)
                return
            paths = list(self.paths)
            if via_helper:
                self._reset_helper()
                self._helper_targets([])
            else:
                self._probe.hide()
            LOGGER.info("Native file drag Windows carry home: %d items under the kept press", len(paths))
            if paths:
                # Escape ends Explorer's drag, so the release below cannot drop the file here.
                input_injector.inject_key("esc", True)
                input_injector.inject_key("esc", False)
            QTimer.singleShot(30 if paths else 0, lambda: self._let_go_home(peer, paths))
        QTimer.singleShot(30, look)

    def _let_go_home(self, peer, paths):
        if not self.keeping:
            return
        try:
            with self.keep_lock:
                if "left" in input_injector._buttons_down:
                    input_injector.inject_mouse_button("left", False)
        finally:
            self.paths = []
            self.keeping = self.handing_off = False
        if paths and not self._closed:
            self.service.begin(peer, paths, home=True)

    def _reset_helper(self):
        if hasattr(self, '_helper_generation'):
            self._helper_generation += 1
            self._helper_probe = None

    def _poll_helper(self):
        if self._closed:
            return
        helper = getattr(self, 'drop_helper', None)
        if helper is None:
            self._start_helper()
            return
        try:
            if helper.closed.is_set():
                raise OSError(helper.error or 'Drop helper stopped')
            while True:
                message = helper.events.get_nowait()
                if message.get('kind') == 'notice':
                    if notice_message(message, self._helper_generation):
                        self.app.bridge.alert.emit(
                            'Beamer', tr('This selection is too large to drag with Beamer. Select fewer files and try again.'))
                    continue
                # Stale events must not clear a current probe's paths either.
                paths = paths_message(message, self._helper_generation)
                if message['generation'] == self._helper_generation:
                    self.paths = paths
        except queue.Empty:
            pass
        except (OSError, ValueError):
            LOGGER.exception('File drag helper failed; source drag disabled')
            self.paths = []
            if time.monotonic() - getattr(self, '_helper_started_at', 0) >= HELPER_RETRY_MAX_SECONDS:
                self._helper_failures = 0
            helper.close()
            self.drop_helper = None

    def _start_helper(self):
        if getattr(self, 'drop_helper', None) is not None or time.monotonic() < getattr(self, '_helper_retry_at', 0):
            return
        self._helper_failures = min(getattr(self, '_helper_failures', 0) + 1, 7)
        self._helper_started_at = time.monotonic()
        self._helper_retry_at = self._helper_started_at + min(
            HELPER_RETRY_MAX_SECONDS, 2 ** (self._helper_failures - 1))
        try:
            from drop_helper_ipc import DropHelper
            self.drop_helper = DropHelper()
            if hasattr(self, 'service'):
                self.service.source_context = self.drop_helper.source_context
        except (OSError, pywintypes.error, RuntimeError):
            LOGGER.exception('Medium-integrity file drag helper could not start; source drag disabled')
            self.drop_helper = None

    def _helper_targets(self, rectangles):
        active = bool(rectangles or getattr(self, '_helper_probe', None))
        if not active and getattr(self, '_helper_active', False):
            self.paths = []
            self._reset_helper()
        self._helper_active = active
        helper = getattr(self, 'drop_helper', None)
        if helper is not None:
            message = dict(kind='state', generation=self._helper_generation,
                           rects=rectangles, probe=self._helper_probe)
            # The tick repeats the same state while idle; resending it wakes the helper pipe for nothing.
            if getattr(self, '_helper_sent', None) == (helper, message):
                return
            try:
                helper.state(message)
                self._helper_sent = (helper, message)
            except OSError:
                self._helper_sent = None
                self._poll_helper()

    @theme.qt_override
    def eventFilter(self, watched, event):
        # Our own drag over one of Beamer's Qt drop targets deadlocks the GIL. The main
        # thread holds it in dragEnterEvent while mimeData() calls into this drag's data object,
        # whose Python lives on the drag STA and needs the GIL to answer. Refuse before any
        # handler can read the data.
        if event.type() in DRAG_EVENTS and self.native_running.is_set():
            event.ignore()
            return True
        return False

    def _shield(self, on):
        app = QApplication.instance()
        if app is not None and on != self._shielded:
            self._shielded = on
            (app.installEventFilter if on else app.removeEventFilter)(self)

    def _watch_hang(self, now=None):
        run = self._run
        # Only once OLE itself decided the drop: a target still blocking in DragEnter or DragOver
        # leaves OLE free to reach Beamer's own targets after this drag stopped shielding them.
        if run is None or run["read"] or not run["decided"] or not self.native_running.is_set():
            return
        now = time.monotonic() if now is None else now
        run["released_at"] = run["released_at"] or now
        if now - run["released_at"] > DROP_HANG_S:
            LOGGER.warning("Native file drag Windows drop target neither returned nor read %d s after the "
                           "drop; ending the drag without it", DROP_HANG_S)
            run["abandoned"], self._run = True, None
            self.native_running.clear()
            run["ended"](False)

    def tick(self):
        if self._closed:
            return
        self._poll_helper()
        self.service.tick()
        self._wake_cancelled()
        self._watch_hang()
        self._shield(self.native_running.is_set())
        sender = self.app.sender
        button_down = sender._desktop_module().button_down("left")
        phone_armed = self.phone_zone.tick(button_down, QCursor.pos()) if self.phone_zone is not None else False
        if self.phone_zone is not None and self.phone_zone.owns_drag:
            self.paths = []
            self._helper_targets([])
            for target in self.targets:
                target.hide()
            return
        if sender.redirecting or self.native_running.is_set():
            visible = False
        else:
            visible = (sender.input_mode != "keyboard" and not sender.edges_held and not self.handing_off and
                       button_down and not phone_armed and
                       any(self.service.capable(peer) for peer, _ in sender._models))
        # An idle desktop must not wake 33 times a second (the idle-refresh test bounds timers);
        # the fast rate is for a held button, a handoff or a native drag in flight.
        busy = visible or self.handing_off or self.native_running.is_set()
        interval = 30 if busy else IDLE_TICK_MS
        if self.timer.interval() != interval:
            self.timer.setInterval(interval)
        if not visible:
            self._helper_targets([])
            for target in self.targets:
                target.hide()
            if not self.handing_off:
                self.paths = []
            if not self._drag_possible():
                # Nothing can start a drag, so waking the main thread six times a second only
                # reads a button nobody may use. `wake` restarts the tick when that changes.
                self.timer.stop()
            return
        screens = QApplication.screens()
        if hasattr(self, 'drop_helper'):
            point = QCursor.pos()
            edges = {model.edge for peer, model in sender._models if self.service.capable(peer)}
            rectangles = []
            for screen in screens:
                r = screen.geometry()
                if not r.adjusted(-3, -3, 3, 3).contains(point):
                    continue
                for edge, rectangle in zip(('left', 'right', 'top', 'bottom'),
                        ([r.left(), r.top(), 2, r.height()], [r.right()-1, r.top(), 2, r.height()],
                         [r.left(), r.top(), r.width(), 2], [r.left(), r.bottom()-1, r.width(), 2])):
                    if edge in edges:
                        rectangles.append(rectangle)
            self._helper_targets(rectangles)
            return
        while len(self.targets) < len(screens) * 4:
            self.targets.append(EdgeTarget(self))
        point = QCursor.pos()
        edges = {model.edge for peer, model in sender._models if self.service.capable(peer)}
        index = 0
        for screen in screens:
            r = screen.geometry()
            for edge, (x, y, w, h) in zip(("left", "right", "top", "bottom"),
                    ((r.left(), r.top(), 2, r.height()), (r.right()-1, r.top(), 2, r.height()),
                     (r.left(), r.top(), r.width(), 2), (r.left(), r.bottom()-1, r.width(), 2))):
                target = self.targets[index]
                target.setGeometry(x, y, w, h)
                target.setVisible(bool(edge in edges and r.adjusted(-3, -3, 3, 3).contains(point)))
                index += 1
        for target in self.targets[index:]:
            target.hide()

    def start(self, ident, manifest, cancelled, started, ended, wait_file):
        self.released = threading.Event()
        self.active_cancel = cancelled
        released = self.released
        current = self._run = dict(released=released, released_at=None, decided=False, read=False, abandoned=False,
                                     ended=ended)
        # Set here, not on the STA, so this tick's shield check already sees the drag.
        self.native_running.set()
        self.wake()
        self._shield(True)

        def run():
            ole_ready = False
            attached, press = [None], None
            pressed = False

            def detach():
                # Explorer reads the promise synchronously inside its drop, which can wait on
                # consent: an attached input queue would stall the foreground thread meanwhile.
                pair, attached[0] = attached[0], None
                if pair:
                    _detach_input(pair)
            try:
                pythoncom.OleInitialize()
                ole_ready = True

                def contents_requested(success):
                    current["read"] = True
                    detach()
                    if not success or released.is_set():
                        ended(success)
                data = wrap(VirtualFiles(manifest, wait_file, contents_requested, released), pythoncom.IID_IDataObject)
                source_object = DropSource(cancelled, released)
                source = wrap(source_object, pythoncom.IID_IDropSource)
                # The Mac's held press never reaches Windows, and a capture on this
                # background thread hears no input. Share the foreground's input queue and press
                # on a window of our own, as the Mac receive side presses on its PromiseView.
                attached[0] = _attach_foreground_input()
                press = _press_window()
                source_object.first_query = lambda: _destroy_window(press)
                # Once the drop or cancel is decided OLE needs no more input: no end path keeps
                # this thread on another thread's input queue, whatever the target does next.
                def decided():
                    current.update(decided=True)
                    # OLE still owns capture inside QueryContinueDrag. Release it while the
                    # queues are joined, before Explorer enters Drop on its own input queue.
                    _user32().ReleaseCapture()
                    detach()
                    if released.is_set() and not cancelled.is_set():
                        threading.Timer(DROP_NUDGE_S, nudge).start()

                def nudge():
                    if (not current["read"] and self._run is current and not cancelled.is_set()
                            and "left" not in input_injector._buttons_down):
                        LOGGER.info("Native file drag Windows drop unread after %.0f ms; releasing for the target",
                                    DROP_NUDGE_S * 1000)
                        input_injector.inject_mouse_button("left", False)
                source_object.decided = decided
                if not released.is_set():
                    input_injector.inject_mouse_button("left", True)
                    pressed = True
                started()
                LOGGER.info("Native file drag Windows DoDragDrop begins: attached=%s %s", attached[0], _input_state())
                began = time.monotonic()
                effect = pythoncom.DoDragDrop(data, source, COPY)
                LOGGER.info("Native file drag Windows DoDragDrop returned: effect=0x%x after %.0f ms, %d queries, "
                            "released=%s cancelled=%s %s", effect, (time.monotonic() - began) * 1000,
                            source_object.calls, released.is_set(), cancelled.is_set(), _input_state())
                ended(bool(effect & COPY) and not cancelled.is_set())
            except Exception:
                LOGGER.exception("Native file drag failed")
                ended(False)
            finally:
                try:
                    _destroy_window(press)
                    detach()
                    if pressed and not current["abandoned"] and "left" in input_injector._buttons_down:
                        # Whatever order the release and the press came in, ours never stays held.
                        input_injector.inject_mouse_button("left", False)
                except Exception:
                    LOGGER.exception("Native file drag cleanup failed")
                finally:
                    if not current["abandoned"]:
                        # An abandoned drag's flag may already belong to a newer drag.
                        self.native_running.clear()
                    if self._run is current:
                        self._run = None
                    if ole_ready:
                        uninitialise = ctypes.OleDLL("ole32").OleUninitialize
                        uninitialise.argtypes = []
                        uninitialise.restype = None
                        uninitialise()
        try:
            threading.Thread(target=run, name="Beamer-file-drag-STA", daemon=True).start()
        except (RuntimeError, OSError):
            self.native_running.clear()
            self._run = self.active_cancel = None
            self._shield(False)
            raise

    def _wake_cancelled(self):
        if self.active_cancel is not None and self.active_cancel.is_set() and self.native_running.is_set():
            # QueryContinueDrag is driven by input. Wake OLE without moving the pointer or
            # sending Escape into whichever application became foreground after the drop.
            input_injector.inject_mouse_move(0, 0)

    def close(self):
        with self.keep_lock:
            self._closed = True
            self.paths = []
        self.service.close()
        self._wake_cancelled()
        self.timer.stop()
        self._shield(False)
        if self.phone_zone is not None:
            self.phone_zone.close()
        if getattr(self, 'drop_helper', None) is not None:
            self.drop_helper.close()
        for target in self.targets + [self._probe] * bool(self._probe):
            target.close()
        if self.keeping:
            self._let_go_home(None, [])
