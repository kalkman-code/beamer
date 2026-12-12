"""Per-request, locally approved ScreenCaptureKit and VideoToolbox source."""

from dataclasses import dataclass
import ctypes
import os
from pathlib import Path
import queue
import sys
import threading
import time

from core import video_contract
from core.i18n import tr


MAX_ACCESS_UNIT = 256 * 1024
SAFETY_POLL_SECONDS = 0.25
NO_FRAME_TIMEOUT_SECONDS = 2.0
PENDING_APPROVAL_TIMEOUT_SECONDS = 30.0
SAFE_OBSERVATION_INTERVAL_NS = 100_000_000
# Production stays disabled until the lead records source safety, profile, and integration qualification.
MAC_SOURCE_QUALIFIED = False
_PROFILES = video_contract.PROFILES


def _valid_viewer_name(value):
    return (isinstance(value, str) and 1 <= len(value) <= 128
            and not any(ord(char) < 32 or ord(char) == 127 for char in value))


def _physical_local_event(event, quartz):
    try:
        native_event = event.CGEvent()
        return (native_event is not None
                and quartz.CGEventGetIntegerValueField(
                    native_event, quartz.kCGEventSourceStateID)
                == quartz.kCGEventSourceStateHIDSystemState
                and quartz.CGEventGetIntegerValueField(
                    native_event, quartz.kCGEventSourceUserData) == 0)
    except Exception:
        return False


@dataclass(eq=False)
class _Approval:
    owner: object
    generation: int
    viewer_name: str
    profile: str
    display_id: int
    used: bool = False
    revoked: bool = False


@dataclass
class _Active:
    approval: _Approval
    on_frame: object
    on_unsafe: object
    on_safe: object = None
    indicator: object = None
    native_handle: object = None
    stopped: threading.Event = None
    unsafe_notified: bool = False
    last_frame_at: float = 0.0
    last_safe_callback_ns: int = 0
    delivery_lock: object = None


class ScreenViewSender:
    """One live view; every approval is process-local, one-use and generation-bound."""

    def __init__(self, *, native=None, consent=None, start_safety_watch=True,
                 clock=time.monotonic):
        self._native = native if native is not None else _MacNative()
        self._consent = consent if consent is not None else _MacConsent(self._main_thread)
        self._start_safety_watch = start_safety_watch is True
        self._clock = clock
        self._lock = threading.RLock()
        self._generation = 0
        self._pending = None
        self._pending_timer = None
        self._approval = None
        self._active = None

    @staticmethod
    def _main_thread(operation):
        import AppKit
        import Foundation

        if Foundation.NSThread.isMainThread():
            return operation()
        finished, result = threading.Event(), []

        def run():
            try:
                result.append((True, operation()))
            except BaseException as error:
                result.append((False, error))
            finally:
                finished.set()

        AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(run)
        if not finished.wait(8):
            raise RuntimeError("main application thread did not respond")
        ok, value = result[0]
        if not ok:
            raise value
        return value

    def available(self):
        if not MAC_SOURCE_QUALIFIED:
            return False
        try:
            return self._native.available() is True
        except Exception:
            return False

    def request_approval(self, viewer_name, profile, on_approved, on_declined):
        if (not _valid_viewer_name(viewer_name) or profile not in _PROFILES
                or not callable(on_approved) or not callable(on_declined)):
            raise ValueError("invalid screen-view approval request")
        with self._lock:
            if self._active is not None or self._pending is not None or self._approval is not None:
                on_declined("busy")
                return
            self._generation += 1
            generation = self._generation
            self._pending = generation
            pending_timer = threading.Timer(
                PENDING_APPROVAL_TIMEOUT_SECONDS, self._decline,
                args=(generation, on_declined, "expired"))
            pending_timer.daemon = True
            self._pending_timer = pending_timer
        pending_timer.start()
        if not self.available():
            self._decline(generation, on_declined, "unavailable")
            return

        def confirmed(allowed):
            if allowed is not True:
                self._decline(generation, on_declined, "declined")
                return
            with self._lock:
                if self._pending != generation or self._generation != generation:
                    return
            try:
                displays = self._native.list_displays()
                selected = self._consent.choose_display(
                    displays, request_id=generation,
                    is_current=lambda: self._request_is_current(generation))
                ids = {display_id for display_id, _name in displays}
                if type(selected) is not int or selected not in ids:
                    self._decline(generation, on_declined, "display-unavailable")
                    return
                if not self._native.safe(selected):
                    self._decline(generation, on_declined, "source-unsafe")
                    return
            except Exception:
                self._decline(generation, on_declined, "unavailable")
                return
            approval = _Approval(self, generation, viewer_name, profile, selected)
            with self._lock:
                if self._pending != generation or self._generation != generation:
                    approval.revoked = True
                    return
                timer, self._pending_timer = self._pending_timer, None
                self._pending = None
                self._approval = approval
            if timer is not None:
                timer.cancel()

            def deliver_approval():
                with self._lock:
                    if (self._approval is not approval or approval.revoked
                            or approval.generation != self._generation):
                        return
                try:
                    on_approved(approval)
                except Exception:
                    self._approval_callback_failed(approval)

            threading.Thread(target=deliver_approval, name="screen-view-approved",
                             daemon=True).start()

        try:
            self._consent.confirm(
                viewer_name, confirmed, request_id=generation,
                is_current=lambda: self._request_is_current(generation))
        except Exception:
            self._decline(generation, on_declined, "unavailable")

    def _decline(self, generation, callback, reason):
        with self._lock:
            if self._pending != generation or self._generation != generation:
                return
            self._pending = None
            timer, self._pending_timer = self._pending_timer, None
        if timer is not None:
            timer.cancel()
        self._cancel_prompt(generation)
        callback(reason)

    def _request_is_current(self, generation):
        with self._lock:
            return self._pending == generation and self._generation == generation

    def _approval_callback_failed(self, approval):
        with self._lock:
            if approval.generation != self._generation:
                return
            if self._approval is approval:
                self._revoke_locked()
                return
            active = self._active
        if active is None or active.approval is not approval:
            return
        with active.delivery_lock:
            with self._lock:
                if (self._generation != approval.generation
                        or self._active is not active):
                    return
                self._revoke_locked(active)
            self._schedule_cleanup(active)

    def start(self, approval, on_frame, on_unsafe, *, on_safe=None):
        if not callable(on_frame) or not callable(on_unsafe):
            raise ValueError("screen-view callbacks are required")
        if on_safe is not None and not callable(on_safe):
            raise ValueError("screen-view safety callback must be callable")
        with self._lock:
            if (not isinstance(approval, _Approval) or approval.owner is not self
                    or approval is not self._approval or approval.used or approval.revoked
                    or approval.generation != self._generation):
                raise ValueError("screen-view approval is stale or already used")
            approval.used = True
            self._approval = None
            active = _Active(approval, on_frame, on_unsafe, on_safe=on_safe,
                             stopped=threading.Event(),
                             last_frame_at=self._clock(),
                             delivery_lock=threading.RLock())
            self._active = active
        try:
            active.indicator = self._consent.show_indicator(
                approval.viewer_name, lambda: self._unsafe(active, "local-stop"))
            if active.indicator is None:
                self._unsafe(active, "indicator-unavailable")
                raise RuntimeError("visible Stop indicator could not be created")
            with self._lock:
                if self._active is not active:
                    self._consent.hide_indicator(active.indicator)
                    raise RuntimeError("screen-view approval was revoked before capture")
            if not self._native.safe(approval.display_id):
                self._unsafe(active, "source-unsafe")
                raise RuntimeError("selected display is no longer safe")
            width, height, fps, bitrate = _PROFILES[approval.profile]
            display_width, display_height = self._native.display_size(approval.display_id)
            if not display_width or not display_height:
                raise RuntimeError("selected display dimensions are unavailable")
            if display_height > display_width:
                width, height = height, width
            try:
                indicator_visible = self._consent.indicator_is_visible(active.indicator)
            except Exception:
                indicator_visible = False
            if not indicator_visible:
                self._unsafe(active, "indicator-unavailable")
                raise RuntimeError("screen-view Stop indicator is not visible")

            def safe_observation(captured_ns):
                active.last_frame_at = self._clock()
                if (active.on_safe is not None
                        and captured_ns - active.last_safe_callback_ns >= SAFE_OBSERVATION_INTERVAL_NS):
                    active.last_safe_callback_ns = captured_ns
                    try:
                        active.on_safe(captured_ns)
                    except Exception:
                        self._stop_from_native_callback(active, "safety-consumer-error")
                        return False
                return True

            def receive(data, keyframe, captured_ns, safety_observation=True):
                with active.delivery_lock:
                    with self._lock:
                        current = self._active is active and not active.stopped.is_set()
                    if not current:
                        return
                    if not self._native.safe(approval.display_id):
                        self._unsafe(active, "source-unsafe")
                        return
                    if (data == b"" and keyframe is False and type(captured_ns) is int
                            and captured_ns > 0):
                        active.last_frame_at = self._clock()
                        if safety_observation:
                            safe_observation(captured_ns)
                        return
                    if (not isinstance(data, (bytes, bytearray, memoryview))
                            or not 0 < len(data) <= MAX_ACCESS_UNIT
                            or type(keyframe) is not bool or type(captured_ns) is not int
                            or captured_ns <= 0):
                        self._unsafe(active, "invalid-frame")
                        return
                    active.last_frame_at = self._clock()
                    if safety_observation and not safe_observation(captured_ns):
                        return
                    with self._lock:
                        if self._active is not active or active.stopped.is_set():
                            return
                    try:
                        active.on_frame(bytes(data), keyframe, captured_ns)
                    except Exception:
                        self._unsafe(active, "frame-consumer-error")

            def native_unsafe(_code):
                reasons = {1: "session-locked", 2: "display-removed", 3: "permission-revoked"}
                reason = _code if _code in ("session-locked", "display-removed", "permission-revoked") else reasons.get(_code, "capture-failed")
                self._stop_from_native_callback(active, reason)

            active.native_handle = self._native.start(
                approval.display_id, width, height, fps, bitrate, receive, native_unsafe)
            with self._lock:
                still_active = self._active is active and not active.stopped.is_set()
            if not still_active:
                self._native.stop(active.native_handle)
                raise RuntimeError("screen-view stopped while capture was starting")
            activate = getattr(self._native, "activate", None)
            if callable(activate):
                activate(active.native_handle)
            with self._lock:
                still_active = self._active is active and not active.stopped.is_set()
            if not still_active:
                self._native.stop(active.native_handle)
                raise RuntimeError("screen-view stopped while capture was starting")
            if self._start_safety_watch:
                threading.Thread(target=self._watch_safety, args=(active,),
                                 name="screen-view-safety", daemon=True).start()
            return active.native_handle
        except Exception:
            self._unsafe(active, "capture-failed")
            raise

    def _watch_safety(self, active):
        while not active.stopped.wait(SAFETY_POLL_SECONDS):
            if not self._observe_safety(active):
                return
            if self._clock() - active.last_frame_at > NO_FRAME_TIMEOUT_SECONDS:
                self._unsafe(active, "capture-failed")
                return

    def _unsafe(self, active, reason):
        with active.delivery_lock:
            with self._lock:
                if self._active is not active or active.unsafe_notified:
                    return
                active.unsafe_notified = True
                self._revoke_locked(active)
            self._schedule_cleanup(active)
            def notify_owner():
                try:
                    active.on_unsafe(reason)
                except Exception:
                    pass

            threading.Thread(target=notify_owner, name="screen-view-notify",
                             daemon=True).start()

    def _stop_from_native_callback(self, active, reason):
        self._unsafe(active, reason)

    def _revoke_locked(self, active=None):
        self._generation += 1
        self._pending = None
        if self._pending_timer is not None:
            self._pending_timer.cancel()
            self._pending_timer = None
        if self._approval is not None:
            self._approval.revoked = True
            self._approval = None
        if active is None:
            active = self._active
        if active is None:
            return None
        if self._active is active:
            self._active = None
        active.approval.revoked = True
        active.stopped.set()
        return active

    def _schedule_cleanup(self, active):
        def cleanup():
            if active.native_handle is not None:
                try:
                    self._native.stop(active.native_handle)
                except Exception:
                    pass
            if active.indicator is not None:
                try:
                    self._consent.hide_indicator(active.indicator)
                except Exception:
                    pass

        threading.Thread(target=cleanup, name="screen-view-cleanup", daemon=True).start()

    def stop(self, reason="local-stop"):
        del reason
        with self._lock:
            active = self._active
            if active is None:
                pending = self._pending
                self._revoke_locked()
            else:
                pending = None
        if active is None:
            self._cancel_prompt(pending)
            return
        with active.delivery_lock:
            with self._lock:
                if self._active is active:
                    self._revoke_locked(active)
            self._schedule_cleanup(active)

    def _cancel_prompt(self, generation):
        if generation is None:
            return
        cancel = getattr(self._consent, "cancel_pending", None)
        if callable(cancel):
            try:
                cancel(generation)
            except Exception:
                pass

    def request_keyframe(self):
        with self._lock:
            active = self._active
            handle = active.native_handle if active is not None else None
            if handle is None or active.stopped.is_set():
                return False
        try:
            self._native.request_keyframe(handle)
            return True
        except Exception:
            self._unsafe(active, "capture-failed")
            return False

    def observe_safety(self):
        with self._lock:
            active = self._active
        return self._observe_safety(active) if active is not None else False

    def _observe_safety(self, active):
        with self._lock:
            if (self._active is not active or active.stopped.is_set()
                    or active.native_handle is None):
                return False
            generation = active.approval.generation
            handle = active.native_handle
        try:
            observe = getattr(self._native, "observe_safety", None)
            safe = callable(observe) and observe(handle) is True
        except Exception:
            safe = False
        if not safe:
            self._unsafe(active, "source-unsafe")
            return False
        try:
            indicator_visible = self._consent.indicator_is_visible(active.indicator)
        except Exception:
            indicator_visible = False
        if not indicator_visible:
            self._unsafe(active, "indicator-unavailable")
            return False
        with self._lock:
            return (self._active is active and not active.stopped.is_set()
                    and self._generation == generation)


_stop_target_class = None
_stop_target_lock = threading.Lock()


def _indicator_stop_target(callback):
    global _stop_target_class
    import Foundation
    import objc

    with _stop_target_lock:
        if _stop_target_class is None:
            class BeamerScreenViewStopTarget(Foundation.NSObject):
                def initWithCallback_(self, callback):
                    self = objc.super(BeamerScreenViewStopTarget, self).init()
                    if self is not None:
                        self.callback = callback
                    return self

                @objc.python_method
                def stop(self):
                    self.callback()

                def stop_(self, _sender):
                    self.stop()

            _stop_target_class = BeamerScreenViewStopTarget
        target_class = _stop_target_class
    return target_class.alloc().initWithCallback_(callback)


class _MacConsent:
    def __init__(self, dispatch_main):
        self._dispatch_main = dispatch_main
        self._indicators = set()
        self._prompt_lock = threading.Lock()
        self._pending_prompts = {}
        self._cancelled_prompts = set()

    def confirm(self, viewer_name, completion, *, request_id, is_current):
        def ask():
            import AppKit

            if not is_current():
                self._finish_prompt(request_id)
                return
            alert = AppKit.NSAlert.alloc().init()
            alert.setMessageText_(tr("View your screen?"))
            alert.setInformativeText_(
                tr("{viewer_name} wants to view your screen. Allow once opens the display "
                   "choice; sharing will not start until you confirm the display.").format(viewer_name=viewer_name)
                + " " + tr("Only visible content is shared. Beamer does not promise to detect or hide password fields."))
            alert.addButtonWithTitle_(tr("Not now"))
            alert.addButtonWithTitle_(tr("Allow once"))
            if not self._set_prompt_alert(request_id, alert):
                self._finish_prompt(request_id)
                return
            try:
                allowed = (self._run_local_modal(AppKit, alert)
                           == AppKit.NSAlertSecondButtonReturn)
            finally:
                self._finish_prompt(request_id)
            completion(allowed)

        self._reserve_prompt(request_id)
        try:
            self._post_main(ask)
        except Exception:
            self._finish_prompt(request_id)
            raise

    def choose_display(self, displays, *, request_id, is_current):
        def choose():
            import AppKit

            if not self._reserve_prompt(request_id) or not is_current():
                self._finish_prompt(request_id)
                return None
            alert = AppKit.NSAlert.alloc().init()
            alert.setMessageText_(tr("Choose a display to share"))
            alert.setInformativeText_(tr("Only the display selected for this request will be shared."))
            popup = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(((0, 0), (320, 28)), False)
            popup.addItemsWithTitles_([name for _display_id, name in displays])
            popup.setAccessibilityLabel_(tr("Display to share"))
            alert.setAccessoryView_(popup)
            alert.addButtonWithTitle_(tr("Cancel"))
            alert.addButtonWithTitle_(tr("Share this display once"))
            if not self._set_prompt_alert(request_id, alert):
                self._finish_prompt(request_id)
                return None
            try:
                if self._run_local_modal(AppKit, alert) != AppKit.NSAlertSecondButtonReturn:
                    return None
                index = int(popup.indexOfSelectedItem())
                return displays[index][0] if 0 <= index < len(displays) else None
            finally:
                self._finish_prompt(request_id)

        return self._dispatch_main(choose)

    def _post_main(self, operation):
        import AppKit

        AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(operation)

    def _reserve_prompt(self, request_id):
        with self._prompt_lock:
            if request_id in self._cancelled_prompts:
                self._cancelled_prompts.discard(request_id)
                return False
            self._pending_prompts[request_id] = None
            return True

    def _set_prompt_alert(self, request_id, alert):
        with self._prompt_lock:
            if (request_id in self._cancelled_prompts
                    or request_id not in self._pending_prompts):
                return False
            self._pending_prompts[request_id] = alert
            return True

    def _finish_prompt(self, request_id):
        with self._prompt_lock:
            self._pending_prompts.pop(request_id, None)
            self._cancelled_prompts.discard(request_id)

    def cancel_pending(self, request_id):
        with self._prompt_lock:
            if request_id not in self._pending_prompts:
                return
            self._cancelled_prompts.add(request_id)
            alert = self._pending_prompts.get(request_id)
        if alert is not None:
            self._post_main(lambda: self._dismiss_prompt(alert))

    @staticmethod
    def _dismiss_prompt(alert):
        import AppKit

        window = alert.window()
        if window is None:
            return
        app = AppKit.NSApp()
        if app.modalWindow() == window:
            app.abortModal()
        window.close()

    @staticmethod
    def _run_local_modal(appkit, alert):
        import Quartz

        monitor = appkit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            appkit.NSEventMaskAny,
            lambda event: event if _physical_local_event(event, Quartz) else None)
        if monitor is None:
            raise RuntimeError("local physical-input consent boundary is unavailable")
        try:
            return alert.runModal()
        finally:
            appkit.NSEvent.removeMonitor_(monitor)

    def show_indicator(self, viewer_name, on_stop):
        return self._dispatch_main(lambda: self._create_indicator(viewer_name, on_stop))

    def indicator_is_visible(self, indicator):
        return self._dispatch_main(lambda: self._indicator_is_visible(indicator))

    @staticmethod
    def _indicator_is_visible(indicator):
        import AppKit

        panel = indicator[0]
        if not panel.isVisible() or panel.isMiniaturized() or not panel.isOnActiveSpace():
            return False
        frame = panel.frame()
        left, bottom = frame.origin.x, frame.origin.y
        right, top = left + frame.size.width, bottom + frame.size.height
        for screen in AppKit.NSScreen.screens():
            visible = screen.visibleFrame()
            if (left >= visible.origin.x and right <= visible.origin.x + visible.size.width
                    and bottom >= visible.origin.y
                    and top <= visible.origin.y + visible.size.height):
                return True
        return False

    def _create_indicator(self, viewer_name, on_stop):
        import AppKit

        target = _indicator_stop_target(on_stop)
        panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (360, 104)), AppKit.NSWindowStyleMaskTitled,
            AppKit.NSBackingStoreBuffered, False)
        panel.setTitle_(tr("Screen sharing"))
        panel.setReleasedWhenClosed_(False)
        panel.setLevel_(AppKit.NSFloatingWindowLevel)
        panel.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                                     | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
        content = panel.contentView()
        sharing = tr("Screen shared with {viewer_name}").format(viewer_name=viewer_name)
        label = AppKit.NSTextField.labelWithString_(sharing)
        label.setFrame_(((20, 56), (320, 24)))
        label.setAccessibilityLabel_(sharing)
        content.addSubview_(label)
        button = AppKit.NSButton.buttonWithTitle_target_action_(tr("Stop sharing"), target, "stop:")
        button.setFrame_(((220, 14), (120, 28)))
        button.setAccessibilityLabel_(tr("Stop sharing"))
        content.addSubview_(button)
        panel.center()
        panel.makeKeyAndOrderFront_(None)
        indicator = (panel, target)
        self._indicators.add(indicator)
        return indicator

    def hide_indicator(self, indicator):
        def close():
            if indicator in self._indicators:
                self._indicators.remove(indicator)
                indicator[0].close()
        self._dispatch_main(close)


class _MacNative:
    _FRAME = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8),
                              ctypes.c_size_t, ctypes.c_int, ctypes.c_uint64, ctypes.c_int)
    _UNSAFE = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int32)

    def __init__(self, library=None):
        self._library = library or self._load_library()
        self._configure()
        self._handles = {}
        self._stopping_handles = set()
        self._starting_handles = set()
        self._stop_requested = set()
        self._observing_handles = {}
        self._handle_lock = threading.Lock()

    @staticmethod
    def _load_library():
        if sys.platform != "darwin":
            raise RuntimeError("ScreenCaptureKit source is available only on macOS")
        root = Path(__file__).resolve().parents[1]
        candidates = [
            Path(sys.executable).resolve().parent.parent / "Resources" / "screen-view-mac" / "libscreen-view-mac.dylib",
            root / "native" / "screen_view_mac" / "build" / "libscreen-view-mac.dylib",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return ctypes.CDLL(os.fspath(candidate))
        raise RuntimeError("Mac screen-view native library is not installed")

    def _configure(self):
        lib = self._library
        lib.BHScreenViewAvailable.argtypes = []
        lib.BHScreenViewAvailable.restype = ctypes.c_int
        lib.BHScreenViewCreate.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.c_uint32, self._FRAME, self._UNSAFE, ctypes.c_void_p]
        lib.BHScreenViewCreate.restype = ctypes.c_void_p
        lib.BHScreenViewStart.argtypes = [ctypes.c_void_p]
        lib.BHScreenViewStart.restype = ctypes.c_int
        lib.BHScreenViewStop.argtypes = [ctypes.c_void_p]
        lib.BHScreenViewStop.restype = None
        lib.BHScreenViewObserveSafety.argtypes = [ctypes.c_void_p]
        lib.BHScreenViewObserveSafety.restype = ctypes.c_int
        lib.BHScreenViewRequestKeyframe.argtypes = [ctypes.c_void_p]
        lib.BHScreenViewRequestKeyframe.restype = ctypes.c_int
        lib.BHScreenViewDestroy.argtypes = [ctypes.c_void_p]
        lib.BHScreenViewDestroy.restype = None

    def available(self):
        import Quartz
        return bool(self._library.BHScreenViewAvailable() == 1
                    and Quartz.CGPreflightScreenCaptureAccess())

    def _session_current(self):
        import AppKit
        import Quartz

        session = Quartz.CGSessionCopyCurrentDictionary()
        return bool(session is not None
                    and session.get(Quartz.kCGSessionOnConsoleKey) is True
                    and session.get(Quartz.kCGSessionLoginDoneKey) is True
                    and session.get(Quartz.kCGSessionUserIDKey) == os.getuid()
                    and session.get("CGSSessionScreenIsLocked") is False
                    and AppKit.NSWorkspace.sharedWorkspace().frontmostApplication() is not None)

    def safe(self, display_id):
        try:
            import Quartz
            return bool(self._session_current() and Quartz.CGPreflightScreenCaptureAccess()
                        and Quartz.CGDisplayIsActive(display_id)
                        and Quartz.CGDisplayIsOnline(display_id)
                        and not Quartz.CGDisplayIsAsleep(display_id))
        except Exception:
            return False

    def list_displays(self):
        import AppKit
        import Quartz

        if not self.available() or not self._session_current():
            return []
        result = []
        for screen in AppKit.NSScreen.screens():
            display_id = screen.deviceDescription().get("NSScreenNumber")
            if (type(display_id) is int and display_id > 0 and self.safe(display_id)):
                name = str(screen.localizedName())[:128] or tr("Screen {number}").format(number=display_id)
                origin = screen.frame().origin
                position = tr("Main display") if display_id == Quartz.CGMainDisplayID() else tr(
                    "Display position {x}, {y}").format(x=round(origin.x), y=round(origin.y))
                result.append((display_id, tr("{name} ({position})").format(name=name, position=position)))
        return result

    @staticmethod
    def display_size(display_id):
        import Quartz
        return Quartz.CGDisplayPixelsWide(display_id), Quartz.CGDisplayPixelsHigh(display_id)

    def start(self, display_id, width, height, fps, bitrate, on_frame, on_unsafe):
        def frame(_context, data, length, keyframe, captured_ns, safety_observation):
            if not data and length == 0:
                on_frame(b"", False, int(captured_ns), bool(safety_observation))
                return
            if not data or not 0 < length <= MAX_ACCESS_UNIT:
                on_unsafe(-1)
                return
            on_frame(ctypes.string_at(data, length), bool(keyframe), int(captured_ns),
                     bool(safety_observation))

        def unsafe(_context, code):
            on_unsafe(int(code))

        frame_cb, unsafe_cb = self._FRAME(frame), self._UNSAFE(unsafe)
        handle = self._library.BHScreenViewCreate(display_id, width, height, fps, bitrate,
                                                   frame_cb, unsafe_cb, None)
        if not handle:
            raise RuntimeError("ScreenCaptureKit source could not be created")
        with self._handle_lock:
            self._handles[handle] = (frame_cb, unsafe_cb)
        return handle

    def activate(self, handle):
        with self._handle_lock:
            if (handle not in self._handles or handle in self._stopping_handles
                    or handle in self._starting_handles):
                raise RuntimeError("ScreenCaptureKit source did not start")
            self._starting_handles.add(handle)
        try:
            started = self._library.BHScreenViewStart(handle) == 0
        finally:
            with self._handle_lock:
                self._starting_handles.discard(handle)
                stop_requested = handle in self._stop_requested
                self._stop_requested.discard(handle)
        if stop_requested:
            self.stop(handle)
        if not started:
            raise RuntimeError("ScreenCaptureKit source did not start")

    def stop(self, handle):
        if handle is None:
            return
        with self._handle_lock:
            if handle not in self._handles or handle in self._stopping_handles:
                return
            if (handle in self._starting_handles
                    or self._observing_handles.get(handle, 0) > 0):
                self._stop_requested.add(handle)
                return
            self._stopping_handles.add(handle)
        try:
            self._library.BHScreenViewStop(handle)
            self._library.BHScreenViewDestroy(handle)
        finally:
            with self._handle_lock:
                self._handles.pop(handle, None)
                self._stopping_handles.discard(handle)
                self._stop_requested.discard(handle)

    def request_keyframe(self, handle):
        with self._handle_lock:
            if (handle not in self._handles or handle in self._stopping_handles
                    or self._library.BHScreenViewRequestKeyframe(handle) != 0):
                raise RuntimeError("ScreenCaptureKit source is stopped")

    def observe_safety(self, handle):
        with self._handle_lock:
            if (handle not in self._handles or handle in self._stopping_handles
                    or handle in self._starting_handles or handle in self._stop_requested):
                return False
            self._observing_handles[handle] = self._observing_handles.get(handle, 0) + 1
        observed = False
        try:
            observed = self._library.BHScreenViewObserveSafety(handle) == 1
        except Exception:
            observed = False
        with self._handle_lock:
            count = self._observing_handles.get(handle, 0) - 1
            if count > 0:
                self._observing_handles[handle] = count
            else:
                self._observing_handles.pop(handle, None)
            stop_requested = (count <= 0 and handle in self._stop_requested
                              and handle not in self._starting_handles)
            current = (handle in self._handles and handle not in self._stopping_handles
                       and handle not in self._stop_requested)
        if stop_requested:
            # Native stop drains ScreenCaptureKit's output queue.
            threading.Thread(target=self.stop, args=(handle,),
                             name="screen-view-native-stop", daemon=True).start()
        return observed and current


_default_sender = None
_default_lock = threading.Lock()


def _sender():
    global _default_sender
    with _default_lock:
        if _default_sender is None:
            _default_sender = ScreenViewSender()
        return _default_sender


def available():
    if not MAC_SOURCE_QUALIFIED:
        return False
    try:
        return _sender().available()
    except Exception:
        return False


def request_approval(viewer_name, profile, on_approved, on_declined):
    return _sender().request_approval(viewer_name, profile, on_approved, on_declined)


def start(approval, on_frame, on_unsafe, *, on_safe=None):
    return _sender().start(approval, on_frame, on_unsafe, on_safe=on_safe)


def stop(reason):
    sender = _default_sender
    if sender is not None:
        sender.stop(reason)


def request_keyframe():
    sender = _default_sender
    return sender.request_keyframe() if sender is not None else False


def observe_safety():
    sender = _default_sender
    return sender.observe_safety() if sender is not None else False
