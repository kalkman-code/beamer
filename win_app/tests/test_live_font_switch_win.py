"""A live font or text size switch lays out every page exactly as a fresh start does (windows-82, #82).

Build 12023 on Windows: after switching to High readability live, the App page's Appearance
control stacked System / Light / Dark in a column and the page headers were spaced differently
from a restart with the same font saved. Each case here builds one window, switches its font or
text size live, walks every page and every widget on it, and compares places, faces and pixels
with a second window that started with the target saved. The pages come from the window itself, so
a new page is covered without being listed here.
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
    from PySide6.QtGui import QRawFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QLabel, QLineEdit,
                                   QWidget)
    import app_config
    import kvm_bridge_win as kvm
    import theme
    from grouped_settings import DisclosureRow
    from core import protocol, ui_text_size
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


def _one_outline_per_glyph():
    outlines = {}
    read_outline = QRawFont.pathForGlyph

    def path_for_glyph(raw, glyph):
        face = (raw.familyName(), raw.styleName(), raw.weight(), raw.style(), raw.pixelSize(),
                raw.hintingPreference(), glyph)
        if face not in outlines:
            outlines[face] = read_outline(raw, glyph)
        return outlines[face]

    return mock.patch.object(QRawFont, "pathForGlyph", path_for_glyph)


@unittest.skipIf(theme is None, "PySide6 is not installed")
class LiveFontSwitchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(phone_features())
        self.enterContext(_one_outline_per_glyph())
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

    def _window(self, saved_font: str, saved_size: str = "standard", zoom: float = 1.0, width: int = WIDTH):
        # As main() does: the default face before the window reads the saved choice.
        self._reset_fonts()
        settings = app_config.migrate(None, machine_id=protocol.id_text(responder_harness.HERE))
        settings.update(port=self.port, check_updates=False, ui_font=saved_font, ui_text_size=saved_size, appearance="dark", ui_zoom=zoom)
        settings["peers"] = [responder_harness.entry(responder_harness.B, "Synthetic workstation", side="right")]
        path = self.folder / f"settings-{saved_font}-{saved_size}-{len(list(self.folder.iterdir()))}.json"
        app_config.write_settings(path, settings)
        window = SyntheticWindow(path, input_controller_available=False)
        window.full_screen_timer.stop()
        window.refresh_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.resize(width, HEIGHT)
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
        # A switch reaches every widget alive, so one window's leftovers would slow the next.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def _walk(self, window) -> dict[str, list[tuple]]:
        """Every page in turn: each showing widget's place and size, and each text widget's face."""
        pages = {}
        self.shots = {}
        for key in list(window._page_indexes):
            self._visit(window, key)
            rows = []
            # The settings window, or, zoomed, the content the graphics scene holds outside it.
            root = window.stack.window()
            for widget in root.findChildren(QWidget):
                if not widget.isVisibleTo(root):
                    continue
                corner = widget.mapTo(root, QPoint(0, 0))
                row = [type(widget).__name__, _text(widget)[:48], corner.x(), corner.y(),
                       widget.width(), widget.height()]
                if isinstance(widget, TEXT_TYPES):
                    face = widget.font()
                    row += [face.family(), face.pixelSize(), face.weight()]
                rows.append(tuple(row))
            pages[key] = rows
            self.shots[key] = root.grab().toImage()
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

    def _open_everything(self, window):
        """Lay every page out once, as after a while in Settings."""
        for key in list(window._page_indexes):
            self._visit(window, key)

    def _visit(self, window, key):
        """Show a page with each "More" section and the App mixer open; leaving a page folds them."""
        window._select_page(key)
        self._settle()
        if key == "audio":
            window.audio_page.set_mixer_open(True)
        shown = window.stack.currentWidget()
        for _level in range(3):  # A section can hold another.
            folded = [row for row in shown.findChildren(DisclosureRow)
                      if not row.is_open and row.isVisibleTo(shown)]
            if not folded:
                break
            for row in folded:
                row.set_open(True)
            QTest.qWait(260)  # The 200 ms slide: its landing is what lays the section out.
            self._settle()

    def _choose(self, window, font: str, size: str):
        """Pick both in the App page's own menus."""
        for control, value in ((window.ui_font_choice, font), (window.ui_text_size_choice, size)):
            control.setCurrentIndex(control.findData(value))
        self._settle()

    def _assert_live_matches_fresh(self, start, target, *, zoom: float = 1.0, width: int = WIDTH):
        live = self._window(*start, zoom=zoom, width=width)
        try:
            self._open_everything(live)
            with self.assertNoLogs("beamer.qt_override", "ERROR"):
                self._choose(live, *target)
            self.assertEqual((theme.ui_font_choice(), theme.ui_text_size_choice()), target)
            self.assertEqual(self._stale_faces(live), [])
            # The profile card names the keycap face inside its rich text.
            self.assertIn(theme.mono(), live.profile_shortcut.text())
            live_pages, live_shots = self._walk(live), self.shots
        finally:
            # One window at a time: a second live window changes what the first one's pages show.
            self._close(live)

        fresh = self._window(*target, zoom=zoom, width=width)
        try:
            self._open_everything(fresh)
            fresh_pages, fresh_shots = self._walk(fresh), self.shots
        finally:
            self._close(fresh)

        self.assertEqual(sorted(live_pages), sorted(fresh_pages))
        self.assertGreater(len(fresh_pages), 5)
        for key in fresh_pages:
            with self.subTest(page=key, start=start, target=target, zoom=zoom, width=width):
                live_rows, fresh_rows = live_pages[key], fresh_pages[key]
                differing = [(index, a, b) for index, (a, b) in enumerate(zip(live_rows, fresh_rows)) if a != b]
                self.assertEqual(len(live_rows), len(fresh_rows))
                self.assertEqual(differing[:5], [], f"{len(differing)} widgets differ from a fresh start")
                # Painted text (the map, badges, list rows) belongs to no text widget: compare pixels.
                self.assertTrue(live_shots[key] == fresh_shots[key], "drawn differently from a fresh start")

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
        self._assert_live_matches_fresh(("default", "standard"), ("readable", "standard"))

    def test_live_switch_back_to_beamer_matches_a_fresh_start(self):
        self._assert_live_matches_fresh(("readable", "standard"), ("default", "standard"))

    def test_live_switch_to_system_font_matches_a_fresh_start(self):
        self._assert_live_matches_fresh(("default", "standard"), ("system", "standard"))

    def test_live_switch_to_each_text_size_matches_a_fresh_start(self):
        for size in ui_text_size.CHOICES[1:]:
            self._assert_live_matches_fresh(("default", "standard"), ("default", size))

    def test_live_switch_back_to_standard_text_matches_a_fresh_start(self):
        self._assert_live_matches_fresh(("default", "larger"), ("default", "standard"))

    def test_live_switch_of_font_and_text_size_matches_a_fresh_start(self):
        self._assert_live_matches_fresh(("system", "large"), ("readable", "larger"))

    def test_live_switch_matches_a_fresh_start_at_the_narrow_widths(self):
        for width in (640, 760):  # The icon rail, then the compact sidebar.
            self._assert_live_matches_fresh(("default", "standard"), ("readable", "larger"), width=width)

    def test_live_switch_reaches_a_zoomed_window(self):
        # Zoomed, the pages are held by a graphics scene and are no children of the window.
        self._assert_live_matches_fresh(("default", "standard"), ("readable", "larger"), zoom=1.25)


if __name__ == "__main__":
    unittest.main()
