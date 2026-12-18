"""Full-row disclosure hit area, hover, pointer cursor, keyboard focus and accessibility on Qt."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QAccessible, QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

import feature_details
import grouped_settings
import theme


class DisclosureRowClickTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply_stylesheet(cls.app)

    def _host(self, content=None, title="More"):
        root = QWidget()
        root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(root)
        if content is None:
            content = QLabel("Hidden detail")
        row = grouped_settings.DisclosureRow(title, content)
        layout.addWidget(row)
        root.resize(600, 320)
        root.show()
        self.app.processEvents()
        self.addCleanup(root.deleteLater)
        return root, row

    def _click_right_edge(self, header):
        # Opening the well can shrink the header before the next click.
        point = QPoint(header.width() - 4, header.height() // 2)
        self.assertTrue(header.rect().contains(point))
        QTest.mouseClick(header, Qt.MouseButton.LeftButton, pos=point)
        self.app.processEvents()

    def test_click_near_right_edge_and_across_header_toggles_row(self):
        _root, row = self._host()
        header = row.header
        self.assertGreater(header.width(), 400)
        self.assertFalse(row.is_open)
        self.assertEqual(row.button.arrowType(), Qt.ArrowType.DownArrow)

        self._click_right_edge(header)
        self.assertTrue(row.is_open)
        self.assertEqual(row.button.arrowType(), Qt.ArrowType.UpArrow)

        self._click_right_edge(header)
        self.assertFalse(row.is_open)
        self.assertEqual(row.button.arrowType(), Qt.ArrowType.DownArrow)

        # Click directly on the title label, on the chevron button, near top-left, and on outer row edge.
        title_center = row.title.rect().center()
        QTest.mouseClick(row.title, Qt.MouseButton.LeftButton, pos=title_center)
        self.app.processEvents()
        self.assertTrue(row.is_open)

        QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertFalse(row.is_open)

        QTest.mouseClick(header, Qt.MouseButton.LeftButton, pos=QPoint(4, 4))
        self.app.processEvents()
        self.assertTrue(row.is_open)

        QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(row.width() - 2, header.height() // 2))
        self.app.processEvents()
        self.assertFalse(row.is_open)

    def test_clicking_inside_expanded_well_does_not_toggle_row(self):
        clicks = []
        child = QPushButton("Inner action")
        child.clicked.connect(lambda: clicks.append(True))
        _root, row = self._host(content=child)
        row.set_open(True)
        self.app.processEvents()
        self.assertTrue(row.is_open)

        QTest.mouseClick(child, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(clicks, [True])
        self.assertTrue(row.is_open)

    def test_hover_pointer_cursor_keyboard_and_accessibility(self):
        _root, row = self._host()
        header = row.header

        # Pointer cursor across the whole row.
        self.assertEqual(header.cursor().shape(), Qt.CursorShape.PointingHandCursor)
        self.assertEqual(row.button.cursor().shape(), Qt.CursorShape.PointingHandCursor)

        # Hover highlight property toggles cleanly on enter and leave.
        enter = QEnterEvent(QPointF(header.width() - 6, header.height() / 2),
                            QPointF(header.width() - 6, header.height() / 2),
                            QPointF(header.width() - 6, header.height() / 2))
        QApplication.sendEvent(header, enter)
        self.assertTrue(header.property("hovered"))
        QApplication.sendEvent(header, QEvent(QEvent.Type.Leave))
        self.assertFalse(header.property("hovered"))

        # Single keyboard focus stop on the header row; Space, Return and Enter toggle it.
        self.assertEqual(header.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        self.assertEqual(row.button.focusPolicy(), Qt.FocusPolicy.NoFocus)
        header.setFocus()
        self.app.processEvents()

        QTest.keyClick(header, Qt.Key.Key_Space)
        self.app.processEvents()
        self.assertTrue(row.is_open)
        self.assertEqual(row.button.arrowType(), Qt.ArrowType.UpArrow)

        QTest.keyClick(header, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertFalse(row.is_open)
        self.assertEqual(row.button.arrowType(), Qt.ArrowType.DownArrow)

        QTest.keyClick(header, Qt.Key.Key_Enter)
        self.app.processEvents()
        self.assertTrue(row.is_open)

        # Accessibility role, expanded/collapsed state, and synced name.
        row.button.setAccessibleName("More about Sharing")
        accessible = QAccessible.queryAccessibleInterface(header)
        self.assertIsNotNone(accessible)
        self.assertEqual(accessible.role(), QAccessible.Role.Button)
        self.assertEqual(accessible.text(QAccessible.Text.Name), "More about Sharing")
        state = accessible.state()
        self.assertTrue(state.expandable)
        self.assertTrue(state.expanded)
        self.assertFalse(state.collapsed)

        row.set_open(False)
        self.app.processEvents()
        state = accessible.state()
        self.assertTrue(state.expandable)
        self.assertFalse(state.expanded)
        self.assertTrue(state.collapsed)

    def test_empty_disclosure_is_non_interactive(self):
        root = QWidget()
        root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(root)
        row = grouped_settings.DisclosureRow("Empty", None)
        layout.addWidget(row)
        root.resize(500, 120)
        root.show()
        self.app.processEvents()
        self.addCleanup(root.deleteLater)

        self.assertEqual(row.header.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertEqual(row.header.cursor().shape(), Qt.CursorShape.ArrowCursor)
        self._click_right_edge(row.header)
        self.assertFalse(row.is_open)

    def test_feature_details_toggles_on_right_edge_click(self):
        root = QWidget()
        root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(root)
        view, body = feature_details.details("More details")
        body.addWidget(QPushButton("First"))
        body.addWidget(QPushButton("Second"))
        layout.addWidget(view)
        root.resize(600, 320)
        root.show()
        view.reconcile()
        self.app.processEvents()
        self.addCleanup(root.deleteLater)

        row = view.grouped_row
        self._click_right_edge(row.header)
        self.assertTrue(row.is_open)
        self.assertTrue(view.content.isVisibleTo(root))

        self._click_right_edge(row.header)
        self.assertFalse(row.is_open)
        self.assertFalse(view.content.isVisibleTo(root))


if __name__ == "__main__":
    unittest.main()
