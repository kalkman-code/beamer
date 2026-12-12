"""Featured controls preserve their presentation state when the catalogue rebuilds."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import effect_library
from core.i18n import tr


class FeaturedLibraryStateTests(unittest.TestCase):
    def setUp(self):
        groups = [("Family", [("quiet", "Quiet effect", tr("Quiet")),
                              ("medium", "Medium effect", tr("Medium")),
                              ("showpiece", "Showpiece effect", tr("Showpiece"))])]
        self.choice = effect_library.EffectLibrary(
            groups, on_shuffle=lambda *_: None,
            featured_recent=("medium",),
            browser_state={"category": "All", "favourites": [], "expanded": False})
        self.choice.value = "quiet"

    def test_expanding_the_catalogue_hides_featured_intensity(self):
        self.assertFalse(self.choice.featured_intensity_row.isHidden())
        self.choice.toggle_expanded()
        self.assertTrue(self.choice.featured_intensity_row.isHidden())
        self.choice.toggle_expanded()
        self.assertFalse(self.choice.featured_intensity_row.isHidden())

    def test_rebuilt_shuffle_keeps_the_library_enabled_state(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                self.choice.set_enabled(enabled)
                self.choice._refresh_featured()
                shuffle = self.choice.featured_buttons["__shuffle__"]
                self.assertEqual(shuffle.enabled, enabled)
                self.assertEqual(shuffle.view.isEnabled(), enabled)

    def test_rebuild_restores_the_focused_control_instead_of_the_selected_style(self):
        original_view = self.choice.view
        try:
            for key in ("medium", "__shuffle__", "__all__"):
                with self.subTest(control=key):
                    button = self.choice.featured_buttons[key]
                    responder = button.view if hasattr(button, "view") else button
                    window = SimpleNamespace(firstResponder=lambda: responder,
                                             makeFirstResponder_=Mock())
                    self.choice.view = SimpleNamespace(window=lambda: window)
                    self.choice._refresh_featured()
                    replacement = self.choice.featured_buttons[key]
                    expected = replacement.view if hasattr(replacement, "view") else replacement
                    window.makeFirstResponder_.assert_called_once_with(expected)
        finally:
            self.choice.view = original_view


if __name__ == "__main__":
    unittest.main()
