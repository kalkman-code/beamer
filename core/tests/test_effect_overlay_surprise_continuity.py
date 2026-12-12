import unittest
from types import SimpleNamespace
from unittest import mock

from core import custom_colours, effects, surprise
from core.tests.app_methods import load_methods


class SurpriseContinuity(unittest.TestCase):
    def overlay(self):
        cls = load_methods("win_app/effect_overlay.py", "EffectOverlay", ["configure"], {
            "effects": effects, "surprise": surprise, "custom_colours": custom_colours,
            "app_config": SimpleNamespace(palette_colours=lambda _: ("#112233", "#445566")),
        })
        overlay = cls()
        overlay.player = effects.Player()
        overlay._style = None
        overlay._surprise_last_style = None
        overlay._surprise_roll = None
        overlay._fx = None
        overlay._cursor = None
        overlay._palette = ()
        overlay._push = None
        overlay._fail = lambda stage: self.fail(stage)
        return overlay

    def configure_surprise(self, overlay):
        overlay.configure("swirl_gate", "colourful", surprise_settings={
            "surprise_style": True, "surprise_colour": True,
        }, surprise_crossing=True)

    def start(self, overlay):
        overlay.player.push(10, "edge", dict(kind="edge", edge="right", x=90, y=0, w=10, h=100),
                            (99, 50), 0.4, display=(0, 0, 100, 100))

    def test_second_pressure_configuration_keeps_random_style_and_timeline(self):
        overlay = self.overlay()
        with mock.patch.object(surprise, "roll", return_value={"glow_style": "rocket"}) as roll:
            self.configure_surprise(overlay)
            self.start(overlay)
            original = overlay.player
            self.configure_surprise(overlay)
            self.assertEqual(roll.call_count, 1)
            self.assertIs(overlay.player, original)
            self.assertEqual(overlay._style, "rocket")

    def test_second_pressure_configuration_keeps_random_palette(self):
        overlay = self.overlay()
        with mock.patch.object(surprise, "roll", return_value={"palette": ("#112233",)}):
            self.configure_surprise(overlay)
            self.start(overlay)
            self.configure_surprise(overlay)
            self.assertEqual(overlay._palette, ("#112233",))

    def test_no_surprise_keeps_existing_timeline(self):
        overlay = self.overlay()
        overlay.configure("swirl_gate", "colourful")
        self.start(overlay)
        original = overlay.player
        overlay.configure("swirl_gate", "colourful")
        self.assertIs(overlay.player, original)

    def test_idle_configuration_clears_roll_and_next_crossing_rolls_again(self):
        overlay = self.overlay()
        first = {"glow_style": "rocket", "palette": ("#112233",)}
        second = {"glow_style": "swirl_gate", "palette": ("#445566",)}
        with mock.patch.object(surprise, "roll", side_effect=[first, second]) as roll:
            self.configure_surprise(overlay)
            self.start(overlay)
            self.assertTrue(overlay.player.busy)
            self.configure_surprise(overlay)
            self.assertEqual(roll.call_count, 1)
            overlay.player.push(11, "edge", dict(kind="edge", edge="right", x=90, y=0, w=10, h=100),
                                (99, 50), 0.0, display=(0, 0, 100, 100))
            overlay.player.release()
            self.assertFalse(overlay.player.busy)
            overlay.configure("swirl_gate", "colourful")
            self.assertIsNone(overlay._surprise_roll)
            self.assertEqual(roll.call_count, 1)
            self.configure_surprise(overlay)
            self.assertEqual(roll.call_count, 2)
            self.assertEqual(overlay._style, "swirl_gate")
            self.assertEqual(overlay._palette, ("#445566",))


if __name__ == "__main__":
    unittest.main()
