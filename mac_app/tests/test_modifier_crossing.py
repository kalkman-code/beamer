import unittest
import tempfile
from pathlib import Path
from unittest import mock

import config
import settings_store
import test_bridge as bridge_tests
from core import feature_flags


class ModifierCrossingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = bridge_tests.CrossingWiringTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.controller = self.fixture.controller
        self.controller.cfg.crossing_modifier = "shift"
        patch = mock.patch.object(feature_flags, "MODIFIER_CROSSING_ENABLED", True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_gate_uses_flags_on_each_motion_and_drops_pressure_when_released(self):
        self.fixture._push(10)
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(self.controller.crossing.pressure, 0)
        quartz = self.controller.quartz
        with mock.patch.object(quartz, "CGEventGetFlags", return_value=quartz.kCGEventFlagMaskShift):
            self.fixture._move(1727, 558, 30)
            self.fixture._move(1727, 558, 30)
        self.fixture._push(10)
        self.assertFalse(self.controller.redirecting)
        self.assertEqual(self.controller.crossing.pressure, 0)
        with mock.patch.object(quartz, "CGEventGetFlags", return_value=quartz.kCGEventFlagMaskShift):
            self.fixture._push(10)
        self.assertTrue(self.controller.redirecting)

    def test_flag_off_retains_the_previous_crossing(self):
        with mock.patch.object(feature_flags, "MODIFIER_CROSSING_ENABLED", False):
            self.fixture._push(10)
        self.assertTrue(self.controller.redirecting)

    def test_shortcut_can_depart_and_return_without_modifier(self):
        self.fixture._double_tap()
        self.assertTrue(self.controller.redirecting)
        self.controller.set_redirecting(False)
        self.assertFalse(self.controller.redirecting)

    def test_config_accepts_only_named_physical_modifiers(self):
        raw = dict(host="", port=24820, auth_token="", crossing_modifier="alt")
        self.assertEqual(config.parse_config(raw).crossing_modifier, "alt")
        self.assertEqual(settings_store.config_to_raw(config.parse_config(raw))["crossing_modifier"], "alt")
        for bad in (None, [], True, "meta"):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse_config(dict(raw, crossing_modifier=bad))

    def test_local_preference_survives_settings_file_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = settings_store.SettingsStore(path)
            raw = settings_store.config_to_raw(settings_store.editable_default_config())
            raw["crossing_modifier"] = "cmd"
            store.save(raw)
            self.assertEqual(settings_store.SettingsStore(path).load().crossing_modifier, "cmd")
