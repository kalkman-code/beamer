import unittest
from unittest.mock import patch

from core import presenter_lens


class GeometryTests(unittest.TestCase):
    def test_crop_and_lens_fit_the_same_display_without_overlap(self):
        plan = presenter_lens.geometry((500, 400), [(0, 0, 1000, 800)])
        self.assertEqual(plan.source, (452, 352, 96, 96))
        self.assertEqual(plan.lens, (560, 304, 192, 192))
        self.assertFalse(presenter_lens.overlaps(plan.source, plan.lens))

    def test_negative_origin_and_corner_keep_both_rectangles_on_display(self):
        plan = presenter_lens.geometry((-1919, -199), [(-1920, -200, 1920, 1080)])
        self.assertEqual(plan.source, (-1920, -200, 96, 96))
        self.assertEqual(plan.lens, (-1812, -200, 192, 192))

    def test_invalid_zoom_pointer_and_tiny_screen_do_not_capture(self):
        for point, screens, options in [
                ((float('nan'), 1), [(0, 0, 1000, 800)], {}),
                ((1, 1), [(0, 0, 1000, 800)], {'zoom': True}),
                ((1, 1), [(0, 0, 1000, 800)], {'radius': 300}),
                ((1, 1), [(0, 0, 180, 180)], {}),
                ((500, 500), [(0, 0, 100, 100)], {})]:
            self.assertIsNone(presenter_lens.geometry(point, screens, **options))


class Capture:
    def __init__(self):
        self.enabled = False
        self.stopped = 0
        self.reads = []
        self.safe_now = True

    def set_enabled(self, value): self.enabled = value
    def available(self): return self.enabled
    def safe(self): return self.enabled and self.safe_now
    def capture(self, region):
        self.reads.append(region)
        return 'synthetic-frame'
    def stop(self):
        self.enabled = False
        self.stopped += 1


class Overlay:
    def __init__(self): self.frames, self.hidden = [], 0
    def locate(self): return (500, 400), [(0, 0, 1000, 800)]
    def prepare(self, plan): return True
    def present(self, frame, plan): self.frames.append((frame, plan)); return True
    def hide(self): self.hidden += 1
    def close(self): self.hide()


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.capture, self.overlay = Capture(), Overlay()
        self.work, self.callbacks = [], []
        self.lens = presenter_lens.Lens(
            lambda: self.capture, self.overlay, self.callbacks.append,
            launch=self.work.append)
        self.flag = patch('core.feature_flags.PRESENTER_LENS_ENABLED', True, create=True)
        self.flag.start()
        self.addCleanup(self.flag.stop)
        self.addCleanup(self.lens.close)

    def finish(self):
        self.work.pop()()
        self.callbacks.pop()()

    def test_off_flag_does_not_construct_capture_or_read_pixels(self):
        with patch('core.feature_flags.PRESENTER_LENS_ENABLED', False):
            self.assertFalse(self.lens.set_enabled(True))
            self.lens.tick()
        self.assertEqual(self.capture.reads, [])
        self.assertFalse(self.capture.enabled)

    def test_enabled_tick_captures_once_until_completion_and_presents(self):
        self.assertTrue(self.lens.set_enabled(True))
        self.lens.tick()
        self.lens.tick()
        self.assertEqual(len(self.work), 1)
        self.finish()
        self.assertEqual(self.capture.reads, [(452, 352, 96, 96)])
        self.assertEqual(self.overlay.frames[0][0], 'synthetic-frame')

    def test_disable_or_session_loss_drops_inflight_frame(self):
        self.lens.set_enabled(True)
        self.lens.tick()
        self.work.pop()()
        self.lens.set_enabled(False)
        self.callbacks.pop()()
        self.assertEqual(self.overlay.frames, [])
        self.assertFalse(self.capture.enabled)

    def test_lock_after_capture_discards_frame(self):
        self.lens.set_enabled(True)
        self.lens.tick()
        self.work.pop()()
        self.capture.safe_now = False
        self.callbacks.pop()()
        self.assertEqual(self.overlay.frames, [])
        self.assertGreater(self.overlay.hidden, 0)

    def test_close_is_terminal_and_flag_loss_stops_capture(self):
        self.lens.set_enabled(True)
        with patch('core.feature_flags.PRESENTER_LENS_ENABLED', False):
            self.lens.tick()
        self.assertFalse(self.lens.active)
        self.assertFalse(self.capture.enabled)
        self.lens.close()
        self.assertFalse(self.lens.set_enabled(True))

    def test_reenable_cannot_present_the_previous_session_frame(self):
        self.lens.set_enabled(True)
        self.lens.tick()
        self.work.pop()()
        self.lens.set_enabled(False)
        self.lens.set_enabled(True)
        self.callbacks.pop()()
        self.assertEqual(self.overlay.frames, [])
        self.lens.tick()
        self.finish()
        self.assertEqual(len(self.overlay.frames), 1)

    def test_capture_failure_hides_previous_pixels_and_can_recover(self):
        self.lens.set_enabled(True)
        self.lens.tick()
        self.finish()
        self.capture.capture = lambda _region: None
        self.lens.tick()
        self.finish()
        self.assertEqual(self.lens.status, 'unavailable')
        self.assertGreater(self.overlay.hidden, 0)

    def test_window_system_sync_cannot_start_a_second_capture_reentrantly(self):
        entered = []
        def prepare(_plan):
            if not entered:
                entered.append(True)
                self.lens.tick()
            return True
        self.overlay.prepare = prepare
        self.lens.set_enabled(True)
        self.lens.tick()
        self.assertEqual(len(self.work), 1)


if __name__ == '__main__':
    unittest.main()
