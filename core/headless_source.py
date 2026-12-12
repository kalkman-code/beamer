"""Local authorisation and fail-closed lifecycle for a headless media source."""

import copy
import ctypes
import json
import os
import re
import stat
import sys
import tempfile
import threading

from core.headless_media import validate_mode


_VIEWER = re.compile(r"[0-9a-f]{32}\Z")
_MAX_GRANTS = 4096


def _identity(value):
    return isinstance(value, str) and _VIEWER.fullmatch(value) is not None \
        and value != "0" * 32


def _windows_grant_permissions(fd, *, protect_path=None):
    import msvcrt
    import ntsecuritycon
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()
    system = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid)
    administrators = win32security.CreateWellKnownSid(win32security.WinBuiltinAdministratorsSid)
    if protect_path is not None:
        dacl = win32security.ACL()
        for trustee in (user, system):
            dacl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, trustee)
        win32security.SetNamedSecurityInfo(protect_path, win32security.SE_FILE_OBJECT,
            win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
            None, None, dacl, None)
    descriptor = win32security.GetSecurityInfo(msvcrt.get_osfhandle(fd), win32security.SE_FILE_OBJECT,
        win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION)
    dacl = descriptor.GetSecurityDescriptorDacl()
    if (descriptor.GetSecurityDescriptorOwner() not in (user, system, administrators)
            or not descriptor.GetSecurityDescriptorControl()[0] & win32security.SE_DACL_PROTECTED
            or dacl is None):
        raise ValueError("headless grants are not a private regular file")
    for index in range(dacl.GetAceCount()):
        kind, _rights, trustee = dacl.GetAce(index)
        if kind[0] != win32security.ACCESS_ALLOWED_ACE_TYPE or trustee not in (user, system):
            raise ValueError("headless grants are not a private regular file")


class GrantStore:
    """Small local-only per-viewer consent store; call authorise from attended UI only."""

    def __init__(self, path):
        self._path = os.fspath(path)
        self._lock = threading.RLock()
        self._viewers = self._read()

    def _read(self):
        try:
            info = os.stat(self._path, follow_symlinks=False)
        except FileNotFoundError:
            return set()
        if (not stat.S_ISREG(info.st_mode) or info.st_size > 256 * 1024
                or (os.name != "nt" and info.st_mode & 0o077)):
            raise ValueError("headless grants are not a private regular file")
        with open(self._path, "r", encoding="utf-8") as grants_file:
            if os.name == "nt":
                _windows_grant_permissions(grants_file.fileno())
            value = json.load(grants_file)
        if (not isinstance(value, dict) or set(value) != {"version", "viewers"}
                or value["version"] != 1 or type(value["version"]) is not int
                or not isinstance(value["viewers"], list) or len(value["viewers"]) > _MAX_GRANTS
                or any(not _identity(viewer) for viewer in value["viewers"])
                or len(set(value["viewers"])) != len(value["viewers"])):
            raise ValueError("invalid headless grant store")
        return set(value["viewers"])

    def _save(self, viewers):
        parent = os.path.dirname(self._path)
        os.makedirs(parent, mode=0o700, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".headless-grants-", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as grants_file:
                fd = None
                if os.name == "nt":
                    _windows_grant_permissions(grants_file.fileno(), protect_path=temporary)
                else:
                    os.fchmod(grants_file.fileno(), 0o600)
                json.dump({"version": 1, "viewers": sorted(viewers)}, grants_file,
                          separators=(",", ":"))
                grants_file.flush()
                os.fsync(grants_file.fileno())
            os.replace(temporary, self._path)
        finally:
            if fd is not None:
                os.close(fd)
            if os.path.exists(temporary):
                os.unlink(temporary)

    def authorise(self, viewer_id, *, attended, local_session=True):
        if not _identity(viewer_id) or attended is not True or local_session is not True:
            raise ValueError("headless access requires attended local authorisation")
        with self._lock:
            viewers = self._viewers | {viewer_id}
            if len(viewers) > _MAX_GRANTS:
                raise ValueError("headless grant store is full")
            self._save(viewers)
            self._viewers = viewers

    def revoke(self, viewer_id, *, attended, local_session=True):
        if not _identity(viewer_id) or attended is not True or local_session is not True:
            raise ValueError("headless revocation requires attended local authorisation")
        with self._lock:
            self._viewers.discard(viewer_id)
            self._save(self._viewers)

    def permits(self, viewer_id):
        with self._lock:
            return _identity(viewer_id) and viewer_id in self._viewers


class CtypesMacAdapter:
    """Binding for the compiled ScreenCaptureKit/VideoToolbox source library."""

    _FRAME_CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_void_p,
                                       ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t,
                                       ctypes.c_uint64, ctypes.c_int)
    _TERMINATION_CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint64)
    _ERROR_CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int32)

    def __init__(self, library_path=None, *, mode_query_executable=None, library=None,
                 allow_create=False):
        if library is None:
            if sys.platform != "darwin":
                raise RuntimeError("native headless source is available only on macOS")
            if not library_path:
                raise ValueError("compiled headless source library path is required")
            library = ctypes.CDLL(os.fspath(library_path))
        self._library = library
        self._source = None
        self._prepared = None
        self._callback = None
        self._frame_callback = None
        self._termination_callback = None
        self._error_callback = None
        self._callback_condition = threading.Condition()
        self._callbacks_active = 0
        self._starts_active = 0
        if type(allow_create) is not bool:
            raise ValueError("native display creation requires a boolean mini-only opt-in")
        self._allow_create = allow_create
        self._configure_functions()
        path = os.fsencode(mode_query_executable) if mode_query_executable else None
        self._source = self._library.BHHeadlessSourceCreate(path)
        if not self._source:
            raise RuntimeError("native headless source could not be created")

    def set_termination_callback(self, callback):
        self._termination_callback = callback

        def notify(_context, _generation):
            with self._callback_condition:
                self._callbacks_active += 1
            try:
                current = self._termination_callback
                if current is not None:
                    current("display_lost")
            finally:
                with self._callback_condition:
                    self._callbacks_active -= 1
                    self._callback_condition.notify_all()

        self._termination_native_callback = self._TERMINATION_CALLBACK(notify)
        self._library.BHHeadlessSourceSetTerminationCallback(
            self._source, self._termination_native_callback, None)

    def set_error_callback(self, callback):
        self._error_callback = callback

        def notify(_context, _code):
            with self._callback_condition:
                self._callbacks_active += 1
            try:
                current = self._error_callback
                if current is not None:
                    current("capture_error")
            finally:
                with self._callback_condition:
                    self._callbacks_active -= 1
                    self._callback_condition.notify_all()

        self._error_native_callback = self._ERROR_CALLBACK(notify)
        self._library.BHHeadlessSourceSetErrorCallback(
            self._source, self._error_native_callback, None)

    def _configure_functions(self):
        lib = self._library
        lib.BHHeadlessSourceCreate.argtypes = [ctypes.c_char_p]
        lib.BHHeadlessSourceCreate.restype = ctypes.c_void_p
        lib.BHHeadlessSourcePrepare.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_double, ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_size_t]
        lib.BHHeadlessSourcePrepare.restype = ctypes.c_int
        lib.BHHeadlessSourceStart.argtypes = [ctypes.c_void_p, self._FRAME_CALLBACK,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        lib.BHHeadlessSourceStart.restype = ctypes.c_int
        lib.BHHeadlessSourceSetTerminationCallback.argtypes = [ctypes.c_void_p,
            self._TERMINATION_CALLBACK, ctypes.c_void_p]
        lib.BHHeadlessSourceSetErrorCallback.argtypes = [ctypes.c_void_p,
            self._ERROR_CALLBACK, ctypes.c_void_p]
        lib.BHHeadlessSourceRequestKeyframe.argtypes = [ctypes.c_void_p]
        lib.BHHeadlessSourceRequestKeyframe.restype = ctypes.c_int
        lib.BHHeadlessSourceStopCapture.argtypes = [ctypes.c_void_p]
        lib.BHHeadlessSourceInvalidateEncoder.argtypes = [ctypes.c_void_p]
        lib.BHHeadlessSourceClearBuffers.argtypes = [ctypes.c_void_p]
        lib.BHHeadlessSourceDestroyDisplay.argtypes = [ctypes.c_void_p]
        lib.BHHeadlessSourceDestroyDisplay.restype = ctypes.c_int
        lib.BHHeadlessSourceDestroy.argtypes = [ctypes.c_void_p]

    @staticmethod
    def _receipt(buffer, status, operation):
        if status:
            raise RuntimeError(f"native headless {operation} failed ({status})")
        try:
            value = json.loads(buffer.value.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise RuntimeError(f"native headless {operation} returned invalid receipt") from error
        if not isinstance(value, dict):
            raise RuntimeError(f"native headless {operation} returned invalid receipt")
        return value

    def prepare(self, mode):
        if not self._allow_create:
            raise ValueError("native virtual-display creation is disabled outside mini acceptance")
        mode = validate_mode(mode)
        codec = {"h264": 0, "hevc": 1}[mode["codec"]]
        receipt = ctypes.create_string_buffer(4096)
        status = self._library.BHHeadlessSourcePrepare(
            self._source, mode["width"], mode["height"], mode["scale"],
            float(mode["cadence"]), codec, 1, receipt, len(receipt))
        result = self._receipt(receipt, status, "prepare")
        self._prepared = (mode, result)
        return result

    def start_capture(self, display_id, mode, on_frame):
        if self._prepared is None or self._prepared[0] != mode \
                or self._prepared[1].get("display_id") != display_id:
            raise ValueError("capture must use the currently owned exact display")
        self._frame_callback = on_frame

        def deliver(_context, data, length, captured_ns, keyframe):
            with self._callback_condition:
                self._callbacks_active += 1
            try:
                current = self._frame_callback
                if not data or length == 0 or current is None:
                    return
                encoded = {"annexb": ctypes.string_at(data, length), "keyframe": bool(keyframe)}
                current(encoded, int(captured_ns))
            finally:
                with self._callback_condition:
                    self._callbacks_active -= 1
                    self._callback_condition.notify_all()

        self._callback = self._FRAME_CALLBACK(deliver)
        receipt = ctypes.create_string_buffer(4096)
        status = self._library.BHHeadlessSourceStart(
            self._source, self._callback, None, receipt, len(receipt))
        return self._receipt(receipt, status, "capture start")

    def request_keyframe(self):
        return bool(self._source and self._library.BHHeadlessSourceRequestKeyframe(self._source) == 0)

    @staticmethod
    def encode(frame, mode):
        if (not isinstance(frame, dict) or not isinstance(frame.get("annexb"), bytes)
                or type(frame.get("keyframe")) is not bool):
            raise ValueError("native callback did not provide a complete Annex-B access unit")
        if len(frame["annexb"]) > mode["max_access_unit"]:
            raise ValueError("native access unit exceeds the negotiated bound")
        return frame

    def stop_capture(self):
        if self._source:
            self._library.BHHeadlessSourceStopCapture(self._source)

    def invalidate_encoder(self):
        if self._source:
            self._library.BHHeadlessSourceInvalidateEncoder(self._source)

    def clear_buffers(self):
        with self._callback_condition:
            self._callback_condition.wait_for(lambda: self._callbacks_active == 0)
            self._frame_callback = None
            self._callback = None
        if self._source:
            self._library.BHHeadlessSourceClearBuffers(self._source)

    def destroy_display(self):
        if not self._source:
            return True
        removed = self._library.BHHeadlessSourceDestroyDisplay(self._source) == 0
        if removed:
            with self._callback_condition:
                self._callback_condition.wait_for(lambda: self._callbacks_active == 0)
                self._termination_callback = None
                self._termination_native_callback = None
                self._error_callback = None
                self._error_native_callback = None
            self._library.BHHeadlessSourceSetTerminationCallback(self._source, None, None)
            self._library.BHHeadlessSourceSetErrorCallback(self._source, None, None)
            self._prepared = None
        return removed

    def close(self):
        if self._source:
            self.stop_capture()
            self.invalidate_encoder()
            self.clear_buffers()
            self.destroy_display()
            self._library.BHHeadlessSourceDestroy(self._source)
            self._source = None
            self._prepared = None


class HeadlessSource:
    """Capture only an owned virtual display and fence every callback to its session."""

    def __init__(self, grants, native, *, on_state=None):
        self._grants = grants
        self._native = native
        self._on_state = on_state
        self._lock = threading.RLock()
        self._callback_condition = threading.Condition(self._lock)
        self._generation = 0
        self._prepared = None
        self._channel = None
        self._state = "stopped"
        self._frame = 0
        self._pending_frames = []
        self._state_serial = 0
        self._safety_state = {"serial": 0, "state": "stopped", "safe": False,
                              "reason": "stopped"}
        self._cleanup_ok = True
        self._callbacks_active = 0
        self._starts_active = 0
        self._callback_threads = set()
        self._cleanup_done = threading.Event()
        self._cleanup_done.set()
        self._keyframe_request_lock = threading.Lock()
        self._keyframe_request_pending = False
        self._keyframe_worker_running = False
        set_termination_callback = getattr(native, "set_termination_callback", None)
        if callable(set_termination_callback):
            set_termination_callback(lambda reason: self.stop(reason, wait=False))
        set_error_callback = getattr(native, "set_error_callback", None)
        if callable(set_error_callback):
            set_error_callback(lambda reason: self.stop(reason, wait=False))

    @property
    def safety_state(self):
        with self._lock:
            return copy.deepcopy(self._safety_state)

    @property
    def cleanup_ok(self):
        with self._lock:
            return self._cleanup_ok

    @property
    def prepared_binding(self):
        with self._lock:
            if self._state not in ("prepared", "starting", "live") or self._prepared is None:
                return None
            mode, _, _, measured, _ = self._prepared
            return {"display_id": str(measured["display_id"]),
                    "generation": measured["generation"], "mode": copy.deepcopy(mode)}

    def set_state_callback(self, callback):
        if callback is not None and not callable(callback):
            raise TypeError("source state callback must be callable or None")
        with self._lock:
            self._on_state = callback


    def authorise_viewer(self, viewer_id, *, attended, local_session=True):
        self._grants.authorise(viewer_id, attended=attended, local_session=local_session)

    def prepare(self, mode, viewer_id, *, locally_approved, authorisation_context):
        if not isinstance(authorisation_context, dict):
            return False
        if (locally_approved is not True or not self._grants.permits(viewer_id)
                or authorisation_context.get("logged_in") is not True
                or authorisation_context.get("unlocked") is not True
                or authorisation_context.get("paused") is not False
                or not _identity(authorisation_context.get("session_id"))):
            return False
        try:
            mode = validate_mode(mode)
        except (TypeError, ValueError):
            return False
        with self._lock:
            if self._state == "paused" and self._prepared is not None:
                if not self._cleanup_done.is_set():
                    return False
                saved_mode, saved_viewer, saved_session, measured, _ = self._prepared
                if (mode != saved_mode or viewer_id != saved_viewer
                        or authorisation_context["session_id"] != saved_session):
                    return False
                self._generation += 1
                self._prepared = (saved_mode, saved_viewer, saved_session, measured,
                                  self._generation)
                self._state = "prepared"
                self._frame = 0
                self._pending_frames = []
                return True
            if self._state != "stopped":
                return False
            measured = self._native.prepare(mode)
            if not self._exact_measurement(measured, mode):
                self._native.destroy_display()
                return False
            self._generation += 1
            self._prepared = (mode, viewer_id, authorisation_context["session_id"], measured,
                              self._generation)
            self._state = "prepared"
            self._frame = 0
            self._pending_frames = []
            return True

    @staticmethod
    def _exact_measurement(measured, mode):
        return (isinstance(measured, dict) and measured.get("owned") is True
                and measured.get("pixel_width") == mode["width"]
                and measured.get("pixel_height") == mode["height"]
                and measured.get("point_pixel_scale") == mode["scale"]
                and measured.get("point_width") == mode["width"] / mode["scale"]
                and measured.get("point_height") == mode["height"] / mode["scale"]
                and measured.get("refresh_hz") == mode["cadence"]
                and measured.get("mirrored") is False
                and isinstance(measured.get("display_id"), int)
                and measured["display_id"] > 0
                and isinstance(measured.get("generation"), int)
                and measured["generation"] > 0)

    def start(self, channel):
        failure = None
        safety_state = None
        pending = []
        with self._lock:
            if self._state != "prepared" or not callable(getattr(channel, "send_access_unit", None)):
                return False
            mode, _, _, measured, generation = self._prepared
            self._channel = channel
            self._state = "starting"
            self._starts_active += 1
        try:
            capture = self._native.start_capture(
                measured["display_id"], mode,
                lambda frame, captured_ns: self._on_frame(generation, frame, captured_ns))
        except Exception:
            capture = None
            failure = "capture_failed"
        with self._lock:
            self._starts_active -= 1
            self._callback_condition.notify_all()
            if self._generation != generation or self._state != "starting":
                self._pending_frames.clear()
                return False
            if failure is None and (not isinstance(capture, dict)
                    or capture.get("pixel_width") != mode["width"]
                    or capture.get("pixel_height") != mode["height"]
                    or capture.get("point_pixel_scale") != mode["scale"]):
                failure = "capture_scale_mismatch"
            if failure is None:
                self._state = "live"
                pending, self._pending_frames = self._pending_frames, []
                self._state_serial += 1
                self._safety_state = {"serial": self._state_serial, "state": "live",
                                      "safe": True, "reason": "ready"}
                safety_state = copy.deepcopy(self._safety_state)
        if failure is not None:
            self.stop(failure)
            return False
        if callable(self._on_state):
            try:
                self._on_state(safety_state)
            except Exception:
                self.stop("state_delivery_failed")
                return False
        for frame, captured_ns in pending:
            self._on_frame(generation, frame, captured_ns)
        self.request_keyframe()
        return True

    def replace_channel(self, channel):
        if not callable(getattr(channel, "send_access_unit", None)):
            return False
        with self._lock:
            if self._state != "live":
                return False
            self._channel = channel
            return True

    def request_keyframe(self):
        with self._lock:
            if self._state != "live":
                return False
        if not callable(getattr(self._native, "request_keyframe", None)):
            return False
        with self._keyframe_request_lock:
            self._keyframe_request_pending = True
            if self._keyframe_worker_running:
                return True
            self._keyframe_worker_running = True
        threading.Thread(target=self._run_keyframe_requests,
                         name="headless-keyframe-request", daemon=True).start()
        return True

    def _run_keyframe_requests(self):
        while True:
            with self._keyframe_request_lock:
                if not self._keyframe_request_pending:
                    self._keyframe_worker_running = False
                    return
                self._keyframe_request_pending = False
            with self._lock:
                live = self._state == "live"
            if live:
                try:
                    self._native.request_keyframe()
                except Exception:
                    pass

    def _on_frame(self, generation, frame, captured_ns):
        invalid = False
        thread_id = threading.get_ident()
        with self._lock:
            if generation != self._generation:
                return False
            self._callbacks_active += 1
            self._callback_threads.add(thread_id)
            try:
                if self._state == "starting":
                    if len(self._pending_frames) < 2:
                        self._pending_frames.append((frame, captured_ns))
                    return False
                if self._state != "live":
                    return False
                mode = self._prepared[0]
                try:
                    encoded = self._native.encode(frame, mode)
                except Exception:
                    encoded = None
                if (not isinstance(encoded, dict) or not isinstance(encoded.get("annexb"), bytes)
                        or not encoded["annexb"] or len(encoded["annexb"]) > mode["max_access_unit"]
                        or type(encoded.get("keyframe")) is not bool
                        or type(captured_ns) is not int or captured_ns < 0):
                    invalid = True
                else:
                    self._frame += 1
                    try:
                        sent = self._channel.send_access_unit(
                            self._frame, captured_ns, encoded["annexb"],
                            keyframe=encoded["keyframe"])
                        if sent is False:
                            invalid = "dropped"
                        else:
                            return sent
                    except Exception:
                        invalid = True
            finally:
                self._callbacks_active -= 1
                self._callback_threads.discard(thread_id)
                if self._callbacks_active == 0:
                    self._callback_condition.notify_all()
        if invalid == "dropped":
            self.request_keyframe()
            return False
        if invalid:
            self.stop("encode_failed", wait=False)
        return False

    def session_changed(self, session_id):
        with self._lock:
            changed = self._prepared is not None and session_id != self._prepared[2]
        if changed:
            self.stop("session_changed")

    def session_locked(self):
        self.stop("locked")

    def logged_out(self):
        self.stop("logged_out")

    def paused(self):
        self.pause_visit()

    def pause_visit(self):
        return self.stop("paused", keep_display=True)

    def revoke_viewer(self, viewer_id, *, attended, local_session=True):
        self._grants.revoke(viewer_id, attended=attended, local_session=local_session)
        with self._lock:
            selected = self._prepared is not None and self._prepared[1] == viewer_id
        if selected:
            self.stop("revoked")

    def stop(self, reason="stopped", *, wait=True, keep_display=False):
        thread_id = threading.get_ident()
        in_frame_callback = thread_id in self._callback_threads
        with self._lock:
            if self._state == "stopped" or (keep_display and self._state == "paused"):
                cleanup_done = self._cleanup_done
                should_publish = False
            else:
                self._state = "paused" if keep_display else "stopped"
                self._generation += 1
                self._channel = None
                self._pending_frames.clear()
                if not keep_display:
                    self._prepared = None
                state = reason if reason in ("locked", "paused", "revoked") else "stopped"
                self._state_serial += 1
                self._safety_state = {"serial": self._state_serial, "state": state,
                                      "safe": False, "reason": reason[:64]}
                safety_state = copy.deepcopy(self._safety_state)
                self._cleanup_done.clear()
                cleanup_done = self._cleanup_done
                should_publish = True
                threading.Thread(target=self._cleanup_native, args=(cleanup_done, not keep_display),
                                 name="headless-source-cleanup", daemon=True).start()
        if should_publish and callable(self._on_state):
            try:
                self._on_state(safety_state)
            except Exception:
                pass
        with self._lock:
            startup_active = self._starts_active > 0
        if wait and not in_frame_callback and not startup_active:
            cleanup_done.wait()
        return self._cleanup_ok if cleanup_done.is_set() else False

    def _cleanup_native(self, cleanup_done, destroy_display):
        with self._callback_condition:
            self._callback_condition.wait_for(
                lambda: self._callbacks_active == 0 and self._starts_active == 0)
        cleanup_ok = True
        operations = [self._native.stop_capture, self._native.invalidate_encoder,
                      self._native.clear_buffers]
        if destroy_display:
            operations.append(self._native.destroy_display)
        for operation in operations:
            try:
                result = operation()
                cleanup_ok = cleanup_ok and result is not False
            except Exception:
                cleanup_ok = False
        with self._lock:
            self._cleanup_ok = cleanup_ok
        cleanup_done.set()
