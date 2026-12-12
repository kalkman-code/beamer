"""The compact catalogue preserves existing designs and mixed-version sharing."""

import itertools
import json
import math
import unittest
from unittest import mock

import tokens
from core import colour_catalogue as catalogue
from core import crossing_designs, custom_colours, design_presets, effects, settings_sync


def legacy():
    values = dict(tokens.PALETTES)
    values.update({key: tuple(item[1]) for key, item in effects._load()[1].items()})
    return values


class ColourCatalogueTests(unittest.TestCase):
    def choices(self):
        return [value for _key, _title, choices in catalogue.packs() for value, _name in choices]

    def test_ten_flat_packs_with_ten_distinct_named_choices(self):
        packs = catalogue.packs()
        self.assertIsInstance(packs, tuple)
        self.assertEqual(len(packs), 10)
        self.assertEqual(len({key for key, _title, _choices in packs}), 10)
        self.assertEqual(len({title for _key, title, _choices in packs}), 10)
        for key, title, choices in packs:
            self.assertTrue(key and title)
            self.assertIsInstance(choices, tuple)
            self.assertEqual(len(choices), 10)
            self.assertEqual(len({name for _value, name in choices}), 10)
        values = self.choices()
        self.assertEqual(len(set(values)), 100)
        self.assertEqual(len({catalogue.palette(value) for value in values}), 100)

    def test_all_legacy_appearances_remain_and_aliases_migrate_exactly(self):
        old = legacy()
        retained = set(self.choices())
        self.assertEqual(len(old), 63)
        self.assertEqual(len(set(old.values())), 51)
        self.assertEqual(len(retained & old.keys()), 51)
        self.assertTrue(set(old.values()) <= {catalogue.palette(value) for value in retained})
        aliases = []
        for value, stops in old.items():
            migrated = catalogue.migrate(value)
            self.assertIn(migrated, retained)
            self.assertEqual(catalogue.palette(value), stops)
            self.assertEqual(catalogue.palette(migrated), stops)
            self.assertEqual(catalogue.migrate(migrated), migrated)
            if value != migrated:
                aliases.append(value)
                self.assertEqual(catalogue.distance(stops, catalogue.palette(migrated)), 0)
                self.assertEqual(effects.offered("glow", value, "match")[1], migrated)
                self.assertEqual(crossing_designs.migrated({"peer:edge:right": {"glow_colour": value}}),
                                 {"peer:edge:right": {"glow_colour": migrated}})
                state = {"set_at": 2, "by": "", "values": {"glow_colour": value,
                                                           "shortcut_colour": value}}
                received = settings_sync.read_design_state(
                    settings_sync.message_data(True, 2, {}, design_state=state), {}, now=2)
                self.assertEqual(received["values"]["glow_colour"], migrated)
                self.assertEqual(received["values"]["shortcut_colour"], migrated)
        self.assertEqual(len(aliases), 12)

    def test_within_pack_perceptual_distance_is_at_least_fifteen(self):
        for key, _title, choices in catalogue.packs():
            for (first, _name), (second, _other) in itertools.combinations(choices, 2):
                self.assertGreaterEqual(catalogue.distance(catalogue.palette(first), catalogue.palette(second)),
                                        15, (key, first, second))

    def test_distance_samples_the_gradient_in_srgb_and_measures_lab(self):
        self.assertAlmostEqual(catalogue.distance(("#000000",), ("#ffffff",)), 100, places=3)
        self.assertEqual(catalogue.distance(("#123456",), ("#123456", "#123456")), 0)
        first, second = ("#ff0000", "#0000ff"), ("#0000ff", "#ff0000")
        self.assertGreater(catalogue.distance(first, second), 80)
        self.assertEqual(catalogue.distance(first, second), catalogue.distance(second, first))
        self.assertTrue(math.isfinite(catalogue.distance(first, ("#333333",))))
        for invalid in ((), ("no colour",), ("#fff",)):
            with self.assertRaises(ValueError):
                catalogue.distance(invalid, first)

    def test_every_choice_survives_old_peer_sync_and_crossing_overrides(self):
        old = legacy()
        for value in self.choices():
            with self.subTest(value=value):
                self.assertTrue(value in old or custom_colours.valid(value))
                state = {"set_at": 2, "by": "", "values": {"glow_colour": value}}
                message = settings_sync.message_data(True, 2, {"glow_colour": value}, design_state=state)
                received = json.loads(json.dumps(message))
                self.assertEqual(settings_sync.read(received, {})[2]["glow_colour"], value)
                self.assertEqual(settings_sync.read_design_state(received, {})["values"]["glow_colour"], value)
                self.assertTrue(crossing_designs.valid_override("glow_colour", value))
                if value not in old:
                    self.assertEqual(tuple(effects.pack(value)[1]), catalogue.palette(value))

    def test_saved_design_conversion_preserves_every_palette_and_alias(self):
        for value in self.choices() + list(legacy()):
            with self.subTest(value=value):
                stops = catalogue.palette(value)
                saved = design_presets.from_settings({"glow_colour": value}, "Saved colour", palette=stops)
                restored = design_presets.settings_values(json.loads(json.dumps(saved)))["glow_colour"]
                self.assertEqual(catalogue.palette(restored), stops)

    def test_custom_and_unknown_values_do_not_migrate(self):
        for value in ("custom:90:#123456,#abcdef", "future_peer_choice"):
            self.assertEqual(catalogue.migrate(value), value)
        self.assertEqual(catalogue.palette("custom:90:#123456,#abcdef"), ("#123456", "#abcdef"))
        with self.assertRaises(ValueError):
            catalogue.palette("future_peer_choice")

    def test_settings_migration_does_not_require_optional_effect_modules(self):
        with mock.patch.object(effects, "_load", side_effect=ImportError("unavailable")):
            self.assertEqual(effects.offered("glow", "signal", "match"), ("glow", "signal", "match"))
            self.assertEqual(catalogue.migrate("alloy"), "storm")


if __name__ == "__main__":
    unittest.main()
