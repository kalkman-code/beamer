import random
import unittest

from core import effects, surprise


class SurpriseTests(unittest.TestCase):
    def test_disabled_properties_keep_the_normal_design(self):
        settings = {"glow_style": "beam", "effect_length": "normal", "effect_size": "medium"}
        self.assertEqual(surprise.roll(settings, ("#123456",)), {})

    def test_style_uses_only_ticked_styles_and_never_repeats(self):
        settings = {"surprise_style": True, "surprise_style_pool": "selected", "surprise_styles": ["glow", "beam"]}
        rng = random.Random(4)
        first = surprise.roll(settings, (), rng=rng, previous_style="glow")
        second = surprise.roll(settings, (), rng=rng, previous_style=first["glow_style"])
        self.assertIn(first["glow_style"], settings["surprise_styles"])
        self.assertIn(second["glow_style"], settings["surprise_styles"])
        self.assertNotEqual(first["glow_style"], second["glow_style"])

    def test_all_style_pool_contains_only_offered_crossing_styles(self):
        settings = {"surprise_style": True, "surprise_style_pool": "all", "surprise_styles": []}
        choices = {surprise.roll(settings, (), rng=random.Random(seed))["glow_style"] for seed in range(100)}
        self.assertGreater(len(choices), 1)
        self.assertLessEqual(choices, set(effects.CLASSIC) | set(effects.EFFECT_IDS))

    def test_colour_is_chosen_from_the_current_palette(self):
        palette = ("#112233", "#aabbcc")
        result = surprise.roll({"surprise_colour": True}, palette, rng=random.Random(2))
        self.assertIn(result["palette"][0], palette)

    def test_random_size_and_length_stay_inside_sensible_bounds(self):
        settings = {"surprise_size": True, "surprise_length": True}
        result = surprise.roll(settings, (), rng=random.Random(7))
        self.assertGreaterEqual(result["effect_size_fraction"], surprise.MIN_SIZE)
        self.assertLessEqual(result["effect_size_fraction"], surprise.MAX_SIZE)
        self.assertGreaterEqual(result["effect_pace"], surprise.MIN_PACE)
        self.assertLessEqual(result["effect_pace"], surprise.MAX_PACE)
        self.assertIn(result["effect_size"], tuple(value for value, _ in effects.SIZES))
        self.assertIn(result["effect_length"], tuple(value for value, _ in effects.LENGTHS))


if __name__ == "__main__":
    unittest.main()
