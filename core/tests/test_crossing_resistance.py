import unittest
from types import SimpleNamespace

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

    def test_map_selection_excludes_only_inactive_local_crossings(self):
        segments = list(crossing_resistance.segments(self.settings["layout"], self.own))
        both = {self.internal, self.external}
        self.assertEqual({key for key, *_ in segments}, both)
        select = crossing_resistance.map_selection
        self.assertEqual(select(both, segments, {}), ({self.external}, "Selected crossing"))
        self.assertEqual(select({self.external, "stale"}, segments, {}), ({self.external}, "Selected crossing"))
        off = (set(), "Local resistance is off. Open Advanced edges to change it.")
        self.assertEqual(select({self.internal}, segments, {}), off)
        self.assertEqual(select(set(), [s for s in segments if s[0] == self.internal], {}), off)
        self.assertEqual(select(both, segments, dict(own_screens_resistance=True)), (both, "Selected crossings"))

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

    def test_own_screen_distance_on_uses_the_distance_the_user_set(self):
        own = crossing_resistance.own_screen_distance
        per_seam_zero = {"same": False, "distances": {self.internal: 0}}
        per_seam_custom = {"same": False, "distances": {self.internal: 72}}
        uniform = {"same": True, "distances": {self.internal: 0}}

        self.assertEqual(own(uniform, "0", "1", 120, enabled=True), 120)
        self.assertEqual(own(uniform, "0", "1", 0, enabled=True), 0)
        self.assertEqual(own(None, "0", "1", 120, enabled=True), 120)
        self.assertEqual(own(per_seam_custom, "0", "1", 120, enabled=True), 72)
        self.assertEqual(own(per_seam_custom, "1", "0", 120, enabled=True), 72)
        self.assertEqual(own(per_seam_zero, "0", "1", 120, enabled=True), 0)
        self.assertEqual(own(per_seam_zero, "1", "0", 120, enabled=True), 0)
        self.assertEqual(own({"same": False, "distances": {}}, "0", "1", 120, enabled=True), 120)

    def test_own_screen_distance_off_is_no_resistance_at_all(self):
        own = crossing_resistance.own_screen_distance
        for name, value in (
                ("same on", {"same": True, "distances": {}}),
                ("same on, stale seam", {"same": True, "distances": {self.internal: 72}}),
                ("same off, seam set", {"same": False, "distances": {self.internal: 72}}),
                ("same off, seam unset", {"same": False, "distances": {}}),
                ("never configured", None)):
            with self.subTest(case=name):
                self.assertEqual(own(value, "0", "1", 120, enabled=False), 0)
                self.assertEqual(own(value, "1", "0", 120, enabled=False), 0)

    def test_own_screen_distance_makes_the_caller_state_the_switch(self):
        with self.assertRaises(TypeError):
            crossing_resistance.own_screen_distance(None, "0", "1", 120)

    def test_own_screens_switch_is_off_when_missing_and_honoured_when_stored(self):
        enabled = crossing_resistance.own_screens_enabled
        self.assertFalse(enabled({}))
        self.assertFalse(enabled({"resistance_px": 120}))
        self.assertFalse(enabled(None))
        self.assertFalse(enabled(SimpleNamespace(crossing_resistance_px=120)))
        self.assertTrue(enabled({"own_screens_resistance": True}))
        self.assertFalse(enabled({"own_screens_resistance": False}))
        self.assertTrue(enabled(SimpleNamespace(own_screens_resistance=True)))
        self.assertFalse(enabled(SimpleNamespace(own_screens_resistance=False)))
        for value in (1, "true", "on", [True], 120):
            with self.subTest(value=value):
                self.assertFalse(enabled({"own_screens_resistance": value}))
                self.assertFalse(enabled(SimpleNamespace(own_screens_resistance=value)))

    def test_crossings_to_other_computers_ignore_the_own_screens_switch(self):
        stored = {"same": False, "distances": {self.external: 72, self.internal: 40}}
        self.assertEqual(crossing_resistance.distance(stored, "1", self.peer, "0", 120), 72)
        self.assertEqual(crossing_resistance.distance({"same": True, "distances": {}}, "1", self.peer, "0", 120), 120)
        self.assertEqual(crossing_resistance.own_screen_distance(stored, "0", "1", 120, enabled=False), 0)
        self.assertEqual(stored["distances"], {self.external: 72, self.internal: 40})
        self.assertEqual(crossing_resistance.own_screen_distance(stored, "0", "1", 120, enabled=True), 40)
