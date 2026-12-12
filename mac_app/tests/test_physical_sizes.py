import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_crossing_page_machines as fixture
from core import screen_sizes, ways


class ResolutionEditorTests(unittest.TestCase):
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

if __name__ == "__main__":
    unittest.main()
