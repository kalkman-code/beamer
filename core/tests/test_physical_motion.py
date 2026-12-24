"""Packet batching must not choose a different physical pointer density."""

import unittest

from core import protocol, receiver
from core.return_edge import Rect
from core.tests import made_up_time
from core.tests.responder_harness import HERE, B, CAPS, FakeDesktop, Initiator, Machine, entry


@made_up_time.each_test
class PhysicalMotionTests(unittest.TestCase):
    def move_path(self, samples, *, batched, anisotropic=False, pointer=1.0):
        if anisotropic:
            screens = {"0": dict(x=0, y=0, w=400, h=100, mm_w=100, mm_h=100),
                       "1": dict(x=400, y=0, w=800, h=100, mm_w=100, mm_h=100)}
            source = dict(x=0, y=0, w=200, h=200, mm_w=100, mm_h=100)
            start = (390, 80)
        else:
            screens = {"0": dict(x=0, y=0, w=100, h=100, mm_w=100, mm_h=100),
                       "1": dict(x=100, y=0, w=200, h=200, mm_w=100, mm_h=100)}
            source = dict(x=0, y=0, w=100, h=100, mm_w=100, mm_h=100)
            start = (95, 50)
        desktop = FakeDesktop([Rect(*(rect[key] for key in ("x", "y", "w", "h"))) for rect in screens.values()], cursor=start)
        caps = [*CAPS, "motion_path", "physical_display_v1"]
        machine = Machine([entry(B, "Driver")], caps=caps, desktop=desktop)
        machine.responder.input_scale = receiver.InputScale(pointer=pointer)
        machine.settings.data["layout"] = {
            protocol.id_text(HERE): dict(displays=screens),
            protocol.id_text(B): dict(displays={"0": source})}
        original = machine.injector.inject_mouse_move

        def moved(dx, dy):
            original(dx, dy)
            x, y = desktop.cursor_position()
            desktop.set_cursor_position(x+dx, y+dy)

        machine.injector.inject_mouse_move = moved
        machine.start()
        self.addCleanup(machine.stop)
        driver = Initiator(machine)
        self.addCleanup(driver.close)
        driver.handshake(driver.hello(caps=caps))
        route = driver.take(source_display="0")
        self.assertEqual(driver.answer(route)[0], protocol.MSG_ACCEPT)
        if batched:
            message = protocol.mousemove_msg(sum(dx for dx, _ in samples), sum(dy for _, dy in samples))
            message["data"]["samples"] = [list(sample) for sample in samples]
            self.assertIsNotNone(driver.acked(driver.input(message)))
        else:
            for dx, dy in samples:
                self.assertIsNotNone(driver.acked(driver.move(dx, dy)))
        return desktop.cursor_position(), machine.injected()

    def test_short_replay_refreshes_density_after_entering_the_next_display(self):
        samples = [(3, 0)] * 3
        expected, _ = self.move_path(samples, batched=False)
        actual, _ = self.move_path(samples, batched=True)
        self.assertEqual(expected, (107, 50))
        self.assertEqual(actual, expected)

    def test_collapsed_path_splits_on_density_transition_and_keeps_coalescing(self):
        samples = [(3, 0)] * 6
        expected, _ = self.move_path(samples, batched=False)
        actual, calls = self.move_path(samples, batched=True)
        self.assertEqual(expected, (125, 50))
        self.assertEqual(actual, expected)
        self.assertEqual(calls, [("move", 6, 0), ("move", 24, 0)])

    def test_collapsed_projection_uses_per_axis_gains_without_a_false_vertical_wall(self):
        samples = [(3, 4)] * 6
        expected, _ = self.move_path(samples, batched=False, anisotropic=True)
        actual, calls = self.move_path(samples, batched=True, anisotropic=True)
        self.assertEqual(expected, (450, 92))
        self.assertEqual(actual, expected)
        self.assertEqual(calls, [("move", 12, 4), ("move", 48, 8)])

    def test_a_collapsed_reversal_refreshes_density_again_on_the_way_back(self):
        samples = [(3, 0)] * 4 + [(-3, 0)] * 4
        expected, _ = self.move_path(samples, batched=False)
        actual, _ = self.move_path(samples, batched=True)
        self.assertEqual(expected, (92, 50))
        self.assertEqual(actual, expected)

    def test_collapsed_fractional_carry_matches_individual_samples(self):
        samples = [(3, 0)] * 6
        expected, _ = self.move_path(samples, batched=False, pointer=0.5)
        actual, _ = self.move_path(samples, batched=True, pointer=0.5)
        self.assertEqual(expected, (107, 50))
        self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
