"""Featured controls preserve their presentation state when the catalogue rebuilds."""

import unittest

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from core.i18n import tr
from effect_library import EffectLibrary


class FeaturedLibraryStateTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        groups = [("Family", [("quiet", "Quiet effect", tr("Quiet")),
                              ("medium", "Medium effect", tr("Medium")),
                              ("showpiece", "Showpiece effect", tr("Showpiece"))])]
        self.choice = EffectLibrary(
            groups, "quiet", on_change=lambda: None, on_audition=lambda *_: None,
            on_shuffle=lambda *_: None,
            browser_state={"category": "All", "favourites": [], "expanded": False})

    def tearDown(self):
        self.choice.view.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_expanding_the_catalogue_hides_featured_intensity(self):
        self.assertFalse(self.choice.featured_intensity.isHidden())
        self.choice._set_expanded(True)
        self.assertTrue(self.choice.featured_intensity.isHidden())
        self.choice._set_expanded(False)
        self.assertFalse(self.choice.featured_intensity.isHidden())

    def test_rebuilt_shuffle_keeps_the_library_enabled_state(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                self.choice.set_enabled(enabled)
                self.choice._refresh_featured()
                self.assertEqual(self.choice.featured_buttons["__shuffle__"].isEnabled(), enabled)


if __name__ == "__main__":
    unittest.main()
