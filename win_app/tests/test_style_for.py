"""The Design page's crossing and shortcut target select their matching family cards: built offscreen
from a synthetic config as the README's screenshots build it, which starts no receiver, hooks or
announcer."""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    import kvm_bridge_win
    from core.tests import responder_harness as harness
    import theme
except ImportError:  # PySide6 is only in the Windows venv
    kvm_bridge_win = None


@unittest.skipIf(kvm_bridge_win is None, "needs PySide6")
class StyleForTest(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        self.app.setFont(theme.font(theme.TYPE["body"]))
        scratch = Path(os.environ.get("BEAMER_PAIRUI_RENDERS", Path(__file__).resolve().parents[1] / "renders")) / "test-working"
        scratch.mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(dir=scratch)
        folder = Path(self.folder.name)
        (folder / "config.json").write_text(json.dumps({
            "host": "192.0.2.20", "port": harness.free_port(), "auth_token": "synthetic", "paired_with": "MacBook Pro",
            "mac_host": "192.0.2.10", "mac_return_edge": "left", "shortcut_arrival": True,
        }))
        if sys.platform == "win32":
            self.enterContext(mock.patch("file_drag_win.NativeFileDrag", return_value=mock.Mock(
                handing_off=False, native_running=threading.Event())))
        self.window = kvm_bridge_win.WindowsApplication(folder / "settings.json")
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window._select_page("design")
        self.window._refresh_window()

    def tearDown(self):
        self.window.design_picker.hide()
        self.window.quit()
        self.window.deleteLater()
        self.folder.cleanup()

    def shown(self):
        return {name for name, choice in (("crossing", self.window.glow_style_choice),
                                          ("switch", self.window.switch_style_choice))
                if not choice.view.isHidden()}

    def test_each_choice_shows_its_own_tiles_every_time(self):
        self.assertEqual(self.shown(), {"crossing"})
        for choice in ("switch", "crossing", "switch", "crossing"):
            self.window.design_moment_choice._buttons[choice].click()
            self.app.processEvents()
            self.assertEqual(self.window._design_scope, choice)
            self.assertEqual(self.shown(), {choice})

    def test_style_hint_is_visible(self):
        self.assertEqual(self.window.style_preview_hint.text(), "Hover to preview")

    def test_selected_marker_is_in_tile_grab(self):
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.show()
        self.window._open_design_picker()
        choice = self.window.glow_style_choice
        choice.set_value("beam")
        self.app.processEvents()
        buttons = [choice._family_buttons[family] for family, entries in choice._family_groups
                   if any(key == "beam" for key, _name, _detail in entries)]
        self.assertEqual(len(buttons), 1)
        self.assertTrue(buttons[0].isChecked())
        self.assertTrue(buttons[0].isVisible())
        self.assertEqual(sum(button.isChecked() for button in choice._family_buttons.values()), 1)
        image = buttons[0].grab().toImage()
        self.assertGreater(sum(image.pixelColor(x, y).name() == theme.colour("signal")
                               for y in range(image.height()) for x in range(image.width())
                               # The selection ring sits inside the tile's state padding.
                               if x < 12 or y < 7 or x >= image.width() - 12 or y >= image.height() - 7), 0)

    def test_hover_preview_does_not_commit_the_saved_style(self):
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.show()
        self.window._open_design_picker()
        self.app.processEvents()
        choice = self.window.glow_style_choice
        choice.set_value("gauge")
        button = choice._tier_buttons["rule"]
        self.app.processEvents()
        self.assertTrue(choice.view.isVisible())
        self.assertFalse(button.isHidden())
        self.assertTrue(button.isVisibleTo(choice.view))
        saved = choice.value
        saved_config = self.window._config.glow_style
        with mock.patch.object(choice, "_on_audition", wraps=choice._on_audition) as audition, \
                mock.patch.object(self.window, "_persist") as persist:
            from PySide6.QtCore import QEvent
            QApplication.sendEvent(button, QEvent(QEvent.Type.Enter))
            QTest.qWait(150)
            audition.assert_called_once_with("rule")
            self.assertEqual(self.window.effect_preview.effect_id, "rule")
            persist.assert_not_called()
            for kind in (QEvent.Type.Leave, QEvent.Type.FocusOut):
                audition.reset_mock()
                QApplication.sendEvent(button, QEvent(kind))
                audition.assert_called_once_with(None)
                persist.assert_not_called()
        self.assertEqual(choice.value, saved)
        self.assertEqual(self.window._config.glow_style, saved_config)

    def test_style_families_keep_their_catalogue_order(self):
        choice = self.window.glow_style_choice
        self.assertEqual(list(choice._family_cards), [name for name, _entries in choice._family_groups])


if __name__ == "__main__":
    unittest.main()
