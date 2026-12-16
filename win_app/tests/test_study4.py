"""U4 navigation and open Crossing decks, using real Qt events and synthetic settings."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "win_app"))
sys.path.insert(0, str(ROOT / "win_app/tests"))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTreeWidget

import app_config
import pages_win
import theme
from mac_app import pages as mac_pages
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings


OUT = Path(os.environ.get("BEAMER_TEST_RENDER_ROOT", Path(__file__).resolve().parents[2] / "docs/study4-01-11-2026/renders"))


class Study4Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "offscreen":
            raise RuntimeError("Study4 requires the offscreen Qt platform")
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        if self._testMethodName == "test_crossing_open_decks_remain_usable_at_minimum_size":
            self.enterContext(mock.patch("core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED", True))
        targets = ["motion.reduced"]
        if os.name == "nt":
            targets.append("file_drag_win.NativeFileDrag._start_helper")
        for target in targets:
            patcher = mock.patch(target, return_value=True if target == "motion.reduced" else None)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.folder = tempfile.TemporaryDirectory(prefix="study4-")
        self.addCleanup(self.folder.cleanup)
        self.path = write_synthetic_settings(Path(self.folder.name))
        self.window = SyntheticWindow(self.path)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.resize(1100, 800)
        self.window.show()
        self.settle()
        QApplication.setActiveWindow(self.window)
        self.assertIs(QApplication.activeWindow(), self.window)

    def tearDown(self):
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def settle(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def click_page(self, key):
        button = self.window.sidebar._buttons[key]
        self.window.sidebar.navigation_scroll.ensureWidgetVisible(button)
        self.settle()
        QApplication.setActiveWindow(self.window)
        self.assertTrue(self.window.isActiveWindow())
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.settle()
        self.assertEqual(self.window._page, key)
        self.assertTrue(button.isChecked())
        self.assertTrue(self.window.stack.currentWidget().isVisible())

    def sizes(self):
        minimum = self.window.minimumSize()
        return ((1100, 800), (640, 600), (minimum.width(), minimum.height()))

    def test_sidebar_matches_mac_and_advanced_owns_connection_controls(self):
        self.assertEqual(pages_win.KEYS, tuple(key for key in mac_pages.KEYS if key != 'advanced'))
        self.assertEqual([name for _, name, *_ in pages_win.PAGES],
                         [name for key, name, *_ in mac_pages.PAGES if key != 'advanced'])
        before = self.path.read_bytes()
        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            for width, height in self.sizes():
                with self.subTest(appearance=appearance, size=(width, height)):
                    self.window.resize(width, height)
                    self.settle()
                    for key in pages_win.KEYS:
                        self.click_page(key)
                        button = self.window.sidebar._buttons[key]
                        viewport = self.window.sidebar.navigation_scroll.viewport()
                        rect = button.rect()
                        rect.moveTopLeft(button.mapTo(viewport, QPoint()))
                        self.assertTrue(viewport.rect().contains(rect), (key, rect, viewport.rect()))
                    self.click_page("computers")
                    ledger = self.window._page_ledgers["computers"]
                    self.assertIn("connection", [cap.key for _, cap in ledger._records])
                    self.assertNotIn("advanced-details", [cap.key for _, cap in
                                                          self.window._page_ledgers["readiness"]._records])
                    scroll = self.window.stack.currentWidget()
                    self.window.connection_more.set_open(True)
                    self.settle()
                    self.assertTrue(ledger.always_open)
                    self.assertTrue(ledger.sections["connection"].isAncestorOf(self.window.port_entry))
                    self.assertTrue(self.window.port_entry.isVisibleTo(ledger))
                    scroll.ensureWidgetVisible(self.window.port_entry)
                    self.settle()
                    rect = self.window.port_entry.rect()
                    rect.moveTopLeft(self.window.port_entry.mapTo(scroll.viewport(), QPoint()))
                    self.assertTrue(scroll.viewport().rect().contains(rect), (rect, scroll.viewport().rect()))
        self.window._select_page("connection")
        self.assertEqual(self.window._page, "computers")
        if self.app.platformName() == "offscreen":
            QApplication.setActiveWindow(self.window)
            self.settle()
            self.assertIs(QApplication.activeWindow(), self.window)
        self.click_page('app')
        for key in pages_win.KEYS:
            button = self.window.sidebar._buttons[self.window._page]
            QApplication.setActiveWindow(self.window)
            self.assertTrue(self.window.isActiveWindow())
            QTest.keyClick(button, Qt.Key.Key_Down)
            self.settle()
            self.assertEqual(self.window._page, key)
            self.assertTrue(self.window.sidebar._buttons[key].hasFocus())
        self.assertNotIn("Changes apply", pages_win.footer("advanced"))
        self.assertEqual(self.path.read_bytes(), before)

    def test_crossing_open_decks_remain_usable_at_minimum_size(self):
        self.click_page("crossing")
        self.settle()
        self.assertTrue(self.window.atlas_canvas.isVisible())
        before = self.path.read_bytes()
        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            for width, height in self.sizes():
                with self.subTest(appearance=appearance, size=(width, height)):
                    self.window.resize(width, height)
                    self.click_page("crossing")
                    page = self.window.crossing_page
                    page.show_extras(False)
                    self.settle()
                    self.assertFalse(page.findChildren(QTreeWidget))
                    # Easy Crossing opens on the cleaned-up Map; painted zones live in Advanced edges.
                    self.assertEqual([page.main.layout().itemAt(i).widget() for i in range(5)],
                                     [page.sections[key][0] for key in ("map", "mode", "back", "shortcut", "guard")])
                    self.assertTrue(page.map_editor_row.isAncestorOf(self.window.crossing_zone_editor))
                    self.assertTrue(self.window.crossing_zone_module.isHidden())
                    self.assertTrue(self.window.atlas_canvas.isVisibleTo(page))
                    self.assertFalse(self.window.crossing_zone_editor.isVisibleTo(page))
                    scroll = self.window.crossing_deck_scroll
                    self.assertGreaterEqual(scroll.viewport().height(), 100)
                    self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                    button = self.window.crossing_extra_button
                    scroll.ensureWidgetVisible(button)
                    self.settle()
                    rect = button.rect()
                    rect.moveTopLeft(button.mapTo(scroll.viewport(), QPoint()))
                    self.assertTrue(scroll.viewport().rect().contains(rect), (rect, scroll.viewport().rect()))
                    QApplication.setActiveWindow(self.window)
                    self.assertTrue(self.window.isActiveWindow())
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                    self.settle()
                    self.assertTrue(page.extras.isVisible())
                    self.assertFalse(page.main.isVisible())
                    self.assertTrue(page.back_button.hasFocus())
                    for resized in ((480, 300), (1100, 800), (width, height)):
                        self.window.resize(*resized)
                        self.settle()
                        rect = page.back_button.rect()
                        rect.moveTopLeft(page.back_button.mapTo(scroll.viewport(), QPoint()))
                        self.assertTrue(scroll.viewport().rect().contains(rect), (resized, rect, scroll.viewport().rect()))
                    QApplication.setActiveWindow(self.window)
                    self.assertTrue(self.window.isActiveWindow())
                    QTest.keyClick(page.back_button, Qt.Key.Key_Space)
                    self.settle()
                    self.assertTrue(page.main.isVisible())
                    self.assertFalse(page.extras.isVisible())
                    self.assertTrue(button.hasFocus())
        self.assertEqual(self.path.read_bytes(), before)

    def test_enter_saves_and_validates_the_advanced_port(self):
        self.click_page("computers")
        ledger = self.window._page_ledgers["computers"]
        self.window.connection_more.set_open(True)
        field = self.window.port_entry
        self.assertTrue(ledger.sections["connection"].isAncestorOf(field))
        self.window.stack.currentWidget().ensureWidgetVisible(field)
        self.settle()
        self.assertTrue(field.isVisibleTo(self.window))
        with mock.patch.object(self.window, "_apply_config"):
            for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                QApplication.setActiveWindow(self.window)
                self.assertTrue(self.window.isActiveWindow())
                field.setFocus()
                QTest.keyClick(field, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
                QTest.keyClicks(field, "24837")
                QTest.keyClick(field, key)
                self.settle()
                self.assertEqual(app_config.load_settings(self.path)["port"], 24837)
                self.assertEqual(self.window.save_message.text(), "Saved.")
            QTest.keyClick(field, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClicks(field, "70000")
            QTest.keyClick(field, Qt.Key.Key_Return)
            self.settle()
            self.assertEqual(app_config.load_settings(self.path)["port"], 24837)
            self.assertIn("65535", self.window.save_message.text())

    def test_render_matrix(self):
        phase = os.environ.get("BEAMER_STUDY4_RENDER_PHASE")
        if phase not in ("before", "after"):
            self.skipTest("set BEAMER_STUDY4_RENDER_PHASE to retain the render matrix")
        destination = OUT / phase
        destination.mkdir(parents=True, exist_ok=True)
        records = []
        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            for width, height in self.sizes():
                self.window.resize(width, height)
                self.settle()
                for key in ("crossing", "computers", "readiness", "advanced"):
                    if key not in self.window._page_indexes:
                        continue
                    self.click_page(key)
                    path = destination / f"{appearance}-{width}x{height}-{key}.png"
                    self.assertTrue(self.window.grab().save(str(path)))
                    scroll = self.window.crossing_deck_scroll if key == "crossing" else self.window.stack.currentWidget()
                    records.append(dict(file=path.name, page=key, window=[self.window.width(), self.window.height()],
                                        viewport=[scroll.viewport().width(), scroll.viewport().height()]))
        (destination / "geometry.json").write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
        print(f"{phase}: {len(records)} real QWidget renders in {destination}")


if __name__ == "__main__":
    unittest.main()
