"""Independent Shortcut colour survives the real sharing and saved-design adapters."""

import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from core import custom_colours, design_presets, settings_sync
from core.design_library_flow import Flow
from core.tests.test_settings_sync import mac_raw, pc_config


class SharedShortcutColourTests(unittest.TestCase):
    def test_colour_only_change_gets_a_design_stamp_and_arrives_at_another_mac(self):
        before = settings_sync.mac_values(mac_raw(shortcut_colour="match"))
        after = settings_sync.mac_values(mac_raw(shortcut_colour="ocean"))
        self.assertEqual(before["shortcut_colour"], "match")
        self.assertTrue(settings_sync.changed(before, after, ("design",)))
        stamps, stamp = settings_sync.stamp_changes({}, before, after, "", now=100)
        self.assertIn("shortcut_colour", stamps)
        message = settings_sync.message_data(True, int(stamp), after, groups=("design",), stamps=stamps)
        accepted = settings_sync.read(message, {"alt_r"}, now=100, current_groups=("design",))
        self.assertIsNotNone(accepted)
        target = settings_sync.apply_mac(mac_raw(), accepted[2])
        self.assertEqual(target["crossing"]["shortcut_colour"], "ocean")

    def test_follow_snapshot_carries_custom_gradient_and_rejects_invalid_colour(self):
        gradient = custom_colours.make(["#102030", "#d0e0f0"], 135)
        self.assertTrue(settings_sync.valid_shortcut_colour(gradient))
        self.assertFalse(settings_sync.valid_shortcut_colour("bogus"))
        self.assertFalse(settings_sync.valid_shortcut_colour({}))
        values = settings_sync.mac_values(mac_raw(shortcut_colour=gradient))
        self.assertEqual(values["shortcut_colour"], gradient)
        self.assertIn("shortcut_colour", settings_sync.FOLLOW_KEYS)

    def test_v2_preset_saves_applies_and_undoes_the_independent_colour(self):
        values = settings_sync.mac_values(mac_raw(shortcut_colour="ocean"))
        preset = design_presets.from_settings(values, "Synthetic independent colours", palette=["#5fd4f4"])
        self.assertEqual(preset["version"], 2)
        loaded = design_presets.loads(design_presets.dumps(preset, licence="LicenseRef-Private"))
        later = {**values, "shortcut_colour": "sunset"}
        applied, snapshot = design_presets.apply(loaded, later)
        self.assertEqual(applied["shortcut_colour"], "ocean")
        self.assertEqual(design_presets.undo(applied, snapshot)["shortcut_colour"], "sunset")
        malformed = copy.deepcopy(preset)
        malformed["design"]["shortcut_colour"] = "bogus"
        with self.assertRaises(ValueError):
            design_presets.normalise(malformed)

    def test_v1_presets_keep_their_format_and_restore_crossing_inheritance(self):
        preset = design_presets.from_settings({"glow_colour": "custom:0:#123456"}, "Synthetic legacy")
        self.assertEqual(preset["version"], 1)
        self.assertNotIn("shortcut_colour", preset["design"])
        self.assertEqual(design_presets.settings_values(preset)["shortcut_colour"], "match")

    def test_library_flow_captures_and_restores_the_shortcut_colour(self):
        values = settings_sync.mac_values(mac_raw(shortcut_colour="ocean"))
        def commit(changes):
            values.update(changes)
            return True
        with tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve()) as folder:
            flow = Flow(Path(folder), lambda: dict(values), commit, lambda: False, lambda colour: ["#5fd4f4"])
            entry = flow.save("Synthetic saved colours")
            values["shortcut_colour"] = "sunset"
            flow.apply(entry["preset"])
            self.assertEqual(values["shortcut_colour"], "ocean")
            flow.undo()
            self.assertEqual(values["shortcut_colour"], "sunset")

    def test_qt_adapter_preserves_the_independent_colour(self):
        config = SimpleNamespace(glow_colour="signal")
        settings_sync.apply_pc(config, {"shortcut_colour": "ocean"})
        self.assertEqual(config.glow_colour, "signal")
        self.assertEqual(config.shortcut_colour, "ocean")
        self.assertEqual(settings_sync.pc_values(pc_config())["shortcut_colour"], "match")


if __name__ == "__main__":
    unittest.main()
