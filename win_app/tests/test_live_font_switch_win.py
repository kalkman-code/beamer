"""A live Interface font switch lays out every page exactly as a fresh start in that font (windows-82).

Build 12023 on Windows: after switching to High readability live, the App page's Appearance
control stacked System / Light / Dark in a column and the page headers were spaced differently
from a restart with the same font saved. Each case here builds one window, switches its font
live, walks every page and every text widget on it, and compares with a second window that
started with the target font saved.
"""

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
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
    from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QLabel, QLineEdit,
                                   QWidget)
    import app_config
    import kvm_bridge_win as kvm
    import theme
    from core import protocol
    from core.tests import responder_harness
    from phone_features_fixture import phone_features
    from test_settings_layout_acceptance import SyntheticWindow
except ImportError:
    theme = None

WIDTH, HEIGHT = 1000, 740
TEXT_TYPES = None if theme is None else (QAbstractButton, QComboBox, QLabel, QLineEdit)


def _text(widget) -> str:
    if isinstance(widget, QComboBox):
        return widget.currentText()
    if isinstance(widget, (QAbstractButton, QLabel, QLineEdit)):
        return widget.text()
    return ""


@unittest.skipIf(theme is None, "PySide6 is not installed")
class LiveFontSwitchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(phone_features())
        self.app = QApplication.instance() or QApplication([])
        self.addCleanup(self._reset_fonts)
        self.enterContext(mock.patch.object(theme, "watch_system"))
        self.enterContext(mock.patch.object(kvm.capture_win.Hooks, "start", side_effect=AssertionError))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="beamer-live-font-")))
        # One port for both windows, so the Computers page reads the same words in each.
        self.port = responder_harness.free_port()

    def _reset_fonts(self):
        theme.init_fonts("default")
        self.app.setFont(theme.font(theme.TYPE["body"]))

    def _settle(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def _window(self, saved_font: str):
        # As main() does: the default face before the window reads the saved choice.
        self._reset_fonts()
        settings = app_config.migrate(None, machine_id=protocol.id_text(responder_harness.HERE))
        settings.update(port=self.port, check_updates=False, ui_font=saved_font, appearance="dark")
        settings["peers"] = [responder_harness.entry(responder_harness.B, "Synthetic workstation", side="right")]
        path = self.folder / f"settings-{saved_font}-{len(list(self.folder.iterdir()))}.json"
        app_config.write_settings(path, settings)
        window = SyntheticWindow(path, input_controller_available=False)
        window.full_screen_timer.stop()
        window.refresh_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.resize(WIDTH, HEIGHT)
        window.show()
        self._settle()
        window._select_page("app")
        self._settle()
        return window

    def _close(self, window):
        window.server.stop()
        if window.beam_endpoint is not None and window.beam_endpoint.runtime is not None:
            window.beam_endpoint.runtime.close()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def _walk(self, window) -> dict[str, list[tuple]]:
        """Every page in turn: each showing widget's place and size, and each text widget's face."""
        pages = {}
        for key in list(window._page_indexes):
            window._select_page(key)
            self._settle()
            rows = []
            for widget in window.stack.currentWidget().findChildren(QWidget):
                if not widget.isVisibleTo(window):
                    continue
                corner = widget.mapTo(window, QPoint(0, 0))
                row = [type(widget).__name__, _text(widget)[:48], corner.x(), corner.y(),
                       widget.width(), widget.height()]
                if isinstance(widget, TEXT_TYPES):
                    face = widget.font()
                    row += [face.family(), face.pixelSize(), face.weight()]
                rows.append(tuple(row))
            pages[key] = rows
        return pages

    def _stale_faces(self, window) -> list[str]:
        """Text widgets anywhere in the window, shown or not, still in a face not chosen."""
        chosen = (theme.sans(), theme.mono())
        stale = []
        for widget in window.findChildren(QWidget):
            if isinstance(widget, TEXT_TYPES) and _text(widget).strip():
                family = widget.font().family()
                if family not in chosen:
                    stale.append(f"{type(widget).__name__} {_text(widget)[:30]!r} in {family}")
        return stale

    def _assert_live_matches_fresh(self, start: str, target: str):
        live = self._window(start)
        try:
            live._ui_font_chosen(target)
            self._settle()
            self.assertEqual(theme.ui_font_choice(), target)
            self.assertEqual(self._stale_faces(live), [])
            # The profile card names the keycap face inside its rich text.
            self.assertIn(theme.mono(), live.profile_shortcut.text())
            live_pages = self._walk(live)
        finally:
            # One window at a time: a second live window changes what the first one's pages show.
            self._close(live)

        fresh = self._window(target)
        try:
            fresh_pages = self._walk(fresh)
        finally:
            self._close(fresh)

        self.assertEqual(sorted(live_pages), sorted(fresh_pages))
        for key in fresh_pages:
            with self.subTest(page=key, start=start, target=target):
                live_rows, fresh_rows = live_pages[key], fresh_pages[key]
                differing = [(index, a, b) for index, (a, b) in enumerate(zip(live_rows, fresh_rows)) if a != b]
                self.assertEqual(len(live_rows), len(fresh_rows))
                self.assertEqual(differing[:5], [], f"{len(differing)} widgets differ from a fresh start")

    def test_appearance_choice_stays_one_row_after_a_live_switch(self):
        window = self._window("default")
        self.addCleanup(self._close, window)
        window._ui_font_chosen("readable")
        self._settle()
        view = window.appearance_choice.view
        # Wider face, so the old cap would have stacked the three segments.
        self.assertGreaterEqual(view.cap, view.cell_width() * len(view.buttons))
        self.assertEqual({button.y() for button in view.buttons}, {0})
        self.assertEqual(len({button.x() for button in view.buttons}), len(view.buttons))

    def test_live_switch_to_high_readability_matches_a_fresh_start(self):
        self._assert_live_matches_fresh("default", "readable")

    def test_live_switch_back_to_beamer_matches_a_fresh_start(self):
        self._assert_live_matches_fresh("readable", "default")

    def test_live_switch_to_system_font_matches_a_fresh_start(self):
        self._assert_live_matches_fresh("default", "system")


if __name__ == "__main__":
    unittest.main()
