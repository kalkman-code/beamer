"""Adjacent stretches share a boundary pixel without disabling either assignment."""

import unittest

from core import return_edge, virtual_desktops as vd
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


class AdjacentStretches(unittest.TestCase):
    displays = {"screen": return_edge.Rect(0, 0, 100, 100)}

    def row(self, identity, span):
        return dict(id=identity, display="screen", shape="edge", edge="left",
                    span=span, action="next", enabled=True)

    def test_adjacent_local_actions_do_not_latch_conflicts(self):
        engine = vd.Engine(dict(actions=[self.row("upper", [0, .5]), self.row("lower", [.5, 1])]))
        decision = engine.feed(self.displays, (0, 75), -120, 0, effects=False)
        self.assertEqual(decision.kind, "switch")
        self.assertEqual(decision.action["id"], "lower")
        self.assertTrue(all("conflict" not in row for row in engine.config["actions"]))

    def test_adjacent_machine_reservation_does_not_disable_free_stretch(self):
        engine = vd.Engine(dict(actions=[self.row("lower", [.5, 1])]))
        decision = engine.feed(self.displays, (0, 75), -120, 0, effects=False,
                               machine_zones=[self.row("machine", [0, .5])])
        self.assertEqual(decision.kind, "switch")
        self.assertNotIn("conflict", engine.config["actions"][0])

    def test_actual_overlap_still_latches_conflict(self):
        engine = vd.Engine(dict(actions=[self.row("lower", [.4, 1])]))
        decision = engine.feed(self.displays, (0, 75), -120, 0, effects=False,
                               machine_zones=[self.row("machine", [0, .5])])
        self.assertEqual(decision.kind, "pass")
        self.assertEqual(engine.config["actions"][0]["conflict"], "machine")

    def test_machine_wins_exact_shared_endpoint_without_disabling_adjacent_action(self):
        engine = vd.Engine(dict(actions=[self.row("lower", [.5, 1])]))
        decision = engine.feed(self.displays, (0, 50), -120, 0, effects=False,
                               machine_zones=[self.row("machine", [0, .5])])
        self.assertEqual(decision.kind, "pass")
        self.assertNotIn("conflict", engine.config["actions"][0])


if __name__ == "__main__":
    unittest.main()
