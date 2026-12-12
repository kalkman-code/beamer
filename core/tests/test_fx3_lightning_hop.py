import unittest
from types import SimpleNamespace

from core import effects
from core import fx_lightning_hop as module


class SignatureColourTests(unittest.TestCase):
    def test_bolt_and_ink_supply_contrast_on_both_wallpapers(self):
        def luminance(colour):
            channels = effects.parse_colour(colour)[:3]
            linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
            return sum(v * weight for v, weight in zip(linear, (0.2126, 0.7152, 0.0722)))
        for wallpaper, colour in (("#ffffff", "#191817"), ("#171a20", module.SIGNATURE)):
            signature = luminance(colour)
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
        allowed = {effects.parse_colour(c) for c in (*module.PALETTE, "#000000", "#ffffff")}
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
                            self.assertIn(colour, allowed)
                        self.assertIn(effects.parse_colour(module.SIGNATURE), {op[2] for op in first.ops})
                        self.assertIn(effects.parse_colour("#2b6cb0"), {op[2] for op in first.ops})

    def test_colour_packs_retain_ids_with_cartoon_print_colours(self):
        for name, colours in module.PACKS.values():
            self.assertEqual(colours, list(module.PALETTE))
