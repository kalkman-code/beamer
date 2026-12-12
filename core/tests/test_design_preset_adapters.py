"""One passive fixture through the actual pure Mac and PC settings adapters."""

import copy
from pathlib import Path
from types import SimpleNamespace
import unittest

from core import design_presets as presets, settings_sync


class PresetAdapterTests(unittest.TestCase):
    def setUp(self):
        self.preset = presets.read_file(Path(__file__).with_name("design_preset_v1.beamerdesign"))
        self.before = dict(glow_style="beam", glow_colour="ocean", shortcut_colour="sunset", effect_length="long",
                           effect_size="large", effect_pace=2.0, effect_size_fraction=.06,
                           surprise_style=True, surprise_colour=False,
                           surprise_size=False, surprise_length=False,
                           frame_rate="quarter", shortcut_arrival=False,
                           shortcut_arrival_style="match", glow=False,
                           auth_token="synthetic-only", host="example.invalid",
                           appearance="dark", reduced_motion=True,
                           design_follow_peer="synthetic-peer")

    def test_identical_file_yields_same_supported_values_and_preserves_machine_policy(self):
        changes = presets.settings_values(self.preset)
        raw = {key: None for key in settings_sync.MAC_TOP_LEVEL}
        raw.update(crossing=copy.deepcopy(self.before), auth_token="synthetic-only")
        updated = settings_sync.apply_mac(raw, changes)
        config = SimpleNamespace(**{field: self.before.get(key)
                                    for key, field in settings_sync.PC_FIELDS.items()})
        config.crossing_methods = ["edge", "shortcut"]
        config.edge_glow = False
        config.auth_token = "synthetic-only"
        settings_sync.apply_pc(config, changes)
        mac = settings_sync.mac_values(updated)
        pc = settings_sync.pc_values(config)
        for key, value in changes.items():
            with self.subTest(key=key):
                self.assertEqual(mac[key], value)
                self.assertEqual(pc[key], value)
        self.assertEqual(pc["shortcut_colour"], "match")
        self.assertEqual(config.shortcut_colour, "match")
        settings_sync.apply_pc(config, {"shortcut_colour": "sunset"})
        self.assertEqual(settings_sync.pc_values(config)["shortcut_colour"], "sunset")
        self.assertEqual(config.shortcut_colour, "sunset")
        for key in set(self.before) - set(changes):
            self.assertEqual(updated["crossing"][key], self.before[key])
        self.assertEqual(config.frame_rate, "quarter")
        self.assertFalse(config.edge_glow)
        self.assertFalse(config.shortcut_arrival)
        self.assertEqual(config.auth_token, "synthetic-only")
        self.assertEqual(raw["crossing"], self.before)

    def test_undo_preserves_machine_changes_made_after_applying(self):
        after, snapshot = presets.apply(self.preset, self.before)
        after.update(frame_rate="half", reduced_motion=False, auth_token="rotated-synthetic")
        undone = presets.undo(after, snapshot)
        self.assertEqual({key: undone[key] for key in presets.SETTING_KEYS if key in undone},
                         {key: self.before[key] for key in presets.SETTING_KEYS if key in self.before})
        self.assertEqual(undone["frame_rate"], "half")
        self.assertFalse(undone["reduced_motion"])
        self.assertEqual(undone["auth_token"], "rotated-synthetic")

    def test_export_constructs_only_passive_data_even_with_private_config(self):
        value = presets.from_settings(self.before, "Local copy", palette=["#123456"])
        exported = presets.loads(presets.dumps(value, licence="LicenseRef-Private"))
        self.assertEqual(set(exported), {"format", "version", "name", "licence", "design"})
        self.assertEqual(set(exported["design"]),
                         {"style", "colours", "pace", "size_fraction", "arrival", "shortcut_colour"})
        self.assertEqual(exported["version"], 2)
        self.assertEqual(exported["design"]["shortcut_colour"], "sunset")
        self.assertEqual(exported["licence"], "LicenseRef-Private")
        self.assertNotIn(b"synthetic-only", presets.dumps(value, licence="LicenseRef-Private"))


if __name__ == "__main__":
    unittest.main()
