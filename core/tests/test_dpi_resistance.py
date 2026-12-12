"""High-DPI resistance limits across settings, wire and both desktop engines."""

import unittest

from core import protocol, resistance_strip, return_edge, settings_sync
from core.tests.test_settings_sync import KEYS, mac_raw, pc_config
from mac_app.crossing import CrossingEngine, Ways


class DpiResistance(unittest.TestCase):
    def test_extended_range_survives_sync_and_both_adapters(self):
        self.assertEqual(resistance_strip.MAX_RESISTANCE, 2000)
        for value in (0, 120, 500, 1000, 2000):
            with self.subTest(value=value):
                data = settings_sync.message_data(True, 7, {"resistance_px": value})
                _, _, values = settings_sync.read(data, KEYS)
                self.assertEqual(values["resistance_px"], value)
                raw = settings_sync.apply_mac(mac_raw(), values)
                pc = pc_config()
                settings_sync.apply_pc(pc, values)
                self.assertEqual(raw["crossing"]["resistance_px"], value)
                self.assertEqual(pc.crossing_resistance_px, value)

    def test_out_of_range_and_non_integer_sync_values_are_rejected(self):
        for value in (-1, 2001, True, 120.5, "2000"):
            data = settings_sync.message_data(True, 7)
            data.setdefault("crossing", {})["resistance_px"] = value
            self.assertNotIn("resistance_px", settings_sync.read(data, KEYS)[2])

    def test_focus_wire_retains_the_extended_threshold(self):
        data = protocol.focus_v6(1, bytes([1]) * 16, resistance_px=2000)
        focus = protocol.read_focus(data, bytes([1]) * 16)
        self.assertFalse(focus["malformed"])
        self.assertEqual(focus["resistance_px"], 2000)

    def test_return_engine_requires_four_times_the_old_maximum(self):
        engine = return_edge.ReturnEdge("right", 2000, clock=lambda: 10)
        monitors = [return_edge.Rect(0, 0, 100, 100)]
        self.assertEqual(engine.feed(monitors, (99, 50), 500, 0).action, return_edge.HOLD)
        self.assertEqual(engine.feed(monitors, (99, 50), 1500, 0).action, return_edge.CROSS)

    def test_mac_engine_uses_the_same_extended_threshold(self):
        engine = CrossingEngine(methods=("edge",), edge="right", resistance_px=2000)
        first = engine.feed(99, 50, 500, 0, (0, 0, 100, 100), 10)
        self.assertFalse(first.crossed)
        self.assertEqual(first.pressure, .25)
        self.assertTrue(engine.feed(99, 50, 1500, 0, (0, 0, 100, 100), 10).crossed)

    def test_existing_crossing_contact_and_target_spans_are_retained(self):
        model = return_edge.ReturnEdge("right", 0, clock=lambda: 10, display="0",
            target_display="1", target_side="left", contact_span=(.25, .75), target_span=(.1, .9))
        source = return_edge.Rect(0, 0, 100, 100)
        step = model.feed([source], (99, 50), 1, 0, {"0": source})
        self.assertAlmostEqual(step.offset, .5)
        self.assertEqual((step.display, step.side), ("1", "left"))
        way = Ways("peer", frozenset({"edge"}), "right", frozenset(), "top_right",
            "0", "1", "left", (.25, .75), (.1, .9))
        mac_step = CrossingEngine(resistance_px=0, ways=[way]).feed(
            99, 49.5, 1, 0, (0, 0, 100, 100), 10, displays=[(0, 0, 100, 100)])
        self.assertTrue(mac_step.crossed)
        self.assertAlmostEqual(mac_step.offset, .5)
        self.assertEqual((mac_step.display, mac_step.side), ("1", "left"))

    def test_resistance_geometry_retains_shared_endpoints(self):
        maximum = resistance_strip.MAX_RESISTANCE
        self.assertEqual(resistance_strip.resistance_x(720, 0), 18)
        self.assertEqual(resistance_strip.resistance_x(720, maximum), 702)
        self.assertEqual(resistance_strip.resistance_x(720, maximum / 2), 360)

    def test_slider_centre_is_the_default_and_saved_values_round_trip(self):
        self.assertEqual(resistance_strip.slider_value(0.5), protocol.DEFAULT_RESISTANCE_PX)
        for value in range(resistance_strip.MAX_RESISTANCE + 1):
            self.assertEqual(resistance_strip.slider_value(resistance_strip.slider_fraction(value)), value)


if __name__ == "__main__":
    unittest.main()
