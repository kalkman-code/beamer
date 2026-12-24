"""Read-only macOS context. Call snapshot on the context worker, never an input/UI thread.

Apple SDK AEDataModel.h/AppleEvents.h define PID descriptors, non-prompting permission
preflight and kAEDoNotPromptForUserConsent. NSAppleEventDescriptor.h defines bounded
event sends. Application property codes come from each installed app's own sdef.
No private MediaRemote APIs, application launches, mutating scripting commands or content scans.
"""

import ctypes
import functools
from contextlib import ExitStack
import math
from pathlib import Path
import sys
import threading
import time
import xml.etree.ElementTree as ET


def _fourcc(value):
    raw = value.encode("mac_roman")
    if len(raw) != 4:
        raise ValueError("invalid event code")
    return int.from_bytes(raw, "big")


def _text(value, limit=512):
    if not isinstance(value, str):
        raise ValueError("unavailable text")
    return "".join(char for char in value[:limit] if char >= " " or char in "\n\t")


def _section(read):
    try:
        return read()
    except Exception:
        return None


class _Dictionary:
    def __init__(self, raw):
        if len(raw) > 2_000_000:
            raise ValueError("oversized dictionary")
        tree = ET.fromstring(raw)
        standard = "file:///System/Library/ScriptingDefinitions/CocoaStandard.sdef"
        includes = tree.iter("{http://www.w3.org/2001/XInclude}include")
        if any(node.get("href") == standard for node in includes):
            with Path("/System/Library/ScriptingDefinitions/CocoaStandard.sdef").open("rb") as stream:
                data = stream.read(2_000_001)
            if len(data) > 2_000_000:
                raise ValueError("oversized dictionary")
            # iWork extends these classes; never follow arbitrary dictionary include URLs.
            tree.insert(0, ET.fromstring(data))
        self.classes, self.parents, self.properties, self.elements, self.enums = {}, {}, {}, {}, {}
        for node in tree.iter():
            if node.tag not in {"class", "class-extension"}:
                continue
            name = node.get("name") if node.tag == "class" else node.get("extends")
            if node.tag == "class":
                self.classes[name] = node.get("code")
                self.parents[name] = node.get("inherits")
            for prop in node.findall("property"):
                value_type = prop.get("type")
                if value_type is None:
                    child = prop.find("type")
                    value_type = child.get("type") if child is not None else None
                self.properties[(name, prop.get("name"))] = (prop.get("code"), value_type)
            self.elements.setdefault(name, set()).update(e.get("type") for e in node.findall("element"))
        for node in tree.iter("enumerator"):
            self.enums[_fourcc(node.get("code", ""))] = node.get("name")

    def property(self, class_name, name):
        seen = set()
        while class_name and class_name not in seen:
            seen.add(class_name)
            if (class_name, name) in self.properties:
                return self.properties[(class_name, name)]
            class_name = self.parents.get(class_name)
        raise KeyError(name)

    def element(self, class_name, name):
        kinds, kind = set(), name
        while kind and kind not in kinds:
            kinds.add(kind)
            kind = self.parents.get(kind)
        seen = set()
        while class_name and class_name not in seen:
            seen.add(class_name)
            if kinds.intersection(self.elements.get(class_name, ())):
                return self.classes[name]
            class_name = self.parents.get(class_name)
        raise KeyError(name)


class _ScriptSession:
    def __init__(self, pid, dictionary, deadline):
        from Foundation import NSAppleEventDescriptor

        self.descriptor = NSAppleEventDescriptor
        self.dictionary = dictionary
        self.target = self.descriptor.descriptorWithProcessIdentifier_(pid)
        self.deadline = deadline

    def _specifier(self, want, form, selector, container):
        desc = self.descriptor
        record = desc.recordDescriptor()
        for key, value in (("want", desc.descriptorWithTypeCode_(_fourcc(want))),
                           ("form", desc.descriptorWithEnumCode_(_fourcc(form))),
                           ("seld", selector), ("from", container)):
            record.setDescriptor_forKeyword_(value, _fourcc(key))
        result = record.coerceToDescriptorType_(_fourcc("obj "))
        if result is None:
            raise ValueError("unavailable specifier")
        return result

    def _path(self, path):
        desc = self.descriptor
        container, class_name = desc.nullDescriptor(), "application"
        for name in path:
            if name.startswith("#"):
                element, separator, number = name[1:].partition(":")
                index = int(number) if separator else 1
                if not 1 <= index <= 32:
                    raise ValueError("unsupported element index")
                code = self.dictionary.element(class_name, element)
                container = self._specifier(code, "indx", desc.descriptorWithInt32_(index), container)
                class_name = element
            else:
                code, class_name = self.dictionary.property(class_name, name)
                container = self._specifier("prop", "prop", desc.descriptorWithTypeCode_(_fourcc(code)), container)
        return container, class_name

    def _event(self, event_id, direct):
        event = self.descriptor.appleEventWithEventClass_eventID_targetDescriptor_returnID_transactionID_(
            _fourcc("core"), _fourcc(event_id), self.target, -1, 0)
        event.setParamDescriptor_forKeyword_(direct, _fourcc("----"))
        return event

    def _send(self, event):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("context deadline")
        # PID targets cannot relaunch an app that exits between preflight and the send.
        reply, error = event.sendEventWithOptions_timeout_error_(
            3 | 0x10 | 0x1000 | 0x00020000, min(.25, remaining), None)
        if reply is None or error is not None:
            raise RuntimeError("context unavailable")
        failure = reply.paramDescriptorForKeyword_(_fourcc("errn"))
        if failure is not None and failure.int32Value() != 0:
            raise RuntimeError("context unavailable")
        value = reply.paramDescriptorForKeyword_(_fourcc("----"))
        if value is None:
            raise ValueError("missing value")
        return value

    def read(self, *path):
        specifier, _ = self._path(path)
        value = self._send(self._event("getd", specifier))
        kind = value.descriptorType()
        if kind == _fourcc("enum"):
            return self.dictionary.enums.get(value.enumCodeValue())
        if kind in {_fourcc("bool"), _fourcc("true"), _fourcc("fals")}:
            return bool(value.booleanValue())
        if kind in {_fourcc("long"), _fourcc("shor"), _fourcc("magn")}:
            return int(value.int32Value())
        if kind in {_fourcc("utxt"), _fourcc("utf8"), _fourcc("TEXT"), _fourcc("STXT")}:
            return value.stringValue()
        raise ValueError("unsupported context type")

    def count(self, path, element):
        specifier, class_name = self._path(path)
        code = self.dictionary.element(class_name, element)
        event = self._event("cnte", specifier)
        event.setParamDescriptor_forKeyword_(self.descriptor.descriptorWithTypeCode_(_fourcc(code)), _fourcc("kocl"))
        return int(self._send(event).int32Value())


class _AEDesc(ctypes.Structure):
    _pack_ = 2
    _fields_ = [("descriptorType", ctypes.c_uint32), ("dataHandle", ctypes.c_void_p)]


class _AudioAddress(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


@functools.lru_cache(maxsize=1)
def _audio_reader():
    library = ctypes.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")
    read = library.AudioObjectGetPropertyData
    read.argtypes = [ctypes.c_uint32, ctypes.POINTER(_AudioAddress), ctypes.c_uint32, ctypes.c_void_p,
                     ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    read.restype = ctypes.c_int32
    return read


def _audio_property(device, selector, scope, kind):
    value, size = kind(), ctypes.c_uint32(ctypes.sizeof(kind))
    address = _AudioAddress(_fourcc(selector), _fourcc(scope), 0)
    status = _audio_reader()(device, ctypes.byref(address), 0, None, ctypes.byref(size), ctypes.byref(value))
    return value.value if status == 0 and size.value == ctypes.sizeof(kind) else None


class _MacNative:
    deadline = 0

    def pool(self):
        import objc

        return objc.autorelease_pool()

    def frontmost(self):
        from AppKit import NSWorkspace

        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        return {"id": app.bundleIdentifier(), "name": app.localizedName(), "pid": app.processIdentifier()}

    def window_title(self, pid):
        import ApplicationServices as AX

        from macos_compat import ax_copy_attribute_value, native_dictionary

        if not AX.AXIsProcessTrustedWithOptions(native_dictionary({AX.kAXTrustedCheckOptionPrompt: False})):
            return None
        app = AX.AXUIElementCreateApplication(pid)
        if AX.AXUIElementSetMessagingTimeout(app, .25) != 0:
            return None
        error, window = ax_copy_attribute_value(app, "AXFocusedWindow")
        if error or window is None:
            return None
        if AX.AXUIElementSetMessagingTimeout(window, .25) != 0:
            return None
        error, title = ax_copy_attribute_value(window, "AXTitle")
        return title if not error else None

    def audio(self):
        device = _audio_property(1, "dOut", "glob", ctypes.c_uint32)
        if not device:
            return None
        volume = _audio_property(device, "vmvc", "outp", ctypes.c_float)
        muted = _audio_property(device, "mute", "outp", ctypes.c_uint32)
        if volume is None or muted is None:
            return None
        return {"volume": round(volume, 2), "muted": bool(muted)}

    def _running(self, app_id):
        from AppKit import NSRunningApplication

        apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(app_id)
        return next((app for app in apps if not app.isTerminated()), None)

    def _allowed(self, pid, *, ask=False):
        ae = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
        ae.AECreateDesc.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_long, ctypes.POINTER(_AEDesc)]
        ae.AECreateDesc.restype = ctypes.c_int16
        ae.AEDisposeDesc.argtypes = [ctypes.POINTER(_AEDesc)]
        ae.AEDisposeDesc.restype = ctypes.c_int16
        ae.AEDeterminePermissionToAutomateTarget.argtypes = [
            ctypes.POINTER(_AEDesc), ctypes.c_uint32, ctypes.c_uint32, ctypes.c_bool]
        ae.AEDeterminePermissionToAutomateTarget.restype = ctypes.c_int32
        target, process = _AEDesc(), ctypes.c_int32(pid)
        if ae.AECreateDesc(_fourcc("kpid"), ctypes.byref(process), ctypes.sizeof(process), ctypes.byref(target)) != 0:
            return False
        try:
            return ae.AEDeterminePermissionToAutomateTarget(
                ctypes.byref(target), _fourcc("core"), _fourcc("getd"), ask is True) == 0
        finally:
            ae.AEDisposeDesc(ctypes.byref(target))

    def request_access(self, app_id):
        if app_id not in _MEDIA_APP_IDS and app_id not in _PRESENTATION_APP_IDS:
            return None
        app = self._running(app_id)
        if app is None:
            return None
        return "granted" if self._allowed(app.processIdentifier(), ask=True) else "denied"

    def script(self, app_id):
        app = self._running(app_id)
        if app is None or not self._allowed(app.processIdentifier()):
            return None
        from Foundation import NSBundle

        bundle = NSBundle.bundleWithURL_(app.bundleURL())
        name = bundle.objectForInfoDictionaryKey_("OSAScriptingDefinition")
        if not isinstance(name, str) or Path(name).name != name or not name.endswith(".sdef"):
            return None
        path = Path(bundle.resourcePath()) / name
        with path.open("rb") as stream:
            dictionary = _Dictionary(stream.read(2_000_001))
        return _ScriptSession(app.processIdentifier(), dictionary, self.deadline)


class _MusicAdapter:
    app_id = "com.apple.Music"

    def snapshot(self, native):
        script = native.script(self.app_id)
        if script is None:
            return None
        state = script.read("player state")
        if state not in {"playing", "paused", "stopped"}:
            return None
        title = artist = ""
        if state != "stopped":
            title = _text(script.read("current track", "name"))
            artist = _text(script.read("current track", "artist"))
        return {"app_id": self.app_id, "title": title, "artist": artist, "state": state}


class _SpotifyAdapter(_MusicAdapter):
    app_id = "com.spotify.client"


def _presentation(app_id, slide, total):
    if type(slide) is not int or type(total) is not int or not 1 <= slide <= total <= 100_000:
        return None
    return {"app_id": app_id, "slide": slide, "total": total}


class _KeynoteAdapter:
    app_id = "com.apple.iWork.Keynote"

    def snapshot(self, native, include_notes):
        script = native.script(self.app_id)
        if script is None or script.read("playing") is not True:
            return None
        path = ("#document", "current slide")
        result = _presentation(self.app_id, script.read(*path, "slide number"), script.count(("#document",), "slide"))
        if result is not None and include_notes:
            notes = _section(lambda: _text(script.read(*path, "presenter notes"), 2048))
            if notes is not None:
                result["notes"] = notes
        return result


class _PowerPointAdapter:
    app_id = "com.microsoft.Powerpoint"

    def snapshot(self, native, include_notes):
        script = native.script(self.app_id)
        if script is None:
            return None
        # Resolving a slideshow view fails when there is no active show; never fall back to an editor selection.
        path = ("active presentation", "slide show window", "slide show view", "slide", "slide index")
        result = _presentation(self.app_id, script.read(*path), script.count(("active presentation",), "slide"))
        if result is not None and include_notes:
            # Microsoft's SlideRange reference identifies notes placeholder 2 as the notes body.
            notes_path = (*path[:-1], "notes page", "#place holder:2", "text frame", "text range", "content")
            notes = _section(lambda: _text(script.read(*notes_path), 2048))
            if notes is not None:
                result["notes"] = notes
        return result


_MEDIA_APP_IDS = (_MusicAdapter.app_id, _SpotifyAdapter.app_id)
_PRESENTATION_APP_IDS = (_KeynoteAdapter.app_id, _PowerPointAdapter.app_id)


class DesktopContextAdapter:
    def __init__(self, *, native=None):
        self.native = native if native is not None else _MacNative()
        self._lock = threading.Lock()

    def request_access(self, *, include_media=False, include_presentation=False):
        """Explicit user action only: may show macOS consent for running supported apps."""
        if sys.platform != "darwin":
            return {}
        app_ids = []
        if include_media is True:
            app_ids.extend(_MEDIA_APP_IDS)
        if include_presentation is True:
            app_ids.extend(_PRESENTATION_APP_IDS)
        result = {}
        with ExitStack() as stack:
            if app_ids and isinstance(self.native, _MacNative):
                _section(lambda: stack.enter_context(self.native.pool()))
            for app_id in app_ids:
                try:
                    status = self.native.request_access(app_id)
                except Exception:
                    status = "unavailable"
                if status is not None:
                    result[app_id] = status if status in {"granted", "denied"} else "unavailable"
        return result

    def snapshot(self, *, include_window_title=False, include_media=False,
                 include_presentation=False, include_notes=False):
        result = dict.fromkeys(("app", "audio", "media", "presentation"))
        if sys.platform != "darwin" or threading.current_thread() is threading.main_thread():
            return result
        if not self._lock.acquire(blocking=False):
            return result
        stack = ExitStack()
        try:
            if isinstance(self.native, _MacNative):
                _section(lambda: stack.enter_context(self.native.pool()))
            self.native.deadline = time.monotonic() + 2
            app = _section(self.native.frontmost)
            if isinstance(app, dict):
                result["app"] = _section(lambda: {"id": _text(app["id"], 256), "name": _text(app["name"], 256)})
                if result["app"] is not None and include_window_title is True:
                    title = _section(lambda: _text(self.native.window_title(app["pid"])))
                    if title is not None:
                        result["app"]["window_title"] = title
            audio = _section(self.native.audio)
            if isinstance(audio, dict):
                volume, muted = audio.get("volume"), audio.get("muted")
                if (type(volume) in {int, float} and math.isfinite(volume) and 0 <= volume <= 1
                        and type(muted) is bool):
                    result["audio"] = {"volume": float(volume), "muted": muted}
            if include_media is True:
                for adapter in (_MusicAdapter(), _SpotifyAdapter()):
                    media = _section(lambda: adapter.snapshot(self.native))
                    if media is not None:
                        if result["media"] is None or media["state"] == "playing":
                            result["media"] = media
                        if media["state"] == "playing":
                            break
            if include_presentation is True:
                adapters = [_KeynoteAdapter(), _PowerPointAdapter()]
                adapters.sort(key=lambda adapter: adapter.app_id != (result["app"] or {}).get("id"))
                for adapter in adapters:
                    presentation = _section(lambda: adapter.snapshot(self.native, include_notes is True))
                    if presentation is not None:
                        result["presentation"] = presentation
                        break
            return result
        finally:
            try:
                stack.close()
            finally:
                self._lock.release()
