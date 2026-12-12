"""Exercise real settings adapters and link decisions without loading either GUI toolkit."""

import json
from pathlib import Path
import tempfile
import unittest

from core import colour_catalogue, crossing_designs, custom_colours, effects, ignored, protocol, settings_sync
from core.tests.app_methods import load_methods
from core.tests.settings_behaviour import mac_adapter
from core.tests.test_settings_per_key_desks import Desks


class CustomColourAdapterTests(unittest.TestCase):
    def test_named_colours_keep_their_appearance_in_both_settings_formats(self):
        config, to_raw = mac_adapter()
        desks = Desks(self, ("mac", "win"))
        import app_config

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            pc = desks.apps[1].cfg()
            for value in ("signal", "colourful", "ocean", "sunset", "mono", "aurora", *effects.PACK_IDS):
                with self.subTest(value=value):
                    mac = config.parse_config({"host": "", "port": 24800, "auth_token": "",
                                               "trigger_key": "cmd_r", "crossing": {"glow_colour": value}})
                    loaded_mac = config.parse_config(json.loads(json.dumps(to_raw(mac)))).crossing["glow_colour"]
                    self.assertEqual(loaded_mac, colour_catalogue.migrate(value))
                    self.assertEqual(colour_catalogue.palette(loaded_mac), colour_catalogue.palette(value))
                    pc.glow_colour = value
                    app_config.save_config(path, pc)
                    loaded_pc = app_config.load_config(path, unpaired_ok=True).glow_colour
                    self.assertEqual(loaded_pc, colour_catalogue.migrate(value))
                    self.assertEqual(colour_catalogue.palette(loaded_pc), colour_catalogue.palette(value))

    def test_mac_settings_validation_and_serialisation_round_trip(self):
        config, to_raw = mac_adapter()
        import crossing

        namespace = {name: getattr(crossing, name) for name in (
            "CORNERS", "EDGES", "GLOW_COLOURS", "GLOW_STYLES", "HAPTIC_FEELS", "HAPTIC_STEPS", "METHODS", "NOTCH_STYLES")}
        namespace.update(effects=effects, custom_colours=custom_colours, ignored=ignored, crossing_designs=crossing_designs, protocol=protocol,
                         SettingsError=ValueError, KEY_NAME_TO_CODE={"cmd_r"}, parse_mac=lambda value: None,
                         return_edge=__import__("core.return_edge", fromlist=["PARTS"]))
        store = load_methods("mac_app/settings_store.py", "SettingsStore", ("_validate",), namespace)()
        for stops, angle in ((["#123456"], 0), (["#123456", "#abcdef", "#654321"], 147)):
            value = custom_colours.make(stops, angle)
            cfg = config.parse_config({"host": "", "port": 24800, "auth_token": "", "trigger_key": "cmd_r",
                                       "crossing": {"glow_colour": value}})
            store._validate(cfg)
            saved = json.loads(json.dumps(to_raw(cfg)))
            self.assertEqual(config.parse_config(saved).crossing["glow_colour"], value)
        cfg.crossing["glow_colour"] = "custom:360:#123456"
        with self.assertRaises(ValueError):
            store._validate(cfg)

    def test_pc_settings_file_round_trip_and_invalid_update_keeps_previous(self):
        # The fixture loads the pure platform adapters, never the Qt application module.
        desks = Desks(self, ("mac", "win"))
        import app_config

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            cfg = desks.apps[1].cfg()
            for stops, angle in ((["#123456"], 0), (["#123456", "#abcdef"] * 4, 317)):
                value = custom_colours.make(stops, angle)
                cfg.glow_colour = value
                app_config.save_config(path, cfg)
                loaded = app_config.load_config(path, unpaired_ok=True)
                self.assertEqual(loaded.glow_colour, value)
                self.assertEqual(app_config.palette_colours(loaded.glow_colour).angle, angle)
            cfg.glow_colour = "custom:400:#123456"
            with self.assertRaises(app_config.ConfigError):
                app_config.save_config(path, cfg)
            self.assertEqual(app_config.load_config(path, unpaired_ok=True).glow_colour, value)

    def test_mac_pc_and_reconnecting_third_machine_share_stops_and_angle(self):
        desks = Desks(self, ("mac", "win", "win"))
        desks.apps[0]._set_same(True)
        desks.apps[0].sent.clear()
        desks.link(0, 1)
        gradient = custom_colours.make(["#123456", "#abcdef", "#654321"], 217)
        desks.edit(0, glow_colour=gradient)
        self.assertEqual(desks.apps[1].values()["glow_colour"], gradient)
        desks.link(2, 0)
        desks.link(2, 1)
        self.assertEqual(desks.apps[2].values()["glow_colour"], gradient)
        solid = custom_colours.make(["#fedcba"])
        desks.edit(1, glow_colour=solid)
        self.assertTrue(all(app.values()["glow_colour"] == solid for app in desks.apps))
        desks.edit(2, glow_colour="ocean")
        self.assertTrue(all(app.values()["glow_colour"] == "ocean" for app in desks.apps))

    def test_legacy_colour_validator_ignores_custom_value_and_keeps_preset(self):
        value = custom_colours.make(["#123456", "#abcdef"], 73)
        message = settings_sync.message_data(True, 2, {"glow_colour": value, "effect_length": "long"})
        local = {"glow_colour": "ocean", "effect_length": "normal"}
        for key, incoming in message["design"].items():
            if key == "glow_colour" and incoming in settings_sync.GLOW_COLOURS:
                local[key] = incoming
            elif key == "effect_length" and incoming in settings_sync.LENGTHS:
                local[key] = incoming
        self.assertEqual(local, {"glow_colour": "ocean", "effect_length": "long"})
