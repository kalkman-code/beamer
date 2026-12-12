"""Attended approval and generation-fenced lifecycle for the Windows screen source."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import sys
import threading

from core.screen_view_contract import PROFILES

UNAVAILABLE_REASON = "native-acceptance-required"
NATIVE_HELPER_REASON = "native-helper-unavailable"
WINDOWS_SOURCE_QUALIFIED = False
MAX_ACCESS_UNIT = 256 * 1024
VISIBLE_SCOPE = "screen-visible-content"


class ScreenViewUnavailable(RuntimeError):
    """The caller must report unavailable without opening capture UI."""


@dataclass(frozen=True, slots=True)
class DisplayIdentity:
    gdi_name: str
    target_device_path: str
    source_adapter_luid: tuple[int, int]
    source_id: int
    target_adapter_luid: tuple[int, int]
    target_id: int

    def __post_init__(self):
        if self.gdi_name != r"\\.\DISPLAY1":
            raise ValueError("only the observed primary display is supported")
        if (not isinstance(self.target_device_path, str) or not self.target_device_path
                or len(self.target_device_path.encode("utf-8")) > 512
                or any(ord(character) < 32 or ord(character) == 127
                       for character in self.target_device_path)):
            raise ValueError("invalid DisplayConfig target path")
        for luid in (self.source_adapter_luid, self.target_adapter_luid):
            if (not isinstance(luid, tuple) or len(luid) != 2
                    or any(not isinstance(part, int) or isinstance(part, bool)
                           or not -(1 << 31) <= part < (1 << 31) for part in luid)):
                raise ValueError("invalid DisplayConfig adapter LUID")
        for identifier in (self.source_id, self.target_id):
            if (not isinstance(identifier, int) or isinstance(identifier, bool)
                    or not 0 <= identifier < (1 << 32)):
                raise ValueError("invalid DisplayConfig endpoint id")

    @property
    def display_id(self):
        source_luid = f"{self.source_adapter_luid[0]}:{self.source_adapter_luid[1] & 0xffffffff}"
        target_luid = f"{self.target_adapter_luid[0]}:{self.target_adapter_luid[1] & 0xffffffff}"
        return (f"{self.gdi_name}|{self.target_device_path}|"
                f"{source_luid}:{self.source_id}|{target_luid}:{self.target_id}")

    @classmethod
    def from_native_id(cls, value):
        try:
            gdi_name, target_path, source, target = value.split("|")
            source_high, source_low, source_id = map(int, source.split(":"))
            target_high, target_low, target_id = map(int, target.split(":"))
            luid = lambda high, low: (high, low - (1 << 32) if low >= (1 << 31) else low)
            identity = cls(gdi_name, target_path, luid(source_high, source_low), source_id,
                           luid(target_high, target_low), target_id)
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError("invalid native DisplayConfig identity") from error
        if identity.display_id != value:
            raise ValueError("non-canonical native DisplayConfig identity")
        return identity


@dataclass(frozen=True, slots=True)
class _Approval:
    owner: object
    generation: int
    viewer_name: str
    profile: str
    display_id: str
    selection: object


@dataclass(slots=True)
class _SelectionLease:
    value: object
    released: bool = False


class SourceController:
    """Local approval and native source lifecycle; UI hooks must marshal to the UI thread."""

    def __init__(self, helper=None, approval_ui=None, indicator_factory=None, *,
                 cancel_pending=None, qualified=False):
        self._helper = helper
        self._approval_ui = approval_ui
        self._indicator_factory = indicator_factory
        self._cancel_pending = cancel_pending
        self._qualified = qualified is True
        self._lock = threading.RLock()
        self._generation = 0
        self._decision_tokens = set()
        self._pending_generation = None
        self._pending_selection = None
        self._approval = None
        self._indicator = None
        self._running = False
        self._starting = False
        self._stopping = False

    def available(self):
        return bool(self._qualified and not self._stopping and self._helper is not None
                    and getattr(self._helper, "qualified", True) is True
                    and callable(getattr(self._helper, "begin_local_decision", None))
                    and callable(getattr(self._helper, "consume_local_decision", None))
                    and callable(getattr(self._helper, "bind_local_decision", None))
                    and callable(getattr(self._helper, "cancel_local_decision", None))
                    and self._approval_ui is not None
                    and self._indicator_factory is not None)

    def request_approval(self, viewer_name, profile, on_approved, on_declined):
        if not self.available():
            raise ScreenViewUnavailable(UNAVAILABLE_REASON)
        if (not isinstance(viewer_name, str) or not viewer_name.strip()
                or len(viewer_name.encode("utf-8")) > 128
                or not isinstance(profile, str) or profile not in PROFILES
                or not callable(on_approved)
                or not callable(on_declined)):
            raise ValueError("invalid screen-view approval request")
        with self._lock:
            if (self._approval is not None or self._running or self._starting or self._stopping
                    or self._pending_generation is not None):
                raise ScreenViewUnavailable("source-busy")
            self._generation += 1
            generation = self._generation
            self._pending_generation = generation
        try:
            local_input_token = self._helper.begin_local_decision(generation)
            if local_input_token is None:
                raise ScreenViewUnavailable("local-input-unavailable")
        except Exception as error:
            with self._lock:
                if self._pending_generation == generation:
                    self._pending_generation = None
            raise ScreenViewUnavailable("local-input-unavailable") from error
        with self._lock:
            active = (generation == self._generation
                      and self._pending_generation == generation)
            if active:
                self._decision_tokens.add((local_input_token, generation))
        if not active:
            cancel = getattr(self._helper, "cancel_local_decision", None)
            if callable(cancel):
                cancel(local_input_token, generation)
            return
        picker_decided = False
        bind_initial_prompt = getattr(self._helper, "bind_local_decision", None)
        cancel_local_decision = getattr(self._helper, "cancel_local_decision", None)

        def cancel_token(token):
            if callable(cancel_local_decision):
                try:
                    cancel_local_decision(token, generation)
                except Exception:
                    pass
            with self._lock:
                self._decision_tokens.discard((token, generation))

        def consume_token(token):
            try:
                return self._helper.consume_local_decision(token, generation) is True
            finally:
                with self._lock:
                    self._decision_tokens.discard((token, generation))

        def initial_prompt_ready(prompt_hwnd, affirmative_hwnd):
            return (callable(bind_initial_prompt)
                    and bind_initial_prompt(local_input_token, generation, prompt_hwnd,
                                            affirmative_hwnd) is True)

        def decided(allow):
            nonlocal picker_decided
            with self._lock:
                if (generation != self._generation or self._approval is not None
                        or self._pending_generation != generation or picker_decided):
                    return
                picker_decided = True
            if allow is not True:
                cancel_token(local_input_token)
                with self._lock:
                    active = (generation == self._generation
                              and self._pending_generation == generation)
                    if active:
                        self._pending_generation = None
                if active:
                    on_declined()
                return
            try:
                locally_confirmed = (consume_token(local_input_token)
                                     and initial_prompt_bound[0])
            except Exception:
                locally_confirmed = False
            if not locally_confirmed:
                cancel_token(local_input_token)
                with self._lock:
                    active = (generation == self._generation
                              and self._pending_generation == generation)
                    if active:
                        self._pending_generation = None
                if active:
                    on_declined()
                return
            selection = None
            try:
                # The first local decision authorises choosing a display; scoped consent follows.
                selection = _SelectionLease(self._helper.select_primary_display())
                selected = selection.value
                display_id = selected.display_id
                if (not isinstance(display_id, str) or not display_id
                        or len(display_id.encode("utf-8")) > 128):
                    raise ValueError("picker returned no trusted display identity")
            except Exception:
                with self._lock:
                    active = (generation == self._generation
                              and self._pending_generation == generation)
                    if active:
                        self._pending_generation = None
                if selection is not None:
                    try:
                        self._release_selection(selection)
                    except Exception:
                        pass
                if active:
                    on_declined()
                return

            with self._lock:
                active = (generation == self._generation
                          and self._pending_generation == generation)
                if active:
                    self._pending_selection = selection
            if not active:
                self._release_selection(selection)
                return

            try:
                scoped_local_input_token = self._helper.begin_local_decision(generation)
                if scoped_local_input_token is None:
                    raise ScreenViewUnavailable("local-input-unavailable")
            except Exception:
                with self._lock:
                    active = (generation == self._generation
                              and self._pending_generation == generation
                              and self._pending_selection is selection)
                    if active:
                        self._pending_generation = None
                        self._pending_selection = None
                if active:
                    self._release_selection(selection)
                    on_declined()
                return
            with self._lock:
                active = (generation == self._generation
                          and self._pending_generation == generation
                          and self._pending_selection is selection)
                if active:
                    self._decision_tokens.add((scoped_local_input_token, generation))
            if not active:
                cancel_token(scoped_local_input_token)
                self._release_selection(selection)
                return

            scope_decided = False
            bind_scoped_prompt = getattr(self._helper, "bind_local_decision", None)
            scoped_prompt_bound = [False]

            def bind_scoped(prompt_hwnd, affirmative_hwnd):
                scoped_prompt_bound[0] = (
                    callable(bind_scoped_prompt)
                    and bind_scoped_prompt(scoped_local_input_token, generation, prompt_hwnd,
                                           affirmative_hwnd) is True)
                return scoped_prompt_bound[0]

            def scoped_decision(allow_scope):
                nonlocal scope_decided
                with self._lock:
                    if scope_decided:
                        return
                    scope_decided = True
                    active = (generation == self._generation
                              and self._pending_generation == generation)
                if not active:
                    cancel_token(scoped_local_input_token)
                    self._release_selection(selection)
                    return
                if allow_scope is not True:
                    cancel_token(scoped_local_input_token)
                    with self._lock:
                        active = (generation == self._generation
                                  and self._pending_generation == generation
                                  and self._pending_selection is selection)
                        if active:
                            self._pending_generation = None
                            self._pending_selection = None
                    if active:
                        self._release_selection(selection)
                        on_declined()
                    return
                try:
                    locally_confirmed = (consume_token(scoped_local_input_token)
                                         and scoped_prompt_bound[0])
                except Exception:
                    locally_confirmed = False
                if not locally_confirmed:
                    cancel_token(scoped_local_input_token)
                    with self._lock:
                        active = (generation == self._generation
                                  and self._pending_generation == generation
                                  and self._pending_selection is selection)
                        if active:
                            self._pending_generation = None
                            self._pending_selection = None
                    if active:
                        self._release_selection(selection)
                        on_declined()
                    return
                approval = _Approval(self, generation, viewer_name, profile,
                                     display_id, selection)
                with self._lock:
                    stale = (generation != self._generation or self._approval is not None
                             or self._pending_generation != generation
                             or self._pending_selection is not selection)
                    if not stale:
                        self._pending_generation = None
                        self._pending_selection = None
                        self._approval = approval
                if stale:
                    self._release_selection(selection)
                    return
                try:
                    on_approved(approval)
                except Exception:
                    self.stop("approval-dispatch-failed")
                    on_declined()

            scoped_decision.bind_prompt = bind_scoped
            try:
                self._approval_ui(viewer_name, profile, display_id, VISIBLE_SCOPE,
                                  scoped_decision)
            except Exception:
                cancel_token(scoped_local_input_token)
                self.stop("approval-ui-failed")
                if not scope_decided:
                    on_declined()

        # Only the attended UI hook can authorise picker access. Payloads cannot call it.
        initial_prompt_bound = [False]
        def bind_initial(prompt_hwnd, affirmative_hwnd):
            initial_prompt_bound[0] = initial_prompt_ready(prompt_hwnd, affirmative_hwnd)
            return initial_prompt_bound[0]
        decided.bind_prompt = bind_initial
        try:
            self._approval_ui(viewer_name, profile, None, None, decided)
        except Exception:
            cancel_token(local_input_token)
            with self._lock:
                active = (generation == self._generation
                          and self._pending_generation == generation)
            self.stop("approval-ui-failed")
            if active:
                on_declined()

    def _release_selection(self, selection):
        if not isinstance(selection, _SelectionLease):
            return
        with self._lock:
            if selection.released:
                return
            selection.released = True
        release = getattr(self._helper, "release_selection", None)
        if callable(release):
            release(selection.value)

    def start(self, approval, on_frame, on_unsafe):
        if not callable(on_frame) or not callable(on_unsafe):
            raise TypeError("screen-view callbacks must be callable")
        with self._lock:
            if (not self.available() or self._stopping or approval is not self._approval
                    or approval.owner is not self or approval.generation != self._generation
                    or self._running or self._starting):
                raise ScreenViewUnavailable(UNAVAILABLE_REASON)
            generation = self._generation
            self._starting = True

        def deliver(frame, keyframe, captured_ns):
            with self._lock:
                current = self._running and generation == self._generation
                if current:
                    try:
                        on_frame(frame, keyframe, captured_ns)
                    except Exception:
                        unsafe("frame-callback-failed")

        def unsafe(reason):
            with self._lock:
                current = (self._running or self._starting) and generation == self._generation
                if current:
                    self._generation += 1
                    revoked_generation = self._generation
                    self._stopping = True
            if current:
                try:
                    on_unsafe(reason)
                except Exception:
                    pass
                finally:
                    self.stop(reason, generation=revoked_generation)

        # The visible Stop indicator must exist before native capture begins.
        try:
            indicator = self._indicator_factory(
                approval.viewer_name, lambda: unsafe("local-stop"))
            if indicator is None:
                raise ScreenViewUnavailable("indicator-unavailable")
            with self._lock:
                if (approval is not self._approval or generation != self._generation
                        or self._running or self._stopping):
                    indicator.close()
                    raise ScreenViewUnavailable("approval-revoked")
                self._indicator = indicator
                self._running = True
                self._helper.start(approval.selection.value, generation, approval.profile,
                                   deliver, unsafe)
        except Exception as error:
            self.stop("native-start-failed")
            reason = (str(error) if isinstance(error, ScreenViewUnavailable)
                      else "native-start-failed")
            raise ScreenViewUnavailable(reason) from error
        finally:
            with self._lock:
                self._starting = False

    def stop(self, reason, *, generation=None):
        del reason
        with self._lock:
            if generation is not None and self._generation != generation:
                return None
            if (self._approval is None and not self._running
                    and self._pending_generation is None):
                return None
            self._generation += 1
            self._pending_generation = None
            decision_tokens, self._decision_tokens = self._decision_tokens, set()
            pending_selection, self._pending_selection = self._pending_selection, None
            approval, self._approval = self._approval, None
            was_running = self._running
            self._running = False
            self._stopping = True
            indicator, self._indicator = self._indicator, None
        cancel_pending = self._cancel_pending
        if callable(cancel_pending):
            try:
                cancel_pending()
            except Exception:
                pass
        # Invalidate callbacks first; stop locally before any best-effort network result.
        try:
            cancel = getattr(self._helper, "cancel_local_decision", None)
            if callable(cancel):
                for token, token_generation in decision_tokens:
                    try:
                        cancel(token, token_generation)
                    except Exception:
                        pass
            if was_running:
                self._helper.stop()
        finally:
            try:
                try:
                    if approval is not None:
                        self._release_selection(approval.selection)
                    if pending_selection is not None:
                        self._release_selection(pending_selection)
                finally:
                    if indicator is not None:
                        indicator.close()
            finally:
                with self._lock:
                    self._stopping = False
        return None

    def request_keyframe(self):
        with self._lock:
            if not self._running or self._approval is None:
                return False
        try:
            return self._helper.request_keyframe() is True
        except Exception:
            return False

    def observe_safety(self):
        with self._lock:
            if (not self._running or self._stopping or self._approval is None
                    or self._indicator is None):
                return False
            generation = self._generation
            approval, indicator = self._approval, self._indicator
        try:
            observer = getattr(self._helper, "observe_safety", None)
            observed_safe = callable(observer) and observer(generation) is True
        except Exception:
            return False
        if not observed_safe:
            return False
        try:
            visibility = getattr(indicator, "is_visible", None)
            if visibility is None:
                visibility = getattr(indicator, "isVisible", None)
            if callable(visibility):
                visible = visibility() is True
            else:
                visible = visibility is True
        except Exception:
            visible = False
        with self._lock:
            return (visible and self._running and not self._stopping
                    and self._generation == generation and self._approval is approval
                    and self._indicator is indicator)


class NativeCaptureHelper:
    """ctypes binding for the versioned Windows capture helper ABI."""

    _CALLBACK = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
    _FRAME_CALLBACK = _CALLBACK(
        None, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t,
        ctypes.c_int32, ctypes.c_uint64, ctypes.c_uint64)
    _UNSAFE_CALLBACK = _CALLBACK(None, ctypes.c_void_p, ctypes.c_int32)

    def __init__(self, library=None):
        if sys.platform != "win32":
            raise ScreenViewUnavailable(NATIVE_HELPER_REASON)
        if library is None:
            root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
            library = root / "screen_view_native.dll"
        try:
            self._lib = ctypes.CDLL(os.fspath(library))
            self._bind()
            self._handle = self._lib.BSVCreate(1)
        except (AttributeError, OSError, TypeError) as error:
            raise ScreenViewUnavailable(NATIVE_HELPER_REASON) from error
        if not self._handle:
            raise ScreenViewUnavailable(NATIVE_HELPER_REASON)
        self.qualified = bool(self._lib.BSVIsQualified(self._handle))
        self._frame_callback = None
        self._unsafe_callback = None

    def _bind(self):
        lib = self._lib
        lib.BSVCreate.argtypes = [ctypes.c_uint32]
        lib.BSVCreate.restype = ctypes.c_void_p
        lib.BSVIsQualified.argtypes = [ctypes.c_void_p]
        lib.BSVIsQualified.restype = ctypes.c_int32
        lib.BSVObserveSafety.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        lib.BSVObserveSafety.restype = ctypes.c_int32
        lib.BSVSelectPrimaryDisplay.argtypes = [ctypes.c_void_p]
        lib.BSVSelectPrimaryDisplay.restype = ctypes.c_void_p
        lib.BSVSelectionDisplayId.argtypes = [ctypes.c_void_p]
        lib.BSVSelectionDisplayId.restype = ctypes.c_wchar_p
        lib.BSVSelectionDestroy.argtypes = [ctypes.c_void_p]
        lib.BSVSelectionDestroy.restype = None
        lib.BSVBeginLocalDecision.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        lib.BSVBeginLocalDecision.restype = ctypes.c_uint64
        lib.BSVBindLocalDecision.argtypes = [ctypes.c_void_p, ctypes.c_uint64,
                                             ctypes.c_uint64,
                                             ctypes.c_void_p, ctypes.c_void_p]
        lib.BSVBindLocalDecision.restype = ctypes.c_int32
        lib.BSVConsumeLocalDecision.argtypes = [ctypes.c_void_p, ctypes.c_uint64,
                                                ctypes.c_uint64]
        lib.BSVConsumeLocalDecision.restype = ctypes.c_int32
        lib.BSVCancelLocalDecision.argtypes = [ctypes.c_void_p, ctypes.c_uint64,
                                              ctypes.c_uint64]
        lib.BSVCancelLocalDecision.restype = None
        lib.BSVStart.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint64,
                                 ctypes.c_uint32, self._FRAME_CALLBACK,
                                 self._UNSAFE_CALLBACK, ctypes.c_void_p]
        lib.BSVStart.restype = ctypes.c_int32
        lib.BSVStop.argtypes = [ctypes.c_void_p]
        lib.BSVStop.restype = None
        lib.BSVRequestKeyframe.argtypes = [ctypes.c_void_p]
        lib.BSVRequestKeyframe.restype = ctypes.c_int32
        lib.BSVDestroy.argtypes = [ctypes.c_void_p]
        lib.BSVDestroy.restype = None

    def select_primary_display(self):
        if not self.qualified:
            raise ScreenViewUnavailable(UNAVAILABLE_REASON)
        selection_handle = self._lib.BSVSelectPrimaryDisplay(self._handle)
        if not selection_handle:
            raise ScreenViewUnavailable("display-selection-unavailable")
        try:
            display_id = self._lib.BSVSelectionDisplayId(selection_handle)
            if not display_id:
                raise ScreenViewUnavailable("untrusted-display-identity")
            identity = DisplayIdentity.from_native_id(display_id)
            return _NativeSelection(self, selection_handle, identity.display_id, identity)
        except Exception:
            self._lib.BSVSelectionDestroy(selection_handle)
            raise

    def begin_local_decision(self, generation):
        if not self.qualified:
            raise ScreenViewUnavailable(UNAVAILABLE_REASON)
        token = self._lib.BSVBeginLocalDecision(self._handle, generation)
        return int(token) if token else None

    def consume_local_decision(self, token, generation):
        if not self.qualified or not token:
            return False
        return bool(self._lib.BSVConsumeLocalDecision(self._handle, token, generation))

    def cancel_local_decision(self, token, generation):
        if token:
            self._lib.BSVCancelLocalDecision(self._handle, token, generation)

    def bind_local_decision(self, token, generation, prompt_hwnd, affirmative_hwnd):
        if not self.qualified or not token or not prompt_hwnd or not affirmative_hwnd:
            return False
        return bool(self._lib.BSVBindLocalDecision(
            self._handle, token, generation, ctypes.c_void_p(int(prompt_hwnd)),
            ctypes.c_void_p(int(affirmative_hwnd))))

    def start(self, selection, generation, profile, on_frame, on_unsafe):
        if not self.qualified:
            raise ScreenViewUnavailable(UNAVAILABLE_REASON)
        if (not isinstance(selection, _NativeSelection) or selection.owner is not self
                or not selection.handle):
            raise ValueError("display selection belongs to another native helper")

        def deliver(_context, data, length, keyframe, captured_ns, callback_generation):
            if int(callback_generation) != generation:
                on_unsafe("native-generation-mismatch")
                return
            if not data or not length or length > MAX_ACCESS_UNIT:
                on_unsafe("native-access-unit-bound")
                return
            try:
                on_frame(ctypes.string_at(data, length), bool(keyframe), int(captured_ns))
            except Exception:
                on_unsafe("native-frame-callback-failed")

        def unsafe(_context, reason):
            on_unsafe(f"native-safety-{int(reason)}")

        self._frame_callback = self._FRAME_CALLBACK(deliver)
        self._unsafe_callback = self._UNSAFE_CALLBACK(unsafe)
        profile_code = {"small": 0, "expanded": 1, "maximised": 2, "low": 3}[profile]
        if not self._lib.BSVStart(self._handle, selection.handle, generation,
                                  profile_code, self._frame_callback,
                                  self._unsafe_callback, None):
            raise ScreenViewUnavailable("native-start-failed")

    def stop(self):
        self._lib.BSVStop(self._handle)

    def release_selection(self, selection):
        if isinstance(selection, _NativeSelection) and selection.owner is self and selection.handle:
            handle = selection.handle
            selection.handle = None
            self._lib.BSVSelectionDestroy(handle)

    def request_keyframe(self):
        return bool(self._lib.BSVRequestKeyframe(self._handle))

    def observe_safety(self, generation):
        if not self.qualified or not generation:
            return False
        return bool(self._lib.BSVObserveSafety(self._handle, generation))

    def close(self):
        if self._handle:
            handle, self._handle = self._handle, None
            self._lib.BSVDestroy(handle)
        self._frame_callback = None
        self._unsafe_callback = None


@dataclass(slots=True)
class _NativeSelection:
    owner: object
    handle: int | None
    display_id: str
    identity: DisplayIdentity | None = None


_production = None


def configure(helper, approval_ui, indicator_factory, cancel_pending=None):
    """Install process-local UI/helper dependencies; production qualification stays disabled."""
    global _production
    if _production is not None:
        if (_production._approval is not None or _production._running
                or _production._starting or _production._stopping
                or _production._pending_generation is not None):
            raise RuntimeError("cannot replace an active screen-view source")
    _production = SourceController(helper, approval_ui, indicator_factory,
                                   cancel_pending=cancel_pending, qualified=False)


def _default_source():
    global _production
    if _production is None:
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            return SourceController()
        app = QApplication.instance()
        if app is None:
            return SourceController()
        from PySide6.QtCore import QThread
        if QThread.currentThread() != app.thread():
            return SourceController()
        from win_app.screen_view_source_ui import create_consent_ui
        owner = create_consent_ui()
        try:
            helper = NativeCaptureHelper()
        except ScreenViewUnavailable:
            helper = None
        _production = SourceController(helper, owner.approval_ui,
                                       owner.indicator_factory,
                                       cancel_pending=owner.cancel_pending, qualified=False)
    return _production


def available():
    if not WINDOWS_SOURCE_QUALIFIED:
        return False
    return _default_source().available()


def request_approval(viewer_name, profile, on_approved, on_declined):
    return _default_source().request_approval(viewer_name, profile, on_approved, on_declined)


def start(approval, on_frame, on_unsafe):
    return _default_source().start(approval, on_frame, on_unsafe)


def stop(reason):
    return _default_source().stop(reason)


def request_keyframe():
    return _default_source().request_keyframe()


def observe_safety():
    return _default_source().observe_safety()


def create_screen_view_source():
    from PySide6.QtCore import QThread
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        raise RuntimeError("create_screen_view_source requires Beamer's existing Qt application")
    if QThread.currentThread() != app.thread():
        raise RuntimeError("create_screen_view_source must run on Beamer's Qt GUI thread")
    return _default_source()
