import ast
import unittest
import sys
from pathlib import Path

from core import custom_colours, effects, settings_sync


def luminance(colour):
    channels = [int(colour[index:index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [channel / 12.92 if channel <= .04045 else ((channel + .055) / 1.055) ** 2.4
              for channel in channels]
    return sum(channel * weight for channel, weight in zip(linear, (.2126, .7152, .0722)))


def contrast(first, second):
    low, high = sorted((luminance(first), luminance(second)))
    return (high + .05) / (low + .05)


class CustomColoursTests(unittest.TestCase):
    def test_editor_accepts_rgb_bytes_or_hex_but_wire_stays_canonical(self):
        for text, expected in ((" 12, 34, 255 ", "#0c22ff"), ("#Ab12Ef", "#ab12ef"),
                               ("112233", "#112233"), ("0,0,0", "#000000")):
            self.assertEqual(custom_colours.input_colour(text), expected)
            self.assertTrue(custom_colours.valid(custom_colours.make([custom_colours.input_colour(text)])))
        for text in ("256,0,0", "-1,0,0", "1.5,0,0", "1,2", "1,2,3,4", "#abc", "red"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                custom_colours.input_colour(text)

    def test_make_and_parse_canonical_solid_and_gradient(self):
        solid = custom_colours.make(["#Ab12Ef"])
        self.assertEqual(solid, "custom:0:#ab12ef")
        self.assertEqual(custom_colours.parse(solid), {"stops": ["#ab12ef"], "angle": 0})
        gradient = custom_colours.make(["#FF0000", "#00AAFF", "#102030"], angle=270)
        self.assertEqual(gradient, "custom:270:#ff0000,#00aaff,#102030")
        self.assertEqual(custom_colours.parse(gradient), {
            "stops": ["#ff0000", "#00aaff", "#102030"], "angle": 270,
        })
        self.assertTrue(custom_colours.valid(gradient))
        self.assertEqual(custom_colours.palette(gradient), ["#ff0000", "#00aaff", "#102030"])

    def test_make_rejects_out_of_contract_inputs(self):
        for stops, angle in (([], 0), (["#abc"], 0), (["#123456"], -1), (["#123456"], 360),
                             (["#123456"], True), (["red"], 0), (["#123456"] * 9, 0)):
            with self.subTest(stops=stops, angle=angle):
                with self.assertRaises(ValueError):
                    custom_colours.make(stops, angle=angle)

    def test_parse_rejects_noncanonical_or_unbounded_values(self):
        for value in ("custom:0:", "custom:0:#abc", "custom:360:#123456", "custom:01:#123456",
                      "custom:0:#123456,#123456,#123456,#123456,#123456,#123456,#123456,#123456,#123456",
                      "custom:0:#123456,red", "custom:0:#123456,#123456,#123456,#123456,#123456,#123456,#123456,#123456,#123456,#123456"):
            with self.subTest(value=value):
                self.assertIsNone(custom_colours.parse(value))
                self.assertFalse(custom_colours.valid(value))
                self.assertIsNone(custom_colours.palette(value))

    def test_endpoints_follow_screen_angle_convention_and_cover_the_bounds(self):
        self.assertEqual(custom_colours.endpoints(200, 100, 0), (0.0, 50.0, 200.0, 50.0))
        self.assertEqual(custom_colours.endpoints(200, 100, 90), (100.0, 0.0, 100.0, 100.0))
        self.assertEqual(custom_colours.endpoints(200, 100, 180), (200.0, 50.0, 0.0, 50.0))
        x0, y0, x1, y1 = custom_colours.endpoints(200, 100, 45)
        self.assertAlmostEqual(x0 + x1, 200.0)
        self.assertAlmostEqual(y0 + y1, 100.0)
        for actual, expected in zip((x0, y0, x1, y1), (25.0, -25.0, 175.0, 125.0)):
            self.assertAlmostEqual(actual, expected)

    def test_foreground_meets_wcag_text_contrast(self):
        for colour in ("#000000", "#ffffff", "#777777", "#ff2200", "#02aacc", "#eecc77"):
            ink = custom_colours.foreground(colour)
            self.assertIn(ink, ("#000000", "#ffffff"))
            self.assertGreaterEqual(contrast(ink, colour), 4.5, colour)

    def test_accent_meets_contrast_against_both_appearance_backgrounds(self):
        for colour in ("#000000", "#ffffff", "#777777", "#ff2200", "#02aacc", "#eecc77"):
            for dark, background in ((True, "#1f201c"), (False, "#e5e4dc")):
                accent = custom_colours.accent(colour, dark)
                self.assertRegex(accent, r"^#[0-9a-f]{6}$")
                self.assertGreaterEqual(contrast(accent, background), 3.0, (colour, dark, accent))

    def test_effect_pack_resolves_custom_colours(self):
        value = custom_colours.make(["#112233", "#ddeeff"], angle=40)
        name, stops = effects.pack(value)
        self.assertEqual((name, stops), ("Custom", ["#112233", "#ddeeff"]))
        self.assertEqual(stops.angle, 40)
        self.assertEqual(effects.legible(stops, True).angle, 40)
        self.assertEqual(effects.state(200, 100, "mac", "edge", stops).palette.angle, 40)
        self.assertIsNone(effects.pack("custom:360:#112233"))

    def test_classic_gradient_uses_band_bounds_and_keeps_segment_geometry_and_alpha(self):
        def paint(angle):
            palette = custom_colours.Palette(["#000000", "#ffffff"], angle)
            state = effects.state(200, 100, "mac", "edge", palette)
            pen = effects.Pen()
            effects._classic_wall(pen, state, False, 0.0, 0.0, 100.0, 1, False, 1.0,
                                  20.0, lambda _position: 1.0)
            return pen

        horizontal = paint(0)
        vertical = paint(90)
        # Glow's ten equal layers, evenly lit, stack into one fill stepped inward by a Mask.
        self.assertEqual(len(horizontal.ops), 1)
        self.assertEqual(len(horizontal.ops), len(vertical.ops))
        first_horizontal, first_vertical = horizontal.ops[0], vertical.ops[0]
        self.assertEqual(first_horizontal[2].geometry, (0.0, 50.0, 20.0, 50.0))
        self.assertEqual(first_vertical[2].geometry, (10.0, 0.0, 10.0, 100.0))
        self.assertEqual(first_horizontal[2].stops, first_vertical[2].stops)
        for horizontal_op, vertical_op in zip(horizontal.ops, vertical.ops):
            self.assertEqual(horizontal_op[1], vertical_op[1])
            self.assertEqual(horizontal_op[3:], vertical_op[3:])
        (steps,) = first_horizontal[6]
        self.assertEqual(steps.geometry, (0.0, 0.0, 20.0, 0.0))
        self.assertEqual(len(steps.values), 10)
        # source-over: n layers of 0.1 make 1 - 0.9 ** n where n of them reach.
        for k, value in enumerate(steps.values):
            self.assertAlmostEqual(first_horizontal[3] * value, 1 - .9 ** (10 - k))

    def test_custom_comet_opacity_is_a_mask_of_one_scene_point_cells(self):
        palette = custom_colours.palette(custom_colours.make(["#123456", "#abcdef"], 45))
        state = effects.state(200, 100, "mac", "edge", palette)
        pen = effects.Pen()
        pen.scale(.5, .5)
        effects._classic_wall(pen, state, True, 0, 0, 800, 1, True, 1, 20, lambda u: .2 + .8 * u)
        self.assertEqual(len(pen.ops), 3)
        masks = {op[6] for op in pen.ops}
        self.assertEqual(len(masks), 1)
        (lit,) = masks.pop()
        self.assertEqual(lit.geometry, (0.0, 0.0, 400.0, 0.0))
        self.assertEqual(len(lit.values), 400)
        for index, value in enumerate(lit.values):
            self.assertAlmostEqual(value, .2 + .8 * (index + .5) / 400)
        self.assertEqual([round(op[3], 6) for op in pen.ops], [.75, .3, .12])

    def test_single_stop_palette_is_safe_across_effect_previews(self):
        palette = custom_colours.palette(custom_colours.make(["#34aabb"]))
        self.assertEqual(palette.angle, 0)
        previews = [(effect_id, effects.effect(effect_id)) for effect_id in effects.EFFECT_IDS]
        previews.extend(effects.CLASSIC.items())
        for effect_id, effect in previews:
            with self.subTest(effect=effect_id):
                scene = effects.preview_scene(effect, 0.8, "edge", palette)
                self.assertIsInstance(scene["pens"], list)

    def test_custom_colour_is_valid_in_both_sync_envelopes_and_stays_atomic(self):
        value = custom_colours.make(["#112233", "#ddeeff"], angle=120)
        state = {"set_at": 2, "by": "", "values": {"glow_colour": value}}
        data = settings_sync.message_data(True, 2, {"glow_colour": value}, design_state=state,
                                          groups=("design",), stamps={"glow_colour": (3, "")})
        self.assertEqual(settings_sync.read(data, {})[2]["glow_colour"], value)
        self.assertEqual(settings_sync.read_design_state(data, {})["values"]["glow_colour"], value)
        merged = settings_sync.merge(data, {}, 0, (), on_here=True, now=10,
                                     current_groups=("design",))
        self.assertEqual(merged["values"], {"glow_colour": value})
        self.assertEqual(merged["stamps"], {"glow_colour": (3, "")})

    def test_mac_config_keeps_custom_colour_through_parse(self):
        repo = Path(__file__).resolve().parents[2]
        sys.path.insert(0, str(repo / "mac_app"))
        try:
            import config as mac_config
            value = custom_colours.make(["#112233", "#ddeeff"], angle=120)
            config = mac_config.parse_config({"host": "", "port": 24800, "auth_token": "",
                                              "crossing": {"glow_colour": value}})
            self.assertEqual(config.crossing["glow_colour"], value)
        finally:
            sys.path.remove(str(repo / "mac_app"))

    def test_platform_settings_validators_accept_and_reject_custom_values(self):
        repo = Path(__file__).resolve().parents[2]
        value = custom_colours.make(["#112233", "#ddeeff"], angle=120)
        malformed = "custom:999:#112233,#ddeeff"

        mac_tree = ast.parse((repo / "mac_app/settings_store.py").read_text())
        store = next(node for node in mac_tree.body
                     if isinstance(node, ast.ClassDef) and node.name == "SettingsStore")
        validate = next(node for node in store.body
                        if isinstance(node, ast.FunctionDef) and node.name == "_validate")
        mac_check = next(node for node in ast.walk(validate)
                         if isinstance(node, ast.If) and "custom_colours.valid" in ast.unparse(node.test))
        mac_namespace = {"crossing": {"glow_colour": value}, "name": "glow_colour",
                         "allowed": (), "custom_colours": custom_colours, "SettingsError": ValueError}
        exec(compile(ast.Module(body=[mac_check], type_ignores=[]), "settings_store.py", "exec"), mac_namespace)
        mac_namespace["crossing"]["glow_colour"] = malformed
        with self.assertRaises(ValueError):
            exec(compile(ast.Module(body=[mac_check], type_ignores=[]), "settings_store.py", "exec"),
                 mac_namespace)

        win_tree = ast.parse((repo / "win_app/app_config.py").read_text())
        validate = next(node for node in win_tree.body
                        if isinstance(node, ast.FunctionDef) and node.name == "validate_config")
        win_check = next(node for node in ast.walk(validate)
                         if isinstance(node, ast.If) and "config.glow_colour" in ast.unparse(node.test))
        config = type("Config", (), {"glow_colour": value})()
        win_namespace = {"config": config, "GLOW_COLOURS": (), "effects": effects,
                         "custom_colours": custom_colours,
                         "ConfigError": ValueError}
        exec(compile(ast.Module(body=[win_check], type_ignores=[]), "app_config.py", "exec"), win_namespace)
        config.glow_colour = malformed
        with self.assertRaises(ValueError):
            exec(compile(ast.Module(body=[win_check], type_ignores=[]), "app_config.py", "exec"), win_namespace)

    def test_malformed_custom_colour_is_ignored_and_keeps_local_choice(self):
        malformed = "custom:999:#112233,#ddeeff"
        data = settings_sync.message_data(True, 2, {"glow_colour": malformed, "effect_length": "long"},
                                          design_state={"set_at": 2, "by": "", "values": {
                                              "glow_colour": malformed, "effect_length": "long"}})
        values = settings_sync.read(data, {})[2]
        self.assertNotIn("glow_colour", values)
        self.assertEqual(values["effect_length"], "long")
        state = settings_sync.read_design_state(data, {})
        self.assertNotIn("glow_colour", state["values"])
        self.assertEqual(state["values"]["effect_length"], "long")


if __name__ == "__main__":
    unittest.main()
