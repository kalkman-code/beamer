import json
import os
import ctypes
import tempfile
import threading
import unittest
from unittest import mock
from core.tests import made_up_time, waiting

try:
    from core import headless_source
except ImportError:
    headless_source = None


MODE = {
    "width": 1920, "height": 1080, "scale": 1, "cadence": 60,
    "codec": "hevc", "profile": "main", "level": "4.1",
    "rate_bps": 12_000_000, "max_access_unit": 1_048_576,
    "colour": "bt709-sdr420-8",
    "visible": {"x": 0, "y": 0, "width": 1920, "height": 1080},
}
MODE_2X = dict(MODE, width=3840, height=2160, scale=2, level="5.2",
               visible={"x": 0, "y": 0, "width": 3840, "height": 2160})


class FakeDisplay:
    def __init__(self):
        self.display_id = 77
        self.generation = 1
        self.prepared = []
        self.destroyed = False
        self.capture_stopped = False
        self.encoder_invalidated = False
        self.buffers_cleared = False
        self.termination_callback = lambda: None
        self.error_callback = lambda _reason: None
        self.cleanup_complete = threading.Event()
        self.callback_active = False
        self.callback_thread = None
        self.callback_quiesced = threading.Event()
        self.callback_quiesced.set()
        self.stop_during_frame_callback = False
        self.keyframe_requests = 0
        self.keyframe_requested = threading.Event()
        self.cleanup_started = threading.Event()
        self.allow_cleanup = threading.Event()
        self.start_entered = threading.Event()
        self.release_start = threading.Event()

    def set_termination_callback(self, callback):
        self.termination_callback = callback

    def set_error_callback(self, callback):
        self.error_callback = callback

    def signal_termination(self):
        self.termination_callback("display_lost")

    def signal_capture_error(self, reason="capture_error"):
        self.error_callback(reason)

    def prepare(self, mode):
        self.prepared.append(mode)
        return {"owned": True, "display_id": self.display_id, "generation": self.generation,
                "pixel_width": mode["width"], "pixel_height": mode["height"],
                "point_width": mode["width"] / mode["scale"],
                "point_height": mode["height"] / mode["scale"],
                "point_pixel_scale": mode["scale"],
                "refresh_hz": mode["cadence"], "mirrored": False}

    def start_capture(self, display_id, mode, on_frame):
        def deliver(frame, captured_ns):
            self.callback_quiesced.clear()
            self.callback_thread = threading.get_ident()
            self.callback_active = True
            try:
                return on_frame(frame, captured_ns)
            finally:
                self.callback_active = False
                self.callback_thread = None
                self.callback_quiesced.set()
        self.capture_callback = deliver
        self.capture_display = display_id
        self.capture_mode = mode
        if getattr(self, "block_start", False):
            self.start_entered.set()
            self.release_start.wait(2)
        if getattr(self, "frame_during_start", False):
            on_frame(b"synthetic-first-frame", 9)
        return {"pixel_width": mode["width"], "pixel_height": mode["height"],
                "point_pixel_scale": getattr(self, "capture_scale", mode["scale"])}

    def encode(self, frame, mode):
        self.encoded = getattr(self, "encoded", []) + [(frame, mode)]
        return getattr(self, "encode_result", {"annexb": b"\x00\x00\x00\x01\x26\x01idr",
                                                 "keyframe": True})

    def request_keyframe(self):
        self.keyframe_requests += 1
        self.keyframe_requested.set()
        return True

    def stop_capture(self):
        self.cleanup_started.set()
        if self.callback_thread == threading.get_ident():
            self.stop_during_frame_callback = True
            return
        # Native stopCapture/CompleteFrames drain callbacks before releasing their resources.
        if not self.callback_quiesced.wait(2):
            self.stop_during_frame_callback = True
            raise TimeoutError("native callback drain timed out")
        self.capture_stopped = True
        self.stop_during_frame_callback = self.callback_active
        if getattr(self, "block_cleanup", False):
            self.allow_cleanup.wait(2)
        callback = getattr(self, "callback_on_stop", None)
        if callback:
            worker = threading.Thread(target=callback)
            worker.start()
            worker.join(1)
            self.stop_callback_blocked = worker.is_alive()

    def invalidate_encoder(self):
        self.encoder_invalidated = True

    def clear_buffers(self):
        self.buffers_cleared = True
        self.cleanup_complete.set()

    def destroy_display(self):
        self.destroyed = True
        self.cleanup_complete.set()


class FakeMedia:
    def __init__(self):
        self.frames = []
        self.revoked = False
        self.accept_frames = True

    def send_access_unit(self, frame, captured_ns, payload, *, keyframe):
        self.frames.append((frame, captured_ns, payload, keyframe))
        return self.accept_frames


class FakeCFunction:
    def __init__(self, function):
        self.function = function

    def __call__(self, *args):
        return self.function(*args)


class FakeCtypesLibrary:
    def __init__(self):
        self.mode = None
        self.callback = None
        self.context = None
        self._sample_buffer = None
        self.termination_callback = None
        self.error_callback = None
        self.keyframe_requested = False
        self.BHHeadlessSourceCreate = FakeCFunction(lambda _path: 123)
        self.BHHeadlessSourcePrepare = FakeCFunction(self.prepare)
        self.BHHeadlessSourceStart = FakeCFunction(self.start)
        self.BHHeadlessSourceSetTerminationCallback = FakeCFunction(self.set_termination)
        self.BHHeadlessSourceSetErrorCallback = FakeCFunction(self.set_error)
        self.BHHeadlessSourceRequestKeyframe = FakeCFunction(self.request_keyframe)
        self.BHHeadlessSourceStopCapture = FakeCFunction(lambda _source: None)
        self.BHHeadlessSourceInvalidateEncoder = FakeCFunction(lambda _source: None)
        self.BHHeadlessSourceClearBuffers = FakeCFunction(lambda _source: None)
        self.BHHeadlessSourceDestroyDisplay = FakeCFunction(lambda _source: 0)
        self.BHHeadlessSourceDestroy = FakeCFunction(lambda _source: None)

    def set_termination(self, _source, callback, context):
        self.termination_callback = (callback, context)

    def set_error(self, _source, callback, context):
        self.error_callback = (callback, context)

    def request_keyframe(self, _source):
        self.keyframe_requested = True
        return 0

    @staticmethod
    def write_receipt(buffer, capacity, record):
        payload = json.dumps(record).encode() + b"\0"
        if len(payload) > capacity:
            return False
        ctypes.memmove(buffer, payload, len(payload))
        return True

    def prepare(self, _source, width, height, scale, cadence, codec, allow_create, buffer, capacity):
        if allow_create != 1:
            return 8
        self.mode = (width, height, scale, cadence, codec)
        return 0 if self.write_receipt(buffer, capacity, {
            "owned": True, "display_id": 77, "generation": 3,
            "pixel_width": width, "pixel_height": height,
            "point_width": width / scale, "point_height": height / scale,
            "point_pixel_scale": scale, "refresh_hz": cadence, "mirrored": False,
        }) else 9

    def start(self, _source, callback, context, buffer, capacity):
        self.callback, self.context = callback, context
        payload = b"\x00\x00\x00\x01\x26\x01synthetic-idr"
        self._sample_buffer = ctypes.create_string_buffer(payload)
        pointer = ctypes.cast(self._sample_buffer, ctypes.POINTER(ctypes.c_uint8))
        callback(context, pointer, len(payload), 123456, 1)
        width, height, scale, _cadence, _codec = self.mode
        return 0 if self.write_receipt(buffer, capacity, {
            "pixel_width": width, "pixel_height": height, "point_pixel_scale": scale,
        }) else 9


@made_up_time.each_test
class HeadlessSourceTests(unittest.TestCase):
    def test_source_controller_module_is_available(self):
        self.assertIsNotNone(headless_source, "headless source controller is missing")

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_lock_stops_capture_and_encoder_before_any_later_frame_is_sent(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("b" * 32, attended=True)
            display, media = FakeDisplay(), FakeMedia()
            source = headless_source.HeadlessSource(grants, display)
            context = {"logged_in": True, "unlocked": True, "paused": False, "session_id": "c" * 32}
            self.assertTrue(source.prepare(MODE, "b" * 32, locally_approved=True,
                                           authorisation_context=context))
            self.assertTrue(source.start(media))
            self.assertEqual(display.capture_display, 77)
            display.capture_callback(b"synthetic-nv12-frame", 10)
            self.assertEqual(media.frames, [(1, 10, b"\x00\x00\x00\x01\x26\x01idr", True)])

            source.session_locked()
            self.assertTrue(waiting.happened(display.cleanup_complete))
            display.capture_callback(b"late-frame-after-lock", 11)

            self.assertTrue(display.capture_stopped)
            self.assertTrue(display.encoder_invalidated)
            self.assertTrue(display.buffers_cleared)
            self.assertEqual(len(media.frames), 1)

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_only_an_attended_local_grant_survives_a_new_store_instance(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "viewers.json")
            store = headless_source.GrantStore(path)
            with self.assertRaises(ValueError):
                store.authorise("d" * 32, attended=False)
            store.authorise("e" * 32, attended=True)

            restored = headless_source.GrantStore(path)

            self.assertTrue(restored.permits("e" * 32))
            self.assertFalse(restored.permits("d" * 32))
            with open(path, encoding="utf-8") as grants_file:
                self.assertEqual(json.load(grants_file), {"version": 1, "viewers": ["e" * 32]})
            if os.name != "nt":
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

            restored.revoke("e" * 32, attended=True)
            self.assertFalse(headless_source.GrantStore(path).permits("e" * 32))

    def test_failed_save_cannot_grant_access_or_restore_revoked_access(self):
        with tempfile.TemporaryDirectory() as directory:
            store = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            with mock.patch.object(store, '_save', side_effect=OSError('synthetic save failure')):
                with self.assertRaises(OSError):
                    store.authorise("e" * 32, attended=True)
            self.assertFalse(store.permits("e" * 32))
            store.authorise("e" * 32, attended=True)
            with mock.patch.object(store, '_save', side_effect=OSError('synthetic save failure')):
                with self.assertRaises(OSError):
                    store.revoke("e" * 32, attended=True)
            self.assertFalse(store.permits("e" * 32))

    def test_failed_write_closes_and_removes_its_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            store = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            with mock.patch('core.headless_source.os.fsync', side_effect=OSError('synthetic flush failure')):
                with self.assertRaises(OSError):
                    store.authorise("e" * 32, attended=True)
            self.assertEqual(os.listdir(directory), [])
            self.assertFalse(store.permits("e" * 32))

    def test_untrusted_file_permissions_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "viewers.json")
            store = headless_source.GrantStore(path)
            store.authorise("e" * 32, attended=True)
            if os.name == 'nt':
                import win32security
                descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
                    'D:P(A;;FA;;;WD)', win32security.SDDL_REVISION_1)
                win32security.SetNamedSecurityInfo(path, win32security.SE_FILE_OBJECT,
                    win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
                    None, None, descriptor.GetSecurityDescriptorDacl(), None)
            else:
                os.chmod(path, 0o644)
            with self.assertRaises(ValueError):
                headless_source.GrantStore(path)

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_locked_or_unattended_start_does_not_create_a_display_or_open_capture(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            display = FakeDisplay()
            source = headless_source.HeadlessSource(grants, display)

            self.assertFalse(source.prepare(
                MODE, "f" * 32, locally_approved=True,
                authorisation_context={"logged_in": False, "unlocked": True,
                                       "paused": False, "session_id": "1" * 32}))
            self.assertEqual(display.prepared, [])

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_start_keeps_the_first_synchronous_capture_callback_after_stream_start(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display, media = FakeDisplay(), FakeMedia()
            display.frame_during_start = True
            source = headless_source.HeadlessSource(grants, display)
            context = {"logged_in": True, "unlocked": True, "paused": False, "session_id": "c" * 32}

            self.assertTrue(source.prepare(MODE_2X, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            self.assertTrue(source.start(media))

            self.assertEqual(len(media.frames), 1)
            self.assertEqual(media.frames[0][1:], (9, b"\x00\x00\x00\x01\x26\x01idr", True))

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_capture_scale_mismatch_closes_the_display_before_media_can_start(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display = FakeDisplay()
            display.capture_scale = 1
            source = headless_source.HeadlessSource(grants, display)
            context = {"logged_in": True, "unlocked": True, "paused": False, "session_id": "c" * 32}

            self.assertTrue(source.prepare(MODE_2X, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            self.assertFalse(source.start(FakeMedia()))

            self.assertTrue(display.capture_stopped)
            self.assertTrue(display.encoder_invalidated)
            self.assertTrue(display.destroyed)

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_live_and_lock_safety_states_advance_once_and_are_safe_only_while_live(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display, media, states = FakeDisplay(), FakeMedia(), []
            try:
                source = headless_source.HeadlessSource(grants, display, on_state=states.append)
            except TypeError:
                self.fail("headless source has no authenticated safety-state callback")
            context = {"logged_in": True, "unlocked": True, "paused": False, "session_id": "c" * 32}
            self.assertTrue(source.prepare(MODE, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            self.assertTrue(source.start(media))
            source.session_locked()

            self.assertEqual(states, [
                {"serial": 1, "state": "live", "safe": True, "reason": "ready"},
                {"serial": 2, "state": "locked", "safe": False, "reason": "locked"},
            ])
            self.assertEqual(source.safety_state, states[-1])

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_ctypes_adapter_passes_exact_mode_and_annexb_callbacks_without_gui_imports(self):
        adapter_type = getattr(headless_source, "CtypesMacAdapter", None)
        self.assertIsNotNone(adapter_type, "native ctypes binding is missing")
        library = FakeCtypesLibrary()
        adapter = adapter_type(library=library, allow_create=True)
        measured = adapter.prepare(MODE)
        frames = []
        capture = adapter.start_capture(77, MODE, lambda frame, stamp: frames.append((frame, stamp)))

        self.assertEqual(library.mode, (1920, 1080, 1, 60.0, 1))
        self.assertEqual(measured["display_id"], 77)
        self.assertEqual(capture, {"pixel_width": 1920, "pixel_height": 1080,
                                   "point_pixel_scale": 1})
        self.assertEqual(frames, [({"annexb": b"\x00\x00\x00\x01\x26\x01synthetic-idr",
                                   "keyframe": True}, 123456)])
        self.assertEqual(adapter.encode(frames[0][0], MODE), frames[0][0])
        self.assertTrue(adapter.destroy_display())
        adapter.close()

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_native_virtual_display_creation_is_denied_by_default_before_the_abi_call(self):
        library = FakeCtypesLibrary()
        adapter = headless_source.CtypesMacAdapter(library=library)

        with self.assertRaises(ValueError):
            adapter.prepare(MODE)

        self.assertIsNone(library.mode)
        adapter.close()

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_ctypes_capture_error_callback_reports_native_stream_failure(self):
        library = FakeCtypesLibrary()
        adapter = headless_source.CtypesMacAdapter(library=library, allow_create=True)
        errors = []
        adapter.set_error_callback(errors.append)

        callback, context = library.error_callback
        callback(context, -42)

        self.assertEqual(errors, ["capture_error"])
        adapter.close()

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_ctypes_adapter_exposes_native_keyframe_request(self):
        library = FakeCtypesLibrary()
        adapter = headless_source.CtypesMacAdapter(library=library, allow_create=True)

        self.assertTrue(adapter.request_keyframe())

        self.assertTrue(library.keyframe_requested)
        adapter.close()

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_lock_fence_releases_lifecycle_lock_before_waiting_for_native_callbacks(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display, media = FakeDisplay(), FakeMedia()
            source = headless_source.HeadlessSource(grants, display)
            context = {"logged_in": True, "unlocked": True, "paused": False, "session_id": "c" * 32}
            self.assertTrue(source.prepare(MODE, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            self.assertTrue(source.start(media))
            display.callback_on_stop = lambda: display.capture_callback(b"late-frame", 11)

            source.session_locked()

            self.assertFalse(display.stop_callback_blocked)
            self.assertEqual(len(media.frames), 0)

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_owned_virtual_display_termination_revokes_stream_and_reports_unsafe(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display, media, states = FakeDisplay(), FakeMedia(), []
            source = headless_source.HeadlessSource(grants, display, on_state=states.append)
            context = {"logged_in": True, "unlocked": True, "paused": False, "session_id": "c" * 32}
            self.assertTrue(source.prepare(MODE, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            self.assertTrue(source.start(media))

            display.signal_termination()
            self.assertTrue(waiting.happened(display.cleanup_complete))
            display.capture_callback(b"frame-after-display-removal", 19)

            self.assertTrue(display.capture_stopped)
            self.assertEqual(states[-1], {"serial": 2, "state": "stopped", "safe": False,
                                          "reason": "display_lost"})
            self.assertTrue(source.cleanup_ok)
            self.assertEqual(media.frames, [])

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_invalid_access_unit_revokes_immediately_and_defers_cleanup_until_callback_returns(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display, media = FakeDisplay(), FakeMedia()
            display.encode_result = {"annexb": b"", "keyframe": True}
            observations = []

            def state_changed(state):
                if not state["safe"]:
                    entered = display.cleanup_started.wait(2)
                    observations.append((entered, display.callback_active,
                                         display.encoder_invalidated,
                                         display.cleanup_complete.is_set()))

            source = headless_source.HeadlessSource(grants, display, on_state=state_changed)
            context = {"logged_in": True, "unlocked": True, "paused": False,
                       "session_id": "c" * 32}
            self.assertTrue(source.prepare(MODE, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            self.assertTrue(source.start(media))

            display.capture_callback(b"invalid-encoded-au", 20)
            self.assertTrue(waiting.happened(display.cleanup_complete))

            self.assertFalse(display.stop_during_frame_callback)
            self.assertEqual(media.frames, [])
            self.assertEqual(source.safety_state["safe"], False)
            self.assertEqual(observations, [(True, True, False, False)])

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_capture_error_callback_revokes_live_source_and_reports_unsafe(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display, media, states = FakeDisplay(), FakeMedia(), []
            source = headless_source.HeadlessSource(grants, display, on_state=states.append)
            context = {"logged_in": True, "unlocked": True, "paused": False,
                       "session_id": "c" * 32}
            self.assertTrue(source.prepare(MODE, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            self.assertTrue(source.start(media))

            display.signal_capture_error("stream_interrupted")
            self.assertTrue(waiting.happened(display.cleanup_complete))
            display.capture_callback(b"late-frame-after-capture-error", 21)

            self.assertFalse(source.safety_state["safe"])
            self.assertEqual(source.safety_state["reason"], "stream_interrupted")
            self.assertEqual(states[-1]["reason"], "stream_interrupted")
            self.assertEqual(media.frames, [])

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_source_requests_initial_and_recovery_keyframes_on_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display, media = FakeDisplay(), FakeMedia()
            source = headless_source.HeadlessSource(grants, display)
            context = {"logged_in": True, "unlocked": True, "paused": False,
                       "session_id": "c" * 32}
            self.assertTrue(source.prepare(MODE, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            self.assertTrue(source.start(media))
            self.assertTrue(waiting.happened(display.keyframe_requested))
            initial_requests = display.keyframe_requests

            media.accept_frames = False
            display.capture_callback(b"sample-after-dropped-au", 22)
            deadline = threading.Event()
            while display.keyframe_requests <= initial_requests and not deadline.wait(0.01):
                pass
            self.assertGreater(display.keyframe_requests, initial_requests)
            source.stop()

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_visit_pause_reuses_owned_display_and_channel_rebind_sends_to_new_epoch(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display, first_media, second_media = FakeDisplay(), FakeMedia(), FakeMedia()
            source = headless_source.HeadlessSource(grants, display)
            context = {"logged_in": True, "unlocked": True, "paused": False,
                       "session_id": "c" * 32}
            self.assertTrue(source.prepare(MODE, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            initial_binding = source.prepared_binding
            self.assertEqual(initial_binding["display_id"], "77")
            self.assertEqual(initial_binding["mode"], MODE)
            self.assertIsInstance(initial_binding["generation"], int)
            self.assertTrue(source.start(first_media))

            self.assertTrue(source.replace_channel(second_media))
            display.capture_callback(b"new-epoch-frame", 23)
            self.assertEqual(first_media.frames, [])
            self.assertEqual(len(second_media.frames), 1)
            display.cleanup_complete.clear()
            self.assertTrue(source.pause_visit())
            self.assertTrue(waiting.happened(display.cleanup_complete))
            self.assertFalse(display.destroyed)
            self.assertIsNone(source.prepared_binding)
            self.assertEqual(source.safety_state["state"], "paused")
            self.assertEqual(len(display.prepared), 1)

            display.cleanup_complete.clear()
            self.assertTrue(source.prepare(MODE, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            binding = source.prepared_binding
            self.assertEqual(binding["display_id"], "77")
            self.assertEqual(binding["mode"], MODE)
            self.assertIsInstance(binding["generation"], int)
            self.assertEqual(len(display.prepared), 1)
            self.assertTrue(source.start(second_media))
            self.assertTrue(source.stop())
            self.assertTrue(waiting.happened(display.cleanup_complete))
            self.assertTrue(display.destroyed)

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_registered_state_callback_receives_unsafe_state_while_native_cleanup_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display, media, states = FakeDisplay(), FakeMedia(), []
            display.block_cleanup = True
            source = headless_source.HeadlessSource(grants, display)
            source.set_state_callback(states.append)
            self.assertEqual(states, [])
            context = {"logged_in": True, "unlocked": True, "paused": False,
                       "session_id": "c" * 32}
            self.assertTrue(source.prepare(MODE, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            self.assertTrue(source.start(media))
            states.clear()

            stopping = threading.Thread(target=source.session_locked)
            stopping.start()
            self.assertTrue(waiting.happened(display.cleanup_started))
            self.assertTrue(states)
            self.assertEqual(states[-1]["safe"], False)
            self.assertEqual(states[-1]["state"], "locked")
            self.assertTrue(stopping.is_alive())
            self.assertFalse(display.cleanup_complete.is_set())

            display.allow_cleanup.set()
            waiting.ended(stopping)
            self.assertFalse(stopping.is_alive())

    @unittest.skipIf(headless_source is None, "controller module is not implemented yet")
    def test_blocked_native_start_does_not_block_safety_reads_observers_or_lock_stop(self):
        with tempfile.TemporaryDirectory() as directory:
            grants = headless_source.GrantStore(os.path.join(directory, "viewers.json"))
            grants.authorise("a" * 32, attended=True)
            display, media, states = FakeDisplay(), FakeMedia(), []
            display.block_start = True
            display.frame_during_start = True
            source = headless_source.HeadlessSource(grants, display)
            context = {"logged_in": True, "unlocked": True, "paused": False,
                       "session_id": "c" * 32}
            self.assertTrue(source.prepare(MODE, "a" * 32, locally_approved=True,
                                           authorisation_context=context))
            start_result = []
            starter = threading.Thread(target=lambda: start_result.append(source.start(media)))
            starter.start()
            self.assertTrue(waiting.happened(display.start_entered))

            state_read = threading.Event()
            observer_set = threading.Event()
            stop_returned = threading.Event()
            threading.Thread(target=lambda: (source.safety_state, state_read.set())).start()
            threading.Thread(target=lambda: (source.set_state_callback(states.append),
                                             observer_set.set())).start()
            threading.Thread(target=lambda: (source.stop("locked"), stop_returned.set())).start()
            responsive = (state_read.wait(0.5) and observer_set.wait(0.5)
                          and stop_returned.wait(0.5))
            unsafe_while_starting = source.safety_state["safe"] is False
            display.release_start.set()
            waiting.ended(starter)
            self.assertFalse(starter.is_alive())
            self.assertTrue(waiting.happened(display.cleanup_complete))

            self.assertTrue(responsive)
            self.assertTrue(unsafe_while_starting)
            self.assertEqual(start_result, [False])
            self.assertFalse(any(state["safe"] for state in states))
            self.assertEqual(media.frames, [])
            self.assertTrue(display.capture_stopped)
