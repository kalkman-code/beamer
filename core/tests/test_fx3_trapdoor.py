import unittest
from types import SimpleNamespace

from core import effects
from core import fx_trapdoor as module


class SignatureColourTests(unittest.TestCase):
    def test_signature_line_contrasts_with_light_and_dark_wallpapers(self):
        def luminance(colour):
            channels = effects.parse_colour(colour)[:3]
            linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
            return sum(v * weight for v, weight in zip(linear, (0.2126, 0.7152, 0.0722)))
        signature = luminance(module.SIGNATURE)
        for wallpaper in ("#ffffff", "#171a20"):
            background = luminance(wallpaper)
            contrast = (max(signature, background) + 0.05) / (min(signature, background) + 0.05)
            self.assertGreaterEqual(contrast, 3)

    def state(self, palette, kind, dark, reduced):
        return effects.state(1200, 800, "mac", "edge", palette,
                             dark=dark, reduced=reduced,
                             point=effects.point(1199, 400), edge="right", since=0.08,
                             region=SimpleNamespace(kind="edge", edge="right"),
                             pressure=0.8, along=0.5, tick=None)

    def test_signature_ignores_unrelated_user_palette_in_both_halves_and_modes(self):
        materials = {effects.parse_colour(c) for c in (module.SIGNATURE, module.INK, module.PAPER,
                     module.VOID, module.WOOD_LIGHT, module.WOOD_GRAIN, module.STEEL, module.STEEL_LIGHT)}
        for kind in ("depart", "arrive"):
            for dark in (False, True):
                for reduced in (False, True):
                    with self.subTest(kind=kind, dark=dark, reduced=reduced):
                        first = effects.draw(module.EFFECTS[0], kind, self.state(["#ff0000", "#00ff00"], kind, dark, reduced))
                        second = effects.draw(module.EFFECTS[0], kind, self.state(["#0000ff"], kind, dark, reduced))
                        self.assertEqual(first.ops, second.ops)
                        for op in first.ops:
                            colour = op[2]
                            self.assertIsInstance(colour, tuple)
                            self.assertIn(colour, materials)
                        paints = {op[2] for op in first.ops}
                        self.assertIn(effects.parse_colour(module.SIGNATURE), paints)
                        self.assertIn(effects.parse_colour(module.STEEL), paints)

    def test_colour_pack_shows_timber_metal_and_opening(self):
        for name, colours in module.PACKS.values():
            self.assertEqual(colours, [module.SIGNATURE, module.STEEL, module.VOID])
