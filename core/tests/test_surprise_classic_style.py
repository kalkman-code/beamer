import ast
import __future__
from pathlib import Path
from types import SimpleNamespace
import unittest

from core import custom_colours, effects, surprise


ROOT = Path(__file__).resolve().parents[2]
COLOURS = ["#4488cc", "#cc8844"]


def method(path, class_name, name, namespace):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    function = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == name)
    module = ast.Module(body=[function], type_ignores=[])
    exec(compile(module, str(ROOT / path), "exec", flags=__future__.annotations.compiler_flag), namespace)
    return namespace[name]


class SurpriseClassicStyleTest(unittest.TestCase):
    def test_property_only_surprise_preserves_classic_style(self):
        common = dict(effects=effects, custom_colours=custom_colours, surprise=surprise)
        mac = method("mac_app/effects_overlay.py", "EffectsOverlay", "_begin", dict(
            common, palette=lambda _: COLOURS,
            style_is_effect=lambda value: value in effects.EFFECT_IDS,
            reduce_motion=lambda: False, dark_appearance=lambda: True,
            desktop_mac=SimpleNamespace(monitors=lambda: [])))
        qt = method("win_app/effect_overlay.py", "EffectOverlay", "configure", dict(
            common, app_config=SimpleNamespace(palette_colours=lambda _: COLOURS)))
        for style in ("glow", "beam"):
            for property_name in ("surprise_colour", "surprise_size", "surprise_length"):
                settings = dict(glow_style=style, glow_colour="colourful", **{property_name: True})
                controller = SimpleNamespace(cfg=SimpleNamespace(crossing=settings),
                                             _current_desktop_bounds=lambda: (0, 0, 1920, 1080))
                overlay = SimpleNamespace(controller=controller, player=effects.Player(), fx=None,
                                          _surprise_last_style=None, _notch=lambda: None)
                mac(overlay)
                with self.subTest(platform="Mac", style=style, property=property_name):
                    self.assertEqual(style, overlay.fx.id)
                overlay = SimpleNamespace(player=effects.Player(), _style=None, _fx=None, _cursor=None,
                                          _surprise_last_style=None, _fail=lambda _: None)
                qt(overlay, style, "colourful", surprise_settings=settings, surprise_crossing=True)
                with self.subTest(platform="Qt", style=style, property=property_name):
                    self.assertEqual(style, overlay._fx.id)


if __name__ == "__main__":
    unittest.main()
