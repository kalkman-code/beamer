"""Exercise the pure Mac crossing model without importing a native GUI module."""

import unittest

from mac_app.crossing import CrossingEngine


class FileDragCaptureTests(unittest.TestCase):
    def engine(self, resistance=120):
        return CrossingEngine(methods={"edge"}, edge="bottom", resistance_px=resistance,
                              block_while_dragging=False)

    def move(self, engine, now, *, pending=True, y=999, dy=160):
        return engine.feed(500, y, 0, dy, (0, 0, 1000, 1000), now,
                           dragging=pending, capture_pending=lambda _peer: pending)

    def test_first_edge_drag_reaches_native_target_even_with_zero_resistance(self):
        for resistance in (0, 120):
            with self.subTest(resistance=resistance):
                step = self.move(self.engine(resistance), 1)
                self.assertFalse(step.crossed, "pointer switched before the native target could inspect the drag")
                self.assertFalse(step.hold, "event tap swallowed the native drag-enter movement")

    def test_uncaptured_window_drag_resumes_crossing_after_bounded_grace(self):
        engine = self.engine()
        self.move(engine, 1)
        self.assertFalse(self.move(engine, 1.1).crossed)
        self.assertTrue(self.move(engine, 1.2).crossed)

    def test_resistance_does_not_swallow_drag_entry_on_any_edge(self):
        for edge, x, y, dx, dy in (("left", 0, 500, -10, 0), ("right", 999, 500, 10, 0),
                                   ("top", 500, 0, 0, -10), ("bottom", 500, 999, 0, 10)):
            with self.subTest(edge=edge):
                engine = CrossingEngine(methods={"edge"}, edge=edge, resistance_px=120,
                                        block_while_dragging=False)
                step = engine.feed(x, y, dx, dy, (0, 0, 1000, 1000), 1,
                                   dragging=True, capture_pending=lambda _peer: True)
                self.assertFalse(step.hold)
                self.assertFalse(step.crossed)
                self.assertEqual(0, engine.pressure)

    def test_drag_protection_still_blocks_uncaptured_window_drag(self):
        engine = self.engine()
        engine.block_while_dragging = True
        self.assertFalse(self.move(engine, 1).crossed)
        self.assertFalse(self.move(engine, 2).crossed)
        self.assertTrue(self.move(engine, 2.01, pending=False).crossed)

    def test_protected_drag_stays_inside_the_edge_while_held_without_motion(self):
        engine = self.engine()
        engine.block_while_dragging = True
        first = self.move(engine, 1)
        self.assertEqual(first.pin, (500, 998))
        self.assertFalse(first.hold, "Finder still needs the drag-enter event")
        held = self.move(engine, 3, y=998, dy=0)
        self.assertEqual(held.pin, (500, 998))
        self.assertFalse(held.crossed)

    def test_native_capture_can_use_a_completed_push_without_another_motion_event(self):
        engine = self.engine()
        engine.block_while_dragging = True
        self.assertFalse(self.move(engine, 1, dy=12).crossed)
        self.assertIsNone(engine.take_pending_file_cross())
        waiting = self.move(engine, 1.02, y=998, dy=12)
        self.assertFalse(waiting.crossed)
        step = engine.take_pending_file_cross()
        self.assertTrue(step.crossed)
        self.assertEqual(step.pin, (500, 998))
        self.assertIsNone(engine.take_pending_file_cross())

    def test_captured_drag_holds_inside_and_crosses_on_the_threshold_event(self):
        engine = self.engine()
        first = engine.feed(500, 999, 0, 8, (0, 0, 1000, 1000), 1,
                            dragging=True, carrying=True)
        self.assertEqual(first.pin, (500, 998))
        held = engine.feed(500, 998, 0, 0, (0, 0, 1000, 1000), 3,
                           dragging=True, carrying=True)
        self.assertTrue(held.hold)
        self.assertEqual(held.pin, (500, 998))
        crossed = engine.feed(500, 998, 0, 16, (0, 0, 1000, 1000), 3.01,
                              dragging=True, carrying=True)
        self.assertTrue(crossed.crossed)
        self.assertEqual(crossed.pin, (500, 998))

    def test_captured_file_can_cross_without_waiting_for_remaining_grace(self):
        engine = self.engine()
        self.move(engine, 1)
        self.assertTrue(self.move(engine, 1.01, pending=False).crossed)

    def test_captured_file_crosses_with_drag_protection_on(self):
        engine = self.engine()
        engine.block_while_dragging = True
        self.assertFalse(self.move(engine, 1).crossed)
        step = engine.feed(500, 999, 0, 160, (0, 0, 1000, 1000), 1.01,
                           dragging=True, carrying=True)
        self.assertTrue(step.crossed)

    def test_leaving_edge_starts_fresh_capture_grace_on_next_contact(self):
        engine = self.engine()
        self.move(engine, 1)
        self.move(engine, 1.2, y=500, dy=-20)
        self.assertFalse(self.move(engine, 2).crossed)

    def test_reset_starts_fresh_capture_grace(self):
        engine = self.engine()
        self.move(engine, 1)
        engine.reset()
        self.assertFalse(self.move(engine, 2).crossed)

    def test_ordinary_pointer_and_old_peer_keep_immediate_crossing(self):
        self.assertTrue(self.move(self.engine(), 1, pending=False).crossed)

    def test_contact_and_expiry_log_once_during_continuous_uncaptured_drag(self):
        engine = self.engine(resistance=10000)
        with self.assertLogs("Beamer", level="INFO") as captured:
            for now in (1, 1.02, 1.1, 1.16, 1.18, 1.2):
                self.move(engine, now)
        self.assertEqual(2, len(captured.records))
        self.assertIn("first left-drag edge contact", captured.output[0])
        self.assertIn("capture grace expired", captured.output[1])

    def test_new_contact_logs_again_after_leaving_edge(self):
        engine = self.engine(resistance=10000)
        with self.assertLogs("Beamer", level="INFO") as captured:
            self.move(engine, 1)
            self.move(engine, 1.2)
            self.move(engine, 1.3, y=500, dy=-20)
            self.move(engine, 2)
        self.assertEqual(3, len(captured.records))
        self.assertIn("first left-drag edge contact", captured.output[2])

    def test_capture_before_deadline_does_not_log_grace_expiry(self):
        engine = self.engine()
        with self.assertLogs("Beamer", level="INFO") as captured:
            self.move(engine, 1)
            self.move(engine, 1.01, pending=False)
        self.assertEqual(1, len(captured.records))
        self.assertIn("first left-drag edge contact", captured.output[0])


if __name__ == "__main__":
    unittest.main()
