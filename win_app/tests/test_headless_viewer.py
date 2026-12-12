import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import headless_viewer


MODE = {
    "width": 1920, "height": 1080,
    "visible": {"x": 0, "y": 0, "width": 1920, "height": 1080},
    "scale": 1, "codec": "hevc", "profile": "main", "level": "5.1", "cadence": 60,
    "rate_bps": 20_000_000, "max_access_unit": 4 * 1024 * 1024,
    "colour": "bt709-sdr420-8",
}


class FakeNative:
    def __init__(self, events):
        self.events = events
        self.decode_result = {"decoded_idr": True, "gpu_complete": True}
        self.transition_complete = False

    def prepare(self, mode, output_id, departure_edge):
        self.events.append(("prepare", output_id, departure_edge))
        return True

    def submit_access_unit(self, payload, keyframe, timestamp):
        self.events.append(("submit", payload, keyframe, timestamp))
        return dict(self.decode_result)

    def open(self):
        self.events.append(("open",))
        return True

    def close(self, immediate):
        self.events.append(("close", immediate))
        self.transition_complete = immediate

    def finish_close(self):
        self.events.append(("finish_close",))


class HeadlessViewerTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.native = FakeNative(self.events)
        self.viewer = headless_viewer.HeadlessViewer(
            self.native, release_input=lambda: self.events.append(("release",)))

    def test_open_waits_for_decoded_idr_and_gpu_completion(self):
        self.assertTrue(self.viewer.prepare(MODE, "display-1", "right", decoded_stream="visit-1"))
        self.assertFalse(self.viewer.open())
        self.native.decode_result = {"decoded_idr": False, "gpu_complete": True}
        self.assertTrue(self.viewer.submit_access_unit(b"frame", keyframe=True, timestamp=10,
                                                       binding_token="visit-1"))
        self.assertFalse(self.viewer.first_frame_ready)
        self.native.decode_result = {"decoded_idr": True, "gpu_complete": False}
        self.assertFalse(self.viewer.submit_access_unit(b"idr", keyframe=True, timestamp=11,
                                                        binding_token="visit-1"))
        self.assertFalse(self.viewer.first_frame_ready)
        self.native.decode_result = {"decoded_idr": True, "gpu_complete": True}
        self.assertTrue(self.viewer.submit_access_unit(b"idr2", keyframe=True, timestamp=12,
                                                       binding_token="visit-1"))
        self.assertTrue(self.viewer.first_frame_ready)
        self.assertTrue(self.viewer.open())
        self.assertEqual(self.events[-1], ("open",))

    def test_stale_binding_and_non_keyframe_cannot_mark_viewer_ready(self):
        self.viewer.prepare(MODE, "display-1", "right", decoded_stream="new-visit")
        self.assertFalse(self.viewer.submit_access_unit(b"idr", keyframe=True, timestamp=10,
                                                        binding_token="old-visit"))
        self.assertFalse(self.viewer.submit_access_unit(b"frame", keyframe=False, timestamp=10,
                                                        binding_token="new-visit"))
        self.assertFalse(self.viewer.first_frame_ready)

    def test_access_unit_limit_counts_bytes_for_typed_and_multidimensional_views(self):
        self.viewer.prepare(dict(MODE, max_access_unit=8), "display-1", "right")
        for payload in (memoryview(bytes(16)).cast("I"),
                        memoryview(bytes(16)).cast("B", shape=(2, 8))):
            with self.subTest(format=payload.format, shape=payload.shape):
                self.assertFalse(self.viewer.submit_access_unit(payload, keyframe=True, timestamp=10))
        self.assertEqual(self.native.events, [("prepare", "display-1", "right")])
        self.assertTrue(self.viewer.submit_access_unit(memoryview(bytes(8)).cast("I"),
                                                       keyframe=True, timestamp=11))
        self.assertEqual(self.native.events[-1][1], bytes(8))

    def test_scalar_view_is_normalised_and_released_view_fails_closed(self):
        self.viewer.prepare(dict(MODE, max_access_unit=8), "display-1", "right")
        scalar = memoryview(bytes(4)).cast("I", shape=())
        self.assertTrue(self.viewer.submit_access_unit(scalar, keyframe=True, timestamp=10))
        released = memoryview(b"frame")
        released.release()
        before = list(self.native.events)
        self.assertFalse(self.viewer.submit_access_unit(released, keyframe=True, timestamp=11))
        self.assertEqual(self.native.events, before)

    def test_close_releases_input_before_native_close_animation(self):
        self.viewer.prepare(MODE, "display-1", "right", decoded_stream="visit-1")
        self.viewer.close("departure")
        self.assertEqual(self.events[-2:], [("release",), ("close", False)])
        self.assertFalse(self.viewer.transition_complete)
        self.native.transition_complete = True
        self.assertTrue(self.viewer.transition_complete)
        self.assertEqual(self.events[-1], ("finish_close",))

    def test_emergency_release_is_synchronous_and_idempotent(self):
        self.viewer.prepare(MODE, "display-1", "right", decoded_stream="visit-1")
        self.viewer.emergency_release()
        self.viewer.emergency_release()
        self.assertEqual(self.events[-2:], [("release",), ("close", True)])
        self.assertTrue(self.viewer.transition_complete)

    def test_emergency_release_promotes_a_graceful_close_without_releasing_twice(self):
        self.viewer.prepare(MODE, "display-1", "right", decoded_stream="visit-1")
        self.viewer.close("return")
        self.viewer.emergency_release()
        self.assertEqual(self.events, [("prepare", "display-1", "right"),
                                       ("release",), ("close", False), ("close", True)])
        self.assertTrue(self.viewer.transition_complete)

    def test_prepare_rejects_invalid_mode_before_native_side_effects(self):
        invalid = dict(MODE, scale=3)
        self.assertFalse(self.viewer.prepare(invalid, "display-1", "right"))
        self.assertEqual(self.native.events, [])

    def test_bundled_windows_runtime_sets_plugin_search_and_retains_dll_handles(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "gst-bin").mkdir()
            (root / "gst-plugins").mkdir()
            scanner = root / "gst-bin" / "gst-plugin-scanner.exe"
            scanner.touch()
            with patch.object(headless_viewer.sys, "platform", "win32"), \
                 patch.object(headless_viewer.os, "add_dll_directory", create=True) as add_dll_directory, \
                 patch.dict(headless_viewer.os.environ, {}, clear=True):
                handles = headless_viewer._prepare_gstreamer_runtime(root)
                add_dll_directory.assert_any_call(str(root / "gst-bin"))
                add_dll_directory.assert_any_call(str(root / "gst-plugins"))
                add_dll_directory.assert_any_call(str(root))
                self.assertEqual(headless_viewer.os.environ["GST_PLUGIN_PATH"], str(root / "gst-plugins"))
                self.assertEqual(headless_viewer.os.environ["GST_PLUGIN_SCANNER"], str(scanner))
                self.assertTrue(headless_viewer.os.environ["PATH"].startswith(
                    str(root / "gst-bin") + headless_viewer.os.pathsep))
                self.assertEqual(handles, [add_dll_directory.return_value] * 3)


if __name__ == "__main__":
    unittest.main()
