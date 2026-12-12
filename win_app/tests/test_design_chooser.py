"""The inline design page keeps preview audition separate from saved choices."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from test_settings_layout_acceptance import SyntheticWindow, responder_harness, write_synthetic_settings
import tokens


class DesignPageTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.folder = tempfile.TemporaryDirectory()
        with mock.patch.object(responder_harness, "free_port", return_value=24820):
            self.window = SyntheticWindow(write_synthetic_settings(Path(self.folder.name)))
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window._select_page("design")
        self.window.show()
        self.app.processEvents()
        self.window._open_design_picker()
        # Resize handling queues stage fitting, which can queue a reparented widget's show event.
        for _ in range(6):
            self.app.processEvents()

    def tearDown(self):
        self.window.design_picker.hide()
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.folder.cleanup()

    def test_page_contains_animation_styles_and_preview_stage(self):
        self.assertTrue(self.window.glow_style_choice.view.isVisible())
        self.assertTrue(self.window.design_preview_stage.isAncestorOf(self.window.glow_style_choice.view))
        preview = self.window.effect_preview
        self.assertEqual(preview.height(), round(preview.width() / tokens.DESIGN_EDITOR_PREVIEW_ASPECT))
        self.assertTrue(self.window.design_moment_choice.view.isVisible())
        self.assertEqual(set(self.window.design_moment_choice._buttons), {"crossing", "switch", "shake"})
        self.assertTrue(self.window.replay_preview.isVisible())

    def test_replay_button_starts_the_crossing_preview(self):
        self.window.tile_hover.stop()
        self.assertIsNone(self.window.effect_preview.playing_since)
        QTest.mouseClick(self.window.replay_preview, Qt.MouseButton.LeftButton)
        self.assertIsNotNone(self.window.effect_preview.playing_since)

    def test_moment_choice_sits_above_preview_and_replay_stays_in_details(self):
        stage = self.window.design_preview_stage
        moments = self.window.design_moment_choice
        preview = self.window.preview_frame
        bottom = moments.view.mapTo(stage, moments.view.rect().bottomLeft()).y()
        self.assertLessEqual(bottom, preview.mapTo(stage, preview.rect().topLeft()).y())
        details = self.window.design_preview_details
        self.assertIs(self.window.replay_preview.parentWidget(), details)
        self.assertGreater(details.mapTo(stage, details.rect().topLeft()).y(),
                           preview.mapTo(stage, preview.rect().bottomLeft()).y())
        self.assertEqual(details.width(), preview.width())
        self.assertEqual(len({button.height() for button in moments._buttons.values()}), 1)
        moments._buttons["switch"].click()
        self.assertTrue(self.window.effect_preview.switching)
        moments._buttons["crossing"].click()
        self.assertFalse(self.window.effect_preview.switching)

    def test_hover_audition_does_not_save_and_picker_has_family_cards(self):
        library = self.window.glow_style_choice
        self.assertTrue(library._family_cards)
        saved = library.value
        with mock.patch.object(self.window, "_persist") as persist:
            self.window._audition_effect("beam")
            self.app.processEvents()
            self.assertEqual(self.window.effect_preview.effect_id, "beam")
            self.assertEqual(library.value, saved)
            persist.assert_not_called()

    def test_inline_picker_is_reused_when_selecting_the_page_again(self):
        picker = self.window.design_picker
        self.window._open_design_picker()
        self.window._open_design_picker()
        self.assertIs(self.window.design_picker, picker)
        self.assertEqual(self.window._page, "design")

    def test_replay_click_restarts_crossing_and_shortcut_animation(self):
        import effect_previews

        self.window._audition_effect("rupture")
        with mock.patch.object(effect_previews, "system_reduced_motion", return_value=False):
            for moment in ("crossing", "switch"):
                QTest.mouseClick(self.window.design_moment_choice._buttons[moment],
                                 Qt.MouseButton.LeftButton)
                self.app.processEvents()
                preview = self.window.effect_preview
                self.assertTrue(preview.isVisible())
                with mock.patch.object(effect_previews.time, "monotonic", return_value=100.0):
                    QTest.mouseClick(self.window.replay_preview, Qt.MouseButton.LeftButton)
                first = preview.playing_since
                self.assertIs(self.window.tile_hover.current, preview)
                self.assertTrue(self.window.tile_hover._timer.isActive())
                with mock.patch.object(effect_previews.time, "monotonic", return_value=100.05):
                    QTest.mouseClick(self.window.replay_preview, Qt.MouseButton.LeftButton)
                self.assertGreater(preview.playing_since, first)
                self.assertEqual(preview.switching, moment == "switch")


if __name__ == "__main__":
    unittest.main()
