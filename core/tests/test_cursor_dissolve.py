"""Pointer capture, colour fidelity and restoration without native desktop access."""

import threading
import unittest
from unittest import mock

from core import cursor_dissolve, design_policy, effects
from core.tests import waiting


SNAPSHOT = cursor_dissolve.Snapshot(2, 2, bytes((255, 0, 0, 255, 0, 255, 0, 128,
                                               0, 0, 255, 0, 255, 255, 255, 255)), (1, 1), 2)


class LifetimeTests(unittest.TestCase):
    def setUp(self):
        self.reasons = set()
        self.events = []
        self.restored = threading.Event()

        def capture():
            self.events.append("capture")
            self.assertNotIn("dissolve", self.reasons)
            return SNAPSHOT

        def hide(reason):
            self.events.append("hide")
            self.reasons.add(reason)

        def show(reason):
            self.events.append("show")
            self.reasons.discard(reason)
            self.restored.set()

        self.lifetime = cursor_dissolve.Lifetime(capture, hide, show)
        self.addCleanup(self.lifetime.finish)

    def test_capture_precedes_hide_and_normal_finish_is_idempotent(self):
        self.assertIs(self.lifetime.begin(), SNAPSHOT)
        self.assertEqual(self.events, ["capture", "hide"])
        self.lifetime.finish()
        self.lifetime.finish()
        self.assertFalse(self.reasons)
        self.assertFalse(self.lifetime.active)
        self.assertEqual(self.events, ["capture", "hide", "show"])

    def test_precaptured_pointer_works_after_owner_hides_the_cursor(self):
        self.lifetime.capture = mock.Mock(side_effect=AssertionError("already hidden"))
        self.lifetime.begin(SNAPSHOT)
        self.assertEqual(self.events, ["hide"])
        self.assertIs(self.lifetime.snapshot, SNAPSHOT)

    def test_capture_failure_never_hides_the_pointer(self):
        for capture in (lambda: None, mock.Mock(side_effect=RuntimeError("capture"))):
            self.lifetime.capture = capture
            self.assertIsNone(self.lifetime.begin())
            self.assertFalse(self.lifetime.active)
            self.assertFalse(self.reasons)

    def test_partial_hide_failure_restores_the_pointer(self):
        hide = self.lifetime.hide

        def broken(reason):
            hide(reason)
            raise RuntimeError("after hide")

        self.lifetime.hide = broken
        self.assertIsNone(self.lifetime.begin())
        self.assertFalse(self.reasons)
        self.assertFalse(self.lifetime.active)

    def test_watchdog_restores_without_an_animation_frame_or_event_loop(self):
        self.lifetime.begin()
        self.assertTrue(waiting.happened(self.restored))
        self.assertFalse(self.reasons)
        self.assertFalse(self.lifetime.active)

    def test_old_watchdog_cannot_restore_a_retriggered_effect(self):
        self.lifetime.begin()
        old_generation = self.lifetime._generation
        self.lifetime.begin()
        self.lifetime._expire(old_generation)
        self.assertTrue(self.lifetime.active)
        self.assertEqual(self.reasons, {"dissolve"})

    def test_failed_restore_retains_ownership_and_retries_independently(self):
        show = self.lifetime.show
        self.lifetime.show = mock.Mock(side_effect=[RuntimeError("temporary restore failure"), None])
        self.lifetime.begin()
        with self.assertLogs(cursor_dissolve.LOGGER, "ERROR"):
            self.assertFalse(self.lifetime.finish())
        self.assertTrue(self.lifetime.active)
        self.lifetime.show = show
        self.assertTrue(waiting.happened(self.restored))
        self.assertFalse(self.lifetime.active)
        self.assertFalse(self.reasons)

    def test_restore_keeps_retrying_after_two_failures_without_animation_frames(self):
        show = self.lifetime.show
        attempts = []

        def temporary_failure(reason):
            attempts.append(reason)
            if len(attempts) <= 2:
                raise RuntimeError("temporary restore failure")
            show(reason)

        self.lifetime.show = temporary_failure
        self.lifetime.begin()
        with self.assertLogs(cursor_dissolve.LOGGER, "ERROR"):
            self.assertFalse(self.lifetime.finish())
        self.assertTrue(waiting.happened(self.restored))
        self.assertEqual(attempts, ["dissolve"] * 3)
        self.assertFalse(self.reasons)
        self.assertFalse(self.lifetime.active)
        self.assertIsNone(self.lifetime._timer)

    def test_restoration_preserves_the_owners_hide_reason(self):
        self.reasons.add("owner")
        self.lifetime.begin()
        self.lifetime.finish()
        self.assertEqual(self.reasons, {"owner"})
        self.reasons.remove("owner")
        self.assertFalse(self.reasons)


class CapturedRenderingTests(unittest.TestCase):
    def state(self, snapshot=SNAPSHOT, **fields):
        return effects.state(800, 600, "windows", "switch", ("#ff00ff",),
                             point=effects.point(300, 200), edge="left", since=0,
                             pressure=0, tick=None, cursor_snapshot=snapshot, **fields)

    def test_pixels_keep_colour_alpha_hotspot_and_native_scale_at_every_effect_size(self):
        fx = effects.effect("dissolve")
        for fraction in (0.01, 0.3):
            pen = effects.draw(fx, "depart", self.state(effect_size_fraction=fraction))
            self.assertEqual(len(pen.ops), 3)
            self.assertEqual([op[2] for op in pen.ops],
                             [(1, 0, 0, 1), (0, 1, 0, 128 / 255), (1, 1, 1, 1)])
            self.assertEqual(pen.ops[0][1][:3], [("M", 299.5, 199.5),
                                               ("L", 300.0, 199.5), ("L", 300.0, 200.0)])
            design_policy.validate_pens([pen])

    def test_player_passes_the_capture_for_departure_and_arrival(self):
        player = effects.Player()
        player.cursor_snapshot = SNAPSHOT
        region = dict(kind="edge", edge="right", x=799, y=0, w=1, h=600)
        player.push(1, "edge", region, (300, 200), 1)
        player.cross(1)
        player.arrive(1, "edge", (300, 200), "left")
        pens = player.frames(1.03, effects.effect("dissolve"), (800, 600, "windows"), ("#ff00ff",), False, True)
        self.assertEqual(len(pens), 2)
        self.assertTrue(all(op[2] != (1, 0, 1, 1) for pen in pens for op in pen.ops))

    def test_large_multicolour_cursor_respects_recording_and_path_budgets(self):
        for width, height in ((769, 5), (64, 64), (256, 256)):
            pixels = bytes(value for i in range(width * height)
                           for value in (i % 256, (i // 256) % 256, 31, 255))
            snapshot = cursor_dissolve.Snapshot(width, height, pixels)
            pen = effects.draw(effects.effect("dissolve"), "depart", self.state(snapshot))
            self.assertLessEqual(len(pen.ops), 1024)
            design_policy.validate_pens([pen])

    def test_snapshot_rejects_invalid_native_data(self):
        for fields in ((0, 1, b""), (2, 1, b"bad"), (1, 1, bytes(4), (0, 0), 0)):
            with self.assertRaises(ValueError):
                cursor_dissolve.Snapshot(*fields)


if __name__ == "__main__":
    unittest.main()
