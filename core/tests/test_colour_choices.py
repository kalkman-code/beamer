"""Named colour navigation leaves persisted palette identifiers intact."""

import unittest

from core import colour_choices, custom_colours, effects


class ColourChoicesTests(unittest.TestCase):
    def test_shared_order_preserves_legacy_mono_and_custom_is_not_a_saved_choice(self):
        groups = (("Light", (("signal", "Signal"), ("sunset", "Sunset"))),)
        self.assertEqual(colour_choices.entries(groups),
                         [("signal", "Signal"), ("sunset", "Sunset"), ("mono", "Mono")])
        self.assertEqual(colour_choices.entries((("Old", (("mono", "Mono"),)),)), [("mono", "Mono")])

    def test_step_follows_catalogue_order_and_wraps_both_ways(self):
        values = ("signal", "sunset", "mono_ink")
        self.assertEqual(colour_choices.step(values, "signal", 1), "sunset")
        self.assertEqual(colour_choices.step(values, "mono_ink", 1), "signal")
        self.assertEqual(colour_choices.step(values, "signal", -1), "mono_ink")

    def test_custom_and_unknown_values_enter_at_the_near_end(self):
        values = ("signal", "sunset", "mono_ink")
        custom = custom_colours.make(["#123456", "#abcdef"], 90)
        self.assertEqual(colour_choices.step(values, custom, 1), "signal")
        self.assertEqual(colour_choices.step(values, custom, -1), "mono_ink")
        self.assertEqual(colour_choices.step(values, "old-colour", 1), "signal")

    def test_catalogue_saved_values_round_trip_without_renaming(self):
        import json
        groups = effects.colour_groups((("signal", "Signal"), ("sunset", "Sunset")))
        values = tuple(value for _group, entries in groups for value, _title in entries)
        self.assertEqual(len(values), len(set(values)))
        current = values[0]
        for expected in values[1:] + values[:1]:
            current = colour_choices.step(values, current, 1)
            self.assertEqual(json.loads(json.dumps({"glow_colour": current}))["glow_colour"], expected)
        custom = custom_colours.make(["#123456", "#abcdef"], 135)
        self.assertEqual(custom_colours.parse(json.loads(json.dumps(custom))),
                         {"stops": ["#123456", "#abcdef"], "angle": 135})

    def test_empty_catalogue_does_not_invent_a_saved_value(self):
        self.assertIsNone(colour_choices.step((), "signal", 1))
