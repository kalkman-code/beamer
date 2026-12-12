"""The shown pointer leads a steady stroke by a bounded amount and returns to delivered truth."""

import math
import unittest

from core.cursor_motion import FRAME, LEAD_DISTANCE, Motion

STEP = .008


class MotionTests(unittest.TestCase):
    def stroke(self, lead, reports=6, dx=16, start=0.0):
        """Steady 125 Hz reports of `dx` (2000 px/s at 16)."""
        for index in range(reports):
            lead.receive(dx, 0, start + index * STEP)
        return start + (reports - 1) * STEP

    def test_first_reports_land_exactly_without_lead(self):
        lead = Motion()
        self.assertEqual(lead.receive(16, 0, 0), (16, 0))
        self.assertEqual(lead.receive(16, 0, STEP), (16, 0))
        self.assertEqual(lead.offset, (0, 0))
        self.assertIsNone(lead.next_at)

    def test_steady_stroke_leads_by_velocity_times_lead(self):
        lead = Motion(lead=.008)
        last = self.stroke(lead)
        # 2000 px/s x 8 ms = 16 px ahead of the delivered point.
        self.assertEqual(lead.offset, (16, 0))
        self.assertAlmostEqual(lead.next_at, last + FRAME)

    def test_lead_is_capped_in_distance(self):
        lead = Motion(lead=.05)
        self.stroke(lead, dx=40)
        self.assertLessEqual(math.hypot(*lead.offset), LEAD_DISTANCE)
        diagonal = Motion(lead=.05)
        for index in range(6):
            diagonal.receive(30, 30, index * STEP)
        self.assertLessEqual(math.hypot(*diagonal.offset), LEAD_DISTANCE)

    def test_frames_between_reports_advance_but_never_past_one_spacing(self):
        lead = Motion(lead=.008)
        last = self.stroke(lead, dx=8)
        before = lead.offset[0]
        self.assertEqual(lead.tick(last + .004), (0, 0))
        lead.tick(lead.next_at)
        self.assertGreater(lead.offset[0], before)
        for at in (.012, .02, .03):
            lead.tick(last + at)
        # Held at lead + one spacing, (8 + 8 ms) x 1000 px/s.
        self.assertEqual(lead.offset, (16, 0))

    def test_overdue_report_settles_back_to_truth(self):
        lead = Motion()
        last = self.stroke(lead)
        at = last
        while lead.next_at is not None and at < last + 1:
            at = lead.next_at
            lead.tick(at)
        self.assertEqual(lead.offset, (0, 0))
        self.assertIsNone(lead.next_at)
        self.assertLess(at - last, .2)

    def test_burst_after_a_hole_is_not_read_as_speed(self):
        lead = Motion()
        last = self.stroke(lead)
        # A 60 ms hole, then its backlog bunched within a millisecond.
        for index, dx in enumerate((48, 48, 4)):
            lead.receive(dx, 0, last + .06 + index * .0004)
        self.assertEqual(lead.offset, (0, 0))
        self.assertIsNone(lead.velocity)

    def test_a_slowing_hand_shrinks_the_lead_at_once(self):
        lead = Motion(lead=.008)
        last = self.stroke(lead)
        lead.receive(2, 0, last + STEP)
        # Newest rate 250 px/s x 8 ms = 2 px, not the window's ~1700 px/s.
        self.assertLessEqual(lead.offset[0], 2)

    def test_reversal_places_truth(self):
        lead = Motion()
        last = self.stroke(lead)
        shown, truth = lead.output[0], lead.truth[0]
        # The lead is repaid in the same move as the reversed report.
        self.assertEqual(lead.receive(-16, 0, last + STEP), (truth - 16 - shown, 0))
        self.assertEqual(lead.offset, (0, 0))

    def test_coalesced_burst_cannot_train_prediction(self):
        lead = Motion()
        for index in range(8):
            lead.receive(100, 0, index * .00001)
        self.assertEqual(lead.offset, (0, 0))
        self.assertIsNone(lead.next_at)

    def test_shown_point_is_never_behind_delivered_truth_on_a_stroke(self):
        lead = Motion()
        for index in range(60):
            lead.receive(4, 2, index / 240)
            self.assertGreaterEqual(lead.offset[0], 0)
            self.assertGreaterEqual(lead.offset[1], 0)

    def test_prediction_disabled_shows_truth_and_never_wakes(self):
        lead = Motion(prediction=False)
        for index in range(8):
            self.assertEqual(lead.receive(16, 0, index * STEP), (16, 0))
        self.assertIsNone(lead.next_at)

    def leading_reports(self, lead, gaps, dx=8):
        at, leading = 0.0, 0
        for gap in gaps:
            at += gap
            lead.receive(dx, 0, at)
            leading += lead.offset[0] > 0
        return leading

    def test_fast_and_slow_senders_learn_their_cadence_and_lead(self):
        for gap in (.001, .002, .016, .021):
            with self.subTest(gap=gap):
                self.assertGreater(self.leading_reports(Motion(), [gap] * 200, dx=max(1, round(gap * 1000))), 150)

    def test_a_fast_stroke_after_a_slow_one_still_leads(self):
        lead = Motion()
        self.leading_reports(lead, [.018, .024, .03, .05] * 5)
        # The cadence is relearnt within a few reports (it was never relearnt: 0 of 60).
        self.assertGreater(self.leading_reports(lead, [STEP] * 60), 40)

    def test_flush_forgets_the_cadence(self):
        lead = Motion()
        self.leading_reports(lead, [.025] * 40)
        lead.flush()
        self.assertEqual(lead.spacing, Motion().spacing)

    def test_uneven_reports_never_step_the_shown_point_back(self):
        lead = Motion()
        at, shown, last = 0.0, [], 0
        for index in range(60):
            at += (.008, .010, .006)[index % 3]
            lead.receive((20, 10, 16)[index % 3], 0, at)
            shown.append(lead.output[0])
            while lead.next_at is not None and lead.next_at < at + .006:
                lead.tick(lead.next_at)
                shown.append(lead.output[0])
        self.assertEqual(shown, sorted(shown))

    def test_flush_repays_the_offset_and_forgets_motion(self):
        lead = Motion()
        self.stroke(lead)
        offset = lead.offset
        self.assertNotEqual(offset, (0, 0))
        self.assertEqual(lead.flush(), tuple(-v for v in offset))
        self.assertEqual((lead.truth, lead.output, lead.next_at, lead.velocity), ((0, 0), (0, 0), None, None))
        self.assertEqual(lead.receive(4, 0, 1.0), (4, 0))


if __name__ == "__main__":
    unittest.main()
