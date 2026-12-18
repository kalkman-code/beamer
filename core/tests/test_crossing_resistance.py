import unittest

from core import crossing_resistance, crossing_state, local_screens, protocol, receiver, return_edge


class CrossingResistanceTests(unittest.TestCase):
    def setUp(self):
        self.own = protocol.id_text(b"a" * 16)
        self.peer = protocol.id_text(b"b" * 16)
        self.internal = crossing_resistance.pair("0", "", "1")
        self.external = crossing_resistance.pair("1", self.peer, "0")
        self.settings = dict(machine_id=self.own, peers=[dict(id=self.peer, side="right", port=24820)],
                             layout={
                                 self.own: dict(x=0, y=0, w=200, h=100, displays={
                                     "0": dict(x=0, y=0, w=100, h=100),
                                     "1": dict(x=100, y=0, w=100, h=100),
                                 }),
                                 self.peer: dict(x=200, y=0, w=100, h=100),
                             })

    def test_default_and_multi_selection(self):
        self.assertEqual(crossing_resistance.normalise(None), dict(same=True, distances={}))
        switched = crossing_state.set_crossing_resistance(self.settings, False)
        result = crossing_state.set_crossing_resistance(switched["settings"], None,
                                                       [self.internal, self.external], 72)
        self.assertTrue(result["accepted"])
        self.assertFalse(result["send_picture"])
        stored = result["settings"][crossing_resistance.KEY]
        self.assertEqual(crossing_resistance.distance(stored, "1", "", "0", 120), 72)
        self.assertEqual(crossing_resistance.distance(stored, "1", self.peer, None, 120), 72)
        self.assertEqual(crossing_resistance.distance(stored, "0", self.peer, None, 120), 120)
        self.assertFalse(crossing_state.set_crossing_resistance(
            result["settings"], None, ["stale"], 30)["accepted"])
        switched = crossing_state.set_crossing_resistance(result["settings"], True)["settings"]
        self.assertEqual(crossing_resistance.distance(switched[crossing_resistance.KEY], "1", "", "0", 120), 120)
        self.assertEqual(switched[crossing_resistance.KEY]["distances"], stored["distances"])

    def test_same_computer_and_paired_models_use_thresholds(self):
        monitors = [return_edge.Rect(0, 0, 100, 100), return_edge.Rect(100, 0, 100, 100)]
        tracker = local_screens.LocalScreens(clock=lambda: 0)
        self.assertEqual(tracker.feed(monitors, (99, 50), 11, 0, enabled=True,
                                      resistance_px=120).action, return_edge.HOLD)
        self.assertEqual(tracker.feed(monitors, (99, 50), 11, 0, enabled=True,
                                      seam_distance=lambda *_: 10).action, return_edge.CROSS)
        zones = [dict(peer=self.peer, kind="edge", side="right", display="1", target_display="0")]
        models = receiver.zone_models(zones, self.settings["peers"], {b"b" * 16}, 120,
                                      seam_distance=lambda source, peer, target: 71)
        self.assertEqual(models[0][1].resistance_px, 71)

    def test_own_screen_distance_honours_per_seam_zero_and_uniform_mode(self):
        per_seam_zero = {"same": False, "distances": {self.internal: 0}}
        per_seam_custom = {"same": False, "distances": {self.internal: 72}}
        uniform = {"same": True, "distances": {self.internal: 0}}

        # Explicit 0 on own seam overrides global 120 px in both directions.
        self.assertEqual(crossing_resistance.own_screen_distance(per_seam_zero, "0", "1", 120), 0)
        self.assertEqual(crossing_resistance.own_screen_distance(per_seam_zero, "1", "0", 120), 0)
        # Explicit non-zero per-seam override stands.
        self.assertEqual(crossing_resistance.own_screen_distance(per_seam_custom, "0", "1", 120), 72)
        # Uniform mode ("Same for every crossing" ON) applies global default everywhere.
        self.assertEqual(crossing_resistance.own_screen_distance(uniform, "0", "1", 120), 120)
        self.assertEqual(crossing_resistance.own_screen_distance(uniform, "0", "1", 0), 0)
        # Unspecified seam falls back to global default.
        self.assertEqual(crossing_resistance.own_screen_distance({"same": False, "distances": {}}, "0", "1", 120), 120)
