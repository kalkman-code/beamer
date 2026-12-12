"""Run offscreen, one process per DPI environment (including fractional factors)."""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QPushButton, QVBoxLayout, QWidget

from core import ui_zoom
from window_zoom import ZoomView


class ContentZoomTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.content = QWidget()
        layout = QVBoxLayout(self.content)
        self.field = QLineEdit()
        self.button = QPushButton("Change size")
        self.combo = QComboBox()
        self.combo.addItems(("First", "Second"))
        for widget in (self.field, self.button, self.combo):
            layout.addWidget(widget)
        self.view = ZoomView(self.content)
        self.view.resize(900, 640)
        self.view.show()
        self.app.processEvents()
        self.addCleanup(self.view.close)
        self.addCleanup(self.view.deleteLater)

    def test_display_scale_is_preserved_and_zoom_is_additional(self):
        expected = float(os.environ.get("QT_SCALE_FACTOR", os.environ.get("QT_SCREEN_SCALE_FACTORS", "1")))
        self.assertAlmostEqual(self.view.devicePixelRatioF(), expected, places=2)
        for zoom in (1, 1.25, 2, .75, 1):
            self.view.set_zoom(zoom)
            self.app.processEvents()
            self.assertAlmostEqual(self.content.width(), self.view.viewport().width() / zoom, delta=1)
            self.assertAlmostEqual(self.content.height(), self.view.viewport().height() / zoom, delta=1)
            self.assertEqual(self.view.transform().m11(), zoom)
            self.assertAlmostEqual(self.view.devicePixelRatioF(), expected, places=2)
            self.assertFalse(self.view.horizontalScrollBar().isVisible())

    def test_scaled_hit_targets_and_text_focus(self):
        clicked = []
        self.button.clicked.connect(lambda: clicked.append(True))
        for zoom in (.75, 1.25, 2):
            self.view.set_zoom(zoom)
            self.app.processEvents()
            centre = self.button.mapTo(self.content, self.button.rect().center())
            target = self.view.mapFromScene(QPointF(centre))
            QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton, pos=target)
            centre = self.field.mapTo(self.content, self.field.rect().center())
            QTest.mouseClick(self.view.viewport(), Qt.MouseButton.LeftButton,
                             pos=self.view.mapFromScene(QPointF(centre)))
            QTest.keyClicks(self.view.viewport(), "a")
        self.assertEqual(len(clicked), 3)
        self.assertEqual(self.field.text(), "aaa")

    def test_resize_retains_zoom_and_reflows_content(self):
        self.view.set_zoom(1.25)
        for width in (640, 1200, 900):
            self.view.resize(width, 640)
            self.app.processEvents()
            self.assertAlmostEqual(self.content.width(), self.view.viewport().width() / 1.25, delta=1)

    def test_accessible_window_matches_proxy_children_across_zoom(self):
        for zoom in (1, 1.5, 2, 3, .75, 1):
            with self.subTest(zoom=zoom):
                self.view.set_zoom(zoom)
                self.app.processEvents()
                content = QAccessible.queryAccessibleInterface(self.content)
                self.assertIs(content.parent().object(), self.view)
                children = [content.child(i) for i in range(content.childCount())]
                self.assertTrue(children)
                ids = [QAccessible.uniqueId(child) for child in children]
                self.assertEqual(len(ids), len(set(ids)))
                for child in children:
                    self.assertIs(child.parent().object(), self.content)
                    self.assertEqual(child.window(), content.window(),
                                     'Each child must share its content host, not splice the same native HWND again')


class WindowZoomTest(unittest.TestCase):
    def setUp(self):
        from test_pages_win import CrossingPageTest
        CrossingPageTest.setUp(self)

    def test_zoom_saves_locally_and_config_saves_preserve_it(self):
        import app_config
        self.page._change_zoom(1)
        self.assertEqual(self.page._zoom_view.zoom, 1.1)
        self.assertEqual(app_config.load_settings(self.path)[ui_zoom.SETTING], 1.1)
        config = app_config.load_config(self.path)
        app_config.save_config(self.path, config)
        self.assertEqual(app_config.load_settings(self.path)[ui_zoom.SETTING], 1.1)
        self.page._change_zoom(0)
        self.assertEqual(self.page._zoom_view.zoom, 1)
        self.assertEqual(app_config.load_settings(self.path)[ui_zoom.SETTING], 1)

    def test_ctrl_shortcuts_work_with_a_text_field_focused(self):
        self.page.show()
        self.page.activateWindow()
        QApplication.setActiveWindow(self.page)
        self.page._select_page("connection")
        self.page._page_ledgers["computers"].select("connection")
        self.app.processEvents()
        fields = self.page._zoom_content.findChildren(QLineEdit)
        field = next(field for field in fields if field.isVisible())
        field.setFocus()
        self.app.processEvents()
        self.assertIs(QApplication.activeWindow(), self.page)
        self.assertTrue(field.hasFocus())
        for key, modifiers, expected in (
            (Qt.Key.Key_Equal, Qt.KeyboardModifier.ControlModifier, 1.1),
            (Qt.Key.Key_Plus, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier, 1.25),
            (Qt.Key.Key_Minus, Qt.KeyboardModifier.ControlModifier, 1.1),
            (Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier, 1.0),
        ):
            QTest.keyClick(field, key, modifiers)
            self.app.processEvents()
            self.assertEqual(self.page._ui_zoom, expected)

    def test_returning_to_actual_size_clears_standalone_theme_and_follows_appearance(self):
        content = self.page._zoom_content
        self.page.show()
        self.app.processEvents()
        self.assertEqual(content.styleSheet(), "")
        self.assertIsNone(content.property("beamer_appearance"))

        self.page._set_zoom(1.25)
        for _ in range(4):
            self.app.processEvents()
        self.assertTrue(content.styleSheet())
        self.assertEqual(content.property("beamer_appearance"), self.page.property("beamer_appearance"))

        self.page._set_zoom(1.0)
        for _ in range(4):
            self.app.processEvents()
        self.assertEqual(content.styleSheet(), "")
        self.assertIsNone(content.property("beamer_appearance"))
        self.assertFalse(hasattr(content, "_beamer_appearance"))

        target = "light" if self.page.property("beamer_appearance") == "dark" else "dark"
        self.page._apply_appearance(target)
        for _ in range(4):
            self.app.processEvents()
        self.assertEqual(self.page.property("beamer_appearance"), target)
        self.assertEqual(content.styleSheet(), "")
        self.assertIsNone(content.property("beamer_appearance"))

        # Returning to 100% before the deferred top-level appearance timer fires must not reapply it.
        self.page._set_zoom(1.25)
        self.page._set_zoom(1.0)
        for _ in range(4):
            self.app.processEvents()
        self.assertEqual(content.styleSheet(), "")
        self.assertIsNone(content.property("beamer_appearance"))
