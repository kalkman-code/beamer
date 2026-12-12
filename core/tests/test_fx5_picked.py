"""Only selected effects reach the design choices and the settings wire."""

import unittest

from core import effects, settings_sync


PICKED = ("swirl_gate", "ko_burst", "pipe_pop", "ink-splat", "slingshot", "rocket",
          "trapdoor", "bubble", "lightning_hop", "charge_orb", "two_portals")
RETIRED = {
    "dig_through": ("clay",),
    "paper-tear": ("plain_paper", "warm_paper", "blue_paper"),
    "teleporter": ("scanline",),
    "whoosh": ("speed",),
    "painted_tunnel": ("brushwork",),
    "blink": ("blink_sunday_print", "blink_halftone", "blink_felt_tip"),
    "capillary": ("indigo_ink", "matcha", "terracotta"),
    "viscous_drop": (),
    "sumi_bloom": (),
    "light_slit": ("neon", "vaporwave", "cyber"),
    "hyperdrive": (),
    "wormhole": (),
}


class PickedEffectsTests(unittest.TestCase):
    def test_picked_effects_remain_available_to_crossings_switches_and_sync(self):
        switch_ids = {value for _title, choices in effects.switch_style_groups() for value, _name in choices}
        for style in PICKED:
            with self.subTest(style=style):
                self.assertIn(style, effects.EFFECT_IDS)
                self.assertIn(style, switch_ids)
                self.assertIsNotNone(effects.preview_effect(style))
                self.assertTrue(settings_sync._valid("glow_style", style, ()))
                self.assertTrue(settings_sync._valid("shortcut_arrival_style", style, ()))

    def test_retired_effects_and_packs_are_absent_from_all_choices_and_sync(self):
        styles = {style for _module, _title, ids, _packs in effects.DIRECTIONS for style in ids}
        switch_ids = {value for _title, choices in effects.switch_style_groups() for value, _name in choices}
        colours = {value for _title, choices in effects.colour_groups(()) for value, _name in choices}
        for style, packs in RETIRED.items():
            with self.subTest(style=style):
                self.assertNotIn(style, styles)
                self.assertNotIn(style, effects.EFFECT_IDS)
                self.assertNotIn(style, switch_ids)
                self.assertIsNone(effects.preview_effect(style))
                self.assertIs(effects.switch_effect(style, "glow"), effects.LOCATOR)
                self.assertFalse(settings_sync._valid("glow_style", style, ()))
                self.assertFalse(settings_sync._valid("shortcut_arrival_style", style, ()))
                for pack in packs:
                    self.assertNotIn(pack, colours)
                    self.assertNotIn(pack, effects.PACK_IDS)
                    self.assertFalse(settings_sync._valid("glow_colour", pack, ()))

    def test_saved_retired_choices_migrate_to_offered_defaults(self):
        for style, packs in RETIRED.items():
            for pack in packs or ("colourful",):
                expected_style = "beam" if style == "light_slit" else "glow"
                with self.subTest(style=style, pack=pack):
                    self.assertEqual(effects.offered(style, pack, style), (expected_style, "colourful", "match"))
        self.assertEqual(effects.offered("light_slit", "neon", "hyperdrive"), ("beam", "colourful", "match"))
        for style in PICKED:
            self.assertEqual(effects.offered(style, "mono", style), (style, "mono", style))
