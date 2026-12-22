"""Fresh start with a saved UI font: every text control comes up in the chosen face (polish3 #1)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "win_app", ROOT / "win_app" / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QAbstractButton, QApplication, QComboBox, QLabel, QLineEdit, QWidget
    import app_config
    import kvm_bridge_win as kvm
    import machines_win
    import theme
    import tokens
    from core import protocol
    from core.tests import responder_harness
    from phone_features_fixture import phone_features
    from test_settings_layout_acceptance import SyntheticWindow
except ImportError:
    theme = None


@unittest.skipIf(theme is None, "PySide6 is not installed")
class FreshStartFontTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(phone_features())
        self.app = QApplication.instance() or QApplication([])
        # As main() does: the default face before the window reads the saved choice.
        theme.init_fonts("default")
        self.app.setFont(theme.font(theme.TYPE["body"]))
        self.addCleanup(lambda: (theme.init_fonts("default"), self.app.setFont(theme.font(theme.TYPE["body"]))))
        self.enterContext(mock.patch.object(theme, "watch_system"))
        self.enterContext(mock.patch.object(kvm.capture_win.Hooks, "start", side_effect=AssertionError))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-fresh-font-")))
        settings = app_config.migrate(None, machine_id=protocol.id_text(responder_harness.HERE))
        settings.update(port=responder_harness.free_port(), check_updates=False, ui_font="readable")
        settings["peers"] = [responder_harness.entry(responder_harness.B, "Synthetic workstation", side="right")]
        path = folder / "settings.json"
        app_config.write_settings(path, settings)
        self.window = SyntheticWindow(path, input_controller_available=False)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.addCleanup(self._close)
        self.window.resize(1100, 900)
        self.window.show()
        self.app.processEvents()

    def _close(self):
        self.window.server.stop()
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_every_text_control_takes_the_saved_face_on_a_fresh_start(self):
        chosen = theme.sans()
        self.assertNotEqual(chosen, "Hanken Grotesk", "the saved choice must differ from the default face")
        self.assertEqual(self.app.font().family(), chosen)
        mono = theme.mono()
        stale = []
        # Every text control the window built, on every page, shown or not: a hidden page's
        # controls keep their face until a live switch, so visibility must not hide them.
        for widget in self.window.findChildren(QWidget):
            if not isinstance(widget, (QAbstractButton, QComboBox, QLabel)):
                continue
            text = widget.currentText() if isinstance(widget, QComboBox) else widget.text()
            if not text.strip():
                continue
            family = widget.font().family()
            if family not in (chosen, mono):
                stale.append(f"{type(widget).__name__} {text[:30]!r} in {family}")
        self.assertEqual(stale, [])

    def test_saved_zoomed_window_adopts_saved_font_and_retargets_while_hidden(self):
        theme.init_fonts("default")
        self.app.setFont(theme.font(theme.TYPE["body"]))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-zoom-font-")))
        settings = app_config.migrate(None, machine_id=protocol.id_text(responder_harness.HERE))
        settings.update(port=responder_harness.free_port(), check_updates=False, ui_font="readable", ui_zoom=1.25)
        settings["peers"] = [responder_harness.entry(responder_harness.B, "Synthetic workstation", side="right")]
        path = folder / "settings.json"
        app_config.write_settings(path, settings)

        window = SyntheticWindow(path, input_controller_available=False)
        window.full_screen_timer.stop()
        window.refresh_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)

        def close_zoomed():
            window.server.stop()
            if window.beam_endpoint is not None and window.beam_endpoint.runtime is not None:
                window.beam_endpoint.runtime.close()
            window.close()
            window.deleteLater()
            self.app.processEvents()

        self.addCleanup(close_zoomed)

        # Saved zoomed: _zoom_content lives in ZoomView's scene (parentless), yet startup
        # already styled, adopted and measured it before first show.
        self.assertIsNone(window._zoom_content.parentWidget())
        self.assertIsNotNone(getattr(window._zoom_content, "_beamer_appearance", None))
        window.resize(1100, 900)
        window.show()
        self.app.processEvents()

        def stale_in_zoom_content():
            chosen = (theme.sans(), theme.mono())
            bad = []
            for widget in (window._zoom_content, *window._zoom_content.findChildren(QWidget)):
                if not isinstance(widget, (QAbstractButton, QComboBox, QLabel, QLineEdit)):
                    continue
                text = widget.currentText() if isinstance(widget, QComboBox) else widget.text()
                if not text.strip():
                    continue
                family = widget.font().family()
                if family not in chosen:
                    bad.append(f"{type(widget).__name__} {text[:30]!r} in {family}")
            return bad

        self.assertEqual(stale_in_zoom_content(), [])
        view = window.appearance_choice.view
        self.assertEqual({button.y() for button in view.buttons}, {0})

        # Live font switch while hidden/zoomed must still retarget parentless _zoom_content
        # and keep static mono inputs on PreferDefaultHinting under bundled Hanken Grotesk.
        window._zoom_content.hide()
        self.app.processEvents()
        window._ui_font_chosen("default")
        self.app.processEvents()
        self.assertEqual(stale_in_zoom_content(), [])
        for entry in window.custom_colour_stops:
            self.assertEqual(entry.font().family(), tokens.MONO_FAMILY)
            self.assertEqual(entry.font().hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)
            self.assertEqual(entry.font().styleStrategy(), QFont.StyleStrategy.PreferDefault)
        pair_edits = [
            widget for widget in window._zoom_content.findChildren(QWidget)
            if isinstance(widget, machines_win.PairCodeEdit)
        ]
        self.assertTrue(pair_edits)
        for edit in pair_edits:
            self.assertEqual(edit.font().family(), tokens.MONO_FAMILY)
            self.assertEqual(edit.font().hintingPreference(), QFont.HintingPreference.PreferDefaultHinting)
            self.assertEqual(edit.font().styleStrategy(), QFont.StyleStrategy.PreferDefault)

        window._ui_font_chosen("system")
        self.app.processEvents()
        self.assertEqual(stale_in_zoom_content(), [])


if __name__ == "__main__":
    unittest.main()
