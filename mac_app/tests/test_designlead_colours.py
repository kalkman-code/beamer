"""Pure UA-10: compare production effect commands for two different palettes."""

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import time
import unittest
from core import effects, custom_colours
import pages
from design_page_model import colour_role, shortcut_colour, style_entries, valid_shortcut_colour


def commands(value):
    if isinstance(value, (list, tuple)):
        return tuple(commands(item) for item in value)
    if isinstance(value, dict):
        return tuple((key, commands(item)) for key, item in value.items())
    if hasattr(value, "__dict__"):
        return commands(vars(value))
    return value


def frames(style, palette):
    fx = effects.preview_effect(style)
    return tuple(commands(effects.preview_scene(fx, t, "edge", palette)["pens"])
                 for t in (.3, .8, 1.3))


class ColourRoleTests(unittest.TestCase):
    def test_shortcut_runtime_gets_its_own_colour_without_mutating_crossing(self):
        path = Path(__file__).resolve().parents[1] / "effects_overlay.py"
        tree = ast.parse(path.read_text())
        node = next(item for cls in tree.body if isinstance(cls, ast.ClassDef) for item in cls.body
                    if isinstance(item, ast.FunctionDef) and item.name == "_switched")
        node.decorator_list = []
        namespace = {"effects": effects, "time": time}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
        crossing = {"glow_colour": "signal", "shortcut_colour": "ocean", "glow_style": "glow",
                    "shortcut_arrival_style": "locator"}
        owner = SimpleNamespace(controller=SimpleNamespace(cfg=SimpleNamespace(crossing=crossing)),
            box=(0, 0, 100, 100), _begin=mock.Mock(),
            _display=lambda point: ((0, 0, 100, 100), point), player=mock.Mock(), _run=mock.Mock())
        namespace["_switched"](owner, 10, 20)
        self.assertEqual(owner._begin.call_args.kwargs["feel"]["glow_colour"], "ocean")
        self.assertTrue(owner._begin.call_args.kwargs["force"])
        self.assertEqual(crossing["glow_colour"], "signal")

    def test_fixed_and_editable_roles_agree_with_production_frames(self):
        for key, _name, _detail in style_entries(pages.style_groups()):
            with self.subTest(style=key):
                enabled, reason = colour_role("crossing", key)
                self.assertTrue(reason)
                changed = frames(key, ("#ff0000", "#00ff00", "#0000ff")) != frames(
                    key, ("#ffff00", "#ff00ff", "#00ffff"))
                self.assertEqual(enabled, changed, reason)

    def test_two_portals_explains_its_lock_for_both_moments_and_match(self):
        reason = "Built-in blue departure and orange arrival. Custom colours do not apply."
        for moment, style, crossing in (("crossing", "two_portals", "glow"),
                                        ("switch", "two_portals", "glow"),
                                        ("switch", "match", "two_portals")):
            self.assertEqual(colour_role(moment, style, crossing), (False, reason))

    def test_ring_and_departure_band_name_their_actual_effect(self):
        self.assertEqual(colour_role("crossing", "glow"),
                         (True, "Colours the departure band as pressure builds."))
        self.assertEqual(colour_role("switch", "locator"),
                         (True, "Colours the ring around the arriving pointer."))

    def test_shake_uses_fixed_colours_and_no_standard_artwork(self):
        for style in ("standard", "cloud-dust", "firefly-flick"):
            enabled, reason = colour_role("shake", style)
            self.assertFalse(enabled)
            self.assertTrue(reason)

    def test_independent_shortcut_palette_and_crossing_inheritance(self):
        gradient = custom_colours.make(["#112233", "#aabbcc"], 90)
        crossing = {"glow_colour": "signal", "shortcut_colour": gradient}
        self.assertEqual(shortcut_colour(crossing), gradient)
        crossing["glow_colour"] = "sunset"
        self.assertEqual(shortcut_colour(crossing), gradient)
        crossing["shortcut_colour"] = "match"
        self.assertEqual(shortcut_colour(crossing), "sunset")
        self.assertTrue(valid_shortcut_colour(gradient))
        self.assertFalse(valid_shortcut_colour("bogus"))
        self.assertFalse(valid_shortcut_colour(None))


if __name__ == "__main__":
    unittest.main()
