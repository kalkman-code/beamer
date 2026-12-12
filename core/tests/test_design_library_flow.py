"""Exercise actions with an in-memory settings transaction, never native settings."""

import tempfile
import unittest
from pathlib import Path

from core import design_presets as presets
from core.design_library_flow import Flow


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve())
        self.addCleanup(self.directory.cleanup)
        self.values = dict(glow_style="glow", glow_colour="custom:0:#336699",
                           effect_pace=1.0, effect_size_fraction=.045,
                           effect_length="normal", effect_size="medium", shortcut_arrival_style="match",
                           frame_rate="quarter", shortcut_arrival=False)
        self.locked = False
        self.commits = 0
        def commit(values):
            self.commits += 1
            self.values.update({key: values[key] for key in presets.SETTING_KEYS})
            return True
        self.flow = Flow(self.directory.name, lambda: dict(self.values), commit,
                         lambda: self.locked, lambda colour: ["#336699"])

    def test_import_and_preview_do_not_commit(self):
        entry = self.flow.save("Quiet")
        self.flow.changes(entry["preset"])
        self.assertEqual(self.commits, 0)

    def test_apply_and_undo_include_style_shuffle(self):
        self.values["surprise_style"] = True
        entry = self.flow.save("Fixed")
        self.flow.apply(entry["preset"])
        self.assertFalse(self.values["surprise_style"])
        self.flow.undo()
        self.assertTrue(self.values["surprise_style"])

    def test_pace_in_change_summary_is_rounded(self):
        from core import effects
        self.values["effect_pace"] = 1.7861673810840708
        self.values["effect_length"] = effects.length_preset(self.values["effect_pace"])
        entry = self.flow.save("Rounded")
        summary = self.flow.changes(entry["preset"])
        self.assertIn("effect pace: 1.79× → 1.79×", summary)
        self.assertNotIn("1.786167", summary)

    def test_follow_lock_allows_save_but_prevents_apply_and_undo(self):
        self.locked = True
        entry = self.flow.save("Quiet")
        with self.assertRaises(ValueError):
            self.flow.apply(entry["preset"])
        with self.assertRaises(ValueError):
            self.flow.undo()
        self.assertEqual(self.commits, 0)

    def test_undo_preserves_new_machine_policy(self):
        entry = self.flow.save("Quiet")
        entry["preset"]["design"]["pace"] = 2.0
        self.flow.apply(entry["preset"])
        self.values["frame_rate"] = "half"
        self.values["shortcut_arrival"] = True
        self.flow.undo()
        self.assertEqual(self.values["effect_pace"], 1.0)
        self.assertEqual(self.values["frame_rate"], "half")
        self.assertTrue(self.values["shortcut_arrival"])

    def test_failed_save_does_not_create_undo(self):
        entry = self.flow.save("Quiet")
        self.flow.commit = lambda values: False
        with self.assertRaises(ValueError):
            self.flow.apply(entry["preset"])
        self.assertIsNone(self.flow.snapshot)

    def test_removal_of_active_design_uses_built_in_fallback(self):
        entry = self.flow.save("Quiet")
        self.flow.apply(entry["preset"])
        self.flow.delete(entry)
        self.assertEqual(self.values["glow_style"], "glow")
        self.assertEqual(self.flow.library.list(), [])

    def test_remix_retains_terms_after_restart(self):
        entry = self.flow.save("Original", "Creator")
        entry["preset"]["licence"] = "CC-BY-4.0"
        self.flow.apply(entry["preset"])
        self.values["effect_pace"] = 1.2
        reopened = Flow(self.directory.name, lambda: dict(self.values), self.flow.commit,
                        lambda: False, lambda colour: ["#336699"])
        remix = reopened.save("Remix", "Replacement")["preset"]
        self.assertEqual(remix["licence"], "CC-BY-4.0")
        self.assertEqual(remix["author"], "Creator")


if __name__ == "__main__":
    unittest.main()
