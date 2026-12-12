"""Opt-in, read-only desktop context; unavailable native sources return None."""

import asyncio
import ctypes
import math
import ntpath
import sys
import threading
import time
from concurrent.futures import Future, TimeoutError


_READ_SECONDS = 0.3


class DesktopContextAdapter:
    def __init__(self):
        self._threads = {}
        self._lock = threading.Lock()

    def snapshot(self, *, include_window_title=False, include_media=False,
                 include_presentation=False, include_notes=False):
        result = dict.fromkeys(("app", "audio", "media", "presentation"))
        reads = {
            "app": (self._foreground, (include_window_title is True,)),
            "audio": (self._audio, ()),
        }
        if include_media is True:
            reads["media"] = (self._media, ())
        if include_presentation is True:
            reads["presentation"] = (self._presentation, (include_notes is True,))
        deadline = time.monotonic() + _READ_SECONDS
        pending = {}
        with self._lock:
            for section, (read, args) in reads.items():
                previous = self._threads.get(section)
                if previous is not None and previous.is_alive():
                    continue
                future = Future()
                thread = threading.Thread(target=_collect, args=(future, read, args), daemon=True)
                self._threads[section] = thread
                pending[section] = future
                thread.start()
        for section, future in pending.items():
            try:
                result[section] = future.result(timeout=max(0, deadline - time.monotonic()))
            except TimeoutError:
                # A hung COM server must neither hold the caller nor start another read.
                future.cancel()
        return result

    @staticmethod
    def _foreground(include_title):
        return _read_foreground(include_title)

    @staticmethod
    def _audio():
        return _with_com(_read_audio)

    @staticmethod
    def _media():
        return _read_media()

    @staticmethod
    def _presentation(include_notes):
        return _with_com(_read_presentation, include_notes)


def _collect(future, read, args):
    try:
        value = read(*args)
    except Exception:
        value = None
    if future.set_running_or_notify_cancel():
        future.set_result(value)


def _text(value, maximum=512):
    return value[:maximum] if isinstance(value, str) else ""


def _win32():
    if sys.platform != "win32":
        raise OSError("Windows desktop context is unavailable")
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user.GetForegroundWindow.restype = ctypes.c_void_p
    user.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    user.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    return user, kernel


def _read_foreground(include_title):
    user, kernel = _win32()
    window = user.GetForegroundWindow()
    if not window:
        return None
    pid = ctypes.c_ulong()
    user.GetWindowThreadProcessId(window, ctypes.byref(pid))
    handle = kernel.OpenProcess(0x1000, False, pid.value)
    if not handle:
        return None
    try:
        length = ctypes.c_ulong(32768)
        path = ctypes.create_unicode_buffer(length.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
            return None
        name = ntpath.basename(path.value)
        if not name:
            return None
        result = {"id": _text(name.lower(), 256), "name": _text(ntpath.splitext(name)[0], 256)}
        if include_title is True:
            title = ctypes.create_unicode_buffer(513)
            if user.GetWindowTextW(window, title, len(title)):
                result["window_title"] = title.value
        return result
    finally:
        kernel.CloseHandle(handle)


def _with_com(read, *args):
    from comtypes import CoInitialize, CoUninitialize

    CoInitialize()
    try:
        return read(*args)
    finally:
        CoUninitialize()


def _read_audio():
    from pycaw.pycaw import AudioUtilities

    endpoint = AudioUtilities.GetSpeakers().EndpointVolume
    volume = float(endpoint.GetMasterVolumeLevelScalar())
    if not math.isfinite(volume) or not 0 <= volume <= 1:
        return None
    return {"volume": volume, "muted": bool(endpoint.GetMute())}


def _read_media():
    import winrt.windows.foundation  # Registers the async operation projection.
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager

    async def read():
        manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
        return await _media_context(manager)

    async def bounded():
        return await asyncio.wait_for(read(), timeout=0.25)

    return asyncio.run(bounded())


async def _media_context(manager):
    session = manager.get_current_session()
    if session is None:
        return None
    properties = await session.try_get_media_properties_async()
    state = int(session.get_playback_info().playback_status)
    app_id = _text(session.source_app_user_model_id, 256)
    if not app_id:
        return None
    return {"app_id": app_id, "title": _text(properties.title), "artist": _text(properties.artist),
            "state": {4: "playing", 5: "paused"}.get(state, "stopped")}


def _read_presentation(include_notes):
    from comtypes.client import GetActiveObject

    return _powerpoint_context(GetActiveObject("PowerPoint.Application", dynamic=True), include_notes)


def _powerpoint_context(application, include_notes):
    windows = application.SlideShowWindows
    if windows.Count < 1:
        return None
    window = windows.Item(1)
    slide = window.View.Slide
    position = int(slide.SlideIndex)
    total = int(window.Presentation.Slides.Count)
    if not 1 <= position <= total:
        return None
    result = {"app_id": "powerpnt.exe", "slide": position, "total": total}
    if include_notes is True:
        try:
            # NotesPage can create a notes page if one does not yet exist.
            if slide.HasNotesPage:
                placeholders = slide.NotesPage.Shapes.Placeholders
                for index in range(1, min(int(placeholders.Count), 64) + 1):
                    shape = placeholders.Item(index)
                    if shape.PlaceholderFormat.Type == 2 and shape.HasTextFrame:
                        result["notes"] = _text(shape.TextFrame.TextRange.Text, 4096)
                        break
        except Exception:
            pass
    return result
