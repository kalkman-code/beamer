"""Headless viewer facade contract."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import headless_viewer


MODE = {
    "width": 1920,
    "height": 1080,
    "visible": {"x": 0, "y": 0, "width": 1920, "height": 1080},
    "scale": 1,
    "codec": "hevc",
    "profile": "main",
    "level": "5.1",
    "cadence": 60,
    "rate_bps": 20_000_000,
    "max_access_unit": 4 * 1024 * 1024,
    "colour": "bt709-sdr420-8",
}


class FakeNative:
    def __init__(self, events):
        self.events = events
        self.decode_result = {"decoded_idr": True, "gpu_complete": True}
        self.transition_complete = True

    def prepare(self, mode, output_id, departure_edge):
        self.events.append(("prepare", output_id, departure_edge))
        return True

    def submit_access_unit(self, payload, keyframe, timestamp):
        self.events.append(("submit", payload, keyframe, timestamp))
        return dict(self.decode_result)

    def open(self):
        self.events.append(("open",))
        self.transition_complete = False
        return True

    def close(self, immediate):
        self.events.append(("close", immediate))


class HeadlessViewerTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.native = FakeNative(self.events)
        self.viewer = headless_viewer.HeadlessViewer(
            self.native, release_input=lambda: self.events.append(("release",)))

    def test_open_waits_for_decoded_idr_gpu_completion(self):
        self.assertTrue(self.viewer.prepare(MODE, "display-1", "right"))
        self.assertFalse(self.viewer.open())
        self.assertNotIn(("open",), self.native.events)

        self.assertTrue(self.viewer.submit_access_unit(b"\x00\x00\x00\x01\x26", keyframe=True,
                                                       timestamp=10.0))
        self.assertTrue(self.viewer.first_frame_ready)
        self.assertTrue(self.viewer.open())
        self.assertEqual(self.native.events[-1], ("open",))

    def test_non_keyframe_or_incomplete_gpu_frame_never_opens(self):
        self.viewer.prepare(MODE, "display-1", "right")
        self.native.decode_result = {"decoded_idr": True, "gpu_complete": False}
        self.assertFalse(self.viewer.submit_access_unit(b"frame", keyframe=False, timestamp=10.0))
        self.assertFalse(self.viewer.first_frame_ready)
        self.assertFalse(self.viewer.open())

    def test_frame_from_another_visit_binding_is_rejected(self):
        self.viewer.prepare(MODE, "display-1", "right", decoded_stream="visit-a")
        self.assertFalse(self.viewer.submit_access_unit(
            b"frame", keyframe=True, timestamp=10.0, binding_token="visit-b"))
        self.assertEqual(self.native.events, [("prepare", "display-1", "right")])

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

    def test_transition_completion_follows_native_display_link(self):
        self.viewer.prepare(MODE, "display-1", "right")
        self.viewer.submit_access_unit(b"\x00\x00\x00\x01\x26", keyframe=True, timestamp=10.0)
        self.assertTrue(self.viewer.open())
        self.assertFalse(self.viewer.transition_complete)
        self.native.transition_complete = True
        self.assertTrue(self.viewer.transition_complete)

    def test_close_releases_input_before_native_window_close(self):
        self.viewer.prepare(MODE, "display-1", "right")
        self.events.clear()
        self.viewer.close("departure")
        self.assertEqual(self.events, [("release",), ("close", False)])
        self.assertEqual(self.native.events[-1], ("close", False))

    def test_emergency_release_is_synchronous_and_idempotent(self):
        self.viewer.prepare(MODE, "display-1", "right")
        self.events.clear()
        self.viewer.emergency_release()
        self.viewer.emergency_release()
        self.assertEqual(self.events, [("release",), ("close", True)])
        self.assertEqual(self.native.events[-1], ("close", True))

    def test_emergency_release_promotes_pending_animated_close(self):
        self.viewer.prepare(MODE, "display-1", "right")
        self.events.clear()
        self.viewer.close("return")
        self.viewer.emergency_release()
        self.assertEqual(self.events, [("release",), ("close", False), ("close", True)])

    def test_prepare_rejects_invalid_mode_before_native_side_effects(self):
        invalid = dict(MODE, scale=3)
        self.assertFalse(self.viewer.prepare(invalid, "display-1", "right"))
        self.assertEqual(self.native.events, [])

    def test_native_prepare_accepts_physical_output_taller_than_safe_mode(self):
        native = object.__new__(headless_viewer.NativeViewer)
        native.prepare = mock.Mock(return_value=True)
        viewer = headless_viewer.HeadlessViewer(native, release_input=lambda: None)
        output = {"display_id": 42, "width": 3456, "height": 2234, "generation": 1}
        mode = dict(MODE, width=3456, height=2170,
                    visible={"x": 0, "y": 0, "width": 3456, "height": 2170}, scale=2,
                    level="5.2")
        self.assertTrue(viewer.prepare(mode, "display-1", "right", output=output))
        native.prepare.assert_called_once_with(mode, "display-1", "right", output=output)


if __name__ == "__main__":
    unittest.main()
