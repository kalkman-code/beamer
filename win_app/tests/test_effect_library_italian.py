"""The selected Design library adapts at the supported minimum in Italian."""
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(1, str(Path(__file__).resolve().parents[2]))

from core import i18n
import theme
import tokens
import test_design_tiles as design_tests


class ItalianLibraryGeometryTests(unittest.TestCase):
    fixture_language = "it"
    tearDown = design_tests.DesignLibraryTest.tearDown
    settle = design_tests.DesignLibraryTest.settle

    def setUp(self):
        previous_language, previous_dark = i18n.language(), theme.is_dark()
        self.addCleanup(i18n.install, previous_language)
        self.addCleanup(theme.set_dark, previous_dark)
        design_tests.DesignLibraryTest.setUp(self)
        self.assertEqual(i18n.language(), "it")
        self.window._open_design_picker()

    def test_family_picker_and_preview_stage_fit_at_minimum_and_wide_sizes(self):
        self.assertEqual(next(iter(self.choice._family_cards)), i18n.tr("Glow"))
        self.assertNotEqual(i18n.tr("Glow"), "Glow")
        for appearance in ("dark", "light"):
            self.window._apply_appearance(appearance)
            for width, height in ((640, 600), (900, 760)):
                self.window.resize(width, height)
                self.settle()
                library = self.choice.view
                preview = self.window.effect_preview
                with self.subTest(appearance=appearance, width=width):
                    self.assertEqual(self.window.width(), width)
                    self.assertTrue(library.isVisible())
                    self.assertTrue(preview.isVisible())
                    self.assertEqual(library.width(), preview.width())
                    self.assertEqual(preview.height(), round(preview.width() / tokens.DESIGN_EDITOR_PREVIEW_ASPECT))
                    self.assertLessEqual(self.choice.family_area.width(), library.width())


if __name__ == "__main__":
    unittest.main()
