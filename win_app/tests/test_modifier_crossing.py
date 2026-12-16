import unittest
import tempfile
from pathlib import Path
from unittest import mock

import app_config
from core import feature_flags
from links_rig import Rig


class ModifierCrossingTests(unittest.TestCase):
    def setUp(self):
        self.flag = mock.patch.object(feature_flags, "MODIFIER_CROSSING_ENABLED", True)
        self.flag.start()
        self.addCleanup(self.flag.stop)

    def test_gate_blocks_pressure_then_arms_with_either_shift_key(self):
        for key in ("shift", "shift_r"):
            with self.subTest(key=key):
                rig = Rig(crossing_modifier="shift")
                rig.push(10)
                self.assertFalse(rig.sender.redirecting)
                self.assertFalse(any(model.pressure for _peer, model in rig.sender._models))
                self.assertEqual(rig.sender.zone_models(), [])
                rig.sender.handle_jump_key(key, True)
                rig.push(4)
                self.assertTrue(rig.sender.redirecting)

    def test_only_a_blocked_push_into_the_configured_edge_explains_the_hold(self):
        rig = Rig(crossing_modifier="shift")
        rig.push(5, dx=20)
        rig.push(5, dx=0, dy=25)
        self.assertEqual(rig.alerts, [])
        rig.push(15)
        self.assertEqual(rig.alerts, ["Crossing to Mac needs a key. Hold Shift while pushing through the edge."])
        self.assertFalse(rig.sender.redirecting)
        rig.sender.handle_jump_key("shift", True)
        rig.push(4)
        self.assertTrue(rig.sender.redirecting)

    def test_inactive_edge_explains_without_arming_or_capturing(self):
        from links_rig import B
        rig = Rig(up=())
        rig.push(4)
        self.assertEqual(rig.alerts, ["Crossing to Mac is unavailable. Open Beamer on Mac to reconnect."])
        rig.bring_up(B, accepts=False)
        rig.push(4)
        self.assertIn("On Mac, change Input direction in Computers", rig.alerts[-1])
        self.assertEqual(len(rig.alerts), 2)
        self.assertEqual(rig.sender.zone_models(), [])
        self.assertFalse(rig.sender.redirecting)

    def test_unsupported_capture_and_incoming_control_keep_escape_paths(self):
        rig = Rig(crossing_modifier="shift")
        rig.sender.modifier_crossing_supported = False
        rig.push(4)
        self.assertTrue(rig.sender.redirecting)
        rig = Rig(crossing_modifier="shift")
        rig.driven = True
        self.assertFalse(rig.sender._modifier_crossing_held())

    def test_releasing_modifier_drops_pressure_before_the_next_push(self):
        rig = Rig(crossing_modifier="shift")
        rig.sender.handle_jump_key("shift", True)
        rig.push(1)
        rig.sender.handle_jump_key("shift", False)
        rig.push(10)
        self.assertFalse(rig.sender.redirecting)
        self.assertTrue(all(model.pressure == 0 for _peer, model in rig.sender._models))

    def test_flag_off_and_empty_setting_preserve_existing_crossings(self):
        with mock.patch.object(feature_flags, "MODIFIER_CROSSING_ENABLED", False):
            rig = Rig(crossing_modifier="shift")
            rig.push(4)
            self.assertTrue(rig.sender.redirecting)
        rig = Rig()
        rig.push(4)
        self.assertTrue(rig.sender.redirecting)

    def test_shortcuts_and_return_home_do_not_require_modifier(self):
        rig = Rig(crossing_modifier="shift")
        self.assertTrue(rig.sender.set_redirecting(True))
        self.assertTrue(rig.sender.set_redirecting(False))

    def test_control_uses_physical_pc_control_and_never_windows_key(self):
        rig = Rig(crossing_modifier="ctrl")
        rig.sender.handle_jump_key("ctrl", True)
        rig.push(10)
        self.assertFalse(rig.sender.redirecting)
        rig.sender.handle_jump_key("cmd_r", True)
        rig.push(4)
        self.assertTrue(rig.sender.redirecting)

    def test_config_round_trip_and_validation(self):
        config = app_config.config_from_dict({"host": "", "port": 24820, "auth_token": "", "crossing_modifier": "alt"})
        self.assertEqual(app_config.config_to_dict(config)["crossing_modifier"], "alt")
        for bad in (None, [], True, "meta"):
            with self.subTest(bad=bad), self.assertRaises(app_config.ConfigError):
                app_config.config_from_dict({"host": "", "port": 24820, "auth_token": "", "crossing_modifier": bad})

    def test_local_preference_survives_settings_file_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            config = app_config.default_config()
            config.crossing_modifier = "cmd"
            app_config.save_config(path, config)
            self.assertEqual(app_config.load_config(path, unpaired_ok=True).crossing_modifier, "cmd")
