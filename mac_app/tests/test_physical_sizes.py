import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_crossing_page_machines as fixture
from core import screen_sizes, ways


class ResolutionEditorTests(unittest.TestCase):
    release_windows = fixture.Page.release_windows
    setUp = fixture.Page.setUp
    build = fixture.Page.build

    def test_detected_values_can_be_replaced_and_restored(self):
        window = self.build([(fixture.BEE, fixture.token(100), "Bee", {"side": "right"})])
        settings = self.store.current()
        own = settings["machine_id"]
        settings["layout"] = ways.derive_layout(settings, gap=0)
        screen = dict(x=0, y=0, w=1920, h=1080, mm_w=480, mm_h=270)
        settings["layout"][own]["displays"] = {"0": screen}
        settings["layout"][fixture.BEE]["displays"] = {"0": {**screen, "mm_w": 960, "mm_h": 540}}
        self.store.save_settings(settings)
        window._show_arrangement()
        editor = window.crossing_page.screen_editor
        editor.select(fixture.BEE, "0")
        self.assertEqual((editor.width.stringValue(), editor.height.stringValue()), ("1920", "1080"))
        editor.width.setStringValue_("2560")
        editor.height.setStringValue_("1440")
        editor.apply.view.performClick_(None)
        tile = self.store.current()["layout"][fixture.BEE]
        self.assertEqual(screen_sizes.saved_resolution(tile, "0"), (2560, 1440))
        self.assertEqual(tile["x"], settings["layout"][fixture.BEE]["x"])
        editor.auto.view.performClick_(None)
        self.assertIsNone(screen_sizes.saved_resolution(self.store.current()["layout"][fixture.BEE], "0"))

    def test_trap_recovery_range_validation_and_auto(self):
        window = self.build([(fixture.BEE, fixture.token(100), "Bee", {"side": "right"})])
        settings = self.store.current()
        own = settings["machine_id"]
        settings["layout"] = ways.derive_layout(settings, gap=0)
        settings["layout"][own]["displays"] = {
            "0": dict(x=0, y=0, w=1728, h=1117, pixel_w=3456, pixel_h=2234),
        }
        settings["layout"][fixture.BEE]["displays"] = {
            "0": dict(x=0, y=0, w=3440, h=1440, pixel_w=3440, pixel_h=1440),
        }
        self.store.save_settings(settings)
        window._show_arrangement()
        editor = window.crossing_page.screen_editor
        editor.select(fixture.BEE, "0")

        # Reject 14400 (>4x detected 1440) and below-minimum input before applying.
        editor.width.setStringValue_("3440")
        editor.height.setStringValue_("14400")
        editor.apply.view.performClick_(None)
        self.assertIsNone(screen_sizes.saved_resolution(self.store.current()["layout"][fixture.BEE], "0"))
        self.assertIn("13760", editor.feedback.view.stringValue())
        self.assertIn("5760", editor.feedback.view.stringValue())

        editor.width.setStringValue_("200")
        editor.height.setStringValue_("1080")
        editor.apply.view.performClick_(None)
        self.assertIn("320", editor.feedback.view.stringValue())
        self.assertIn("16384", editor.feedback.view.stringValue())

        # In-range tall custom size followed by native 3440x1440 succeeds and clears feedback.
        editor.width.setStringValue_("3440")
        editor.height.setStringValue_("5760")
        editor.apply.view.performClick_(None)
        self.assertEqual(screen_sizes.saved_resolution(self.store.current()["layout"][fixture.BEE], "0"), (3440, 5760))
        self.assertEqual(editor.feedback.view.stringValue(), "")

        editor.width.setStringValue_("3440")
        editor.height.setStringValue_("1440")
        editor.apply.view.performClick_(None)
        self.assertEqual(screen_sizes.saved_resolution(self.store.current()["layout"][fixture.BEE], "0"), (3440, 1440))
        self.assertEqual(editor.feedback.view.stringValue(), "")

        # A pre-existing 3440x14400 trapped layout recovers via Apply or Auto.
        trapped = self.store.current()
        own_tile = trapped["layout"][own]
        bee_tile = trapped["layout"][fixture.BEE]
        scale = screen_sizes.pixel_scale(own_tile, ways._display_frames(own_tile))
        trapped["layout"][fixture.BEE] = screen_sizes.resized(
            bee_tile, ways._display_frames(bee_tile)[0], "0", (3440, 14400), {"left"},
            auto=False, desk_scale=scale,
        )
        self.store.save_settings(trapped)
        window._show_arrangement()
        editor.select(fixture.BEE, "0")
        editor.width.setStringValue_("3440")
        editor.height.setStringValue_("1440")
        editor.apply.view.performClick_(None)
        self.assertEqual(screen_sizes.saved_resolution(self.store.current()["layout"][fixture.BEE], "0"), (3440, 1440))
        self.assertEqual(editor.feedback.view.stringValue(), "")

        self.store.save_settings(trapped)
        window._show_arrangement()
        editor.select(fixture.BEE, "0")
        editor.auto.view.performClick_(None)
        self.assertIsNone(screen_sizes.saved_resolution(self.store.current()["layout"][fixture.BEE], "0"))
        self.assertEqual(editor.feedback.view.stringValue(), "")

if __name__ == "__main__":
    unittest.main()
