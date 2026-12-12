"""Native regressions for the viewport-owned settings register and inspector sheet."""

import os
import unittest
from unittest.mock import patch
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication, QLabel, QPushButton

import feature_ledger
import kvm_bridge_win
import theme
import widgets


class SettingsInspectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def setUp(self):
        self.previous_dark = theme.is_dark()
        owner = SimpleNamespace(scope_labels={}, page_subtitles={})
        self.page, layout = kvm_bridge_win.WindowsApplication._page_shell(
            owner, "Features", "Inspect a setting without changing it.", show_alpha=False)
        self.page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.controls = []
        capabilities = []
        self.selections = []
        self.edits = []
        for index in range(24):
            module = widgets.Module("Saved controls")
            button = QPushButton("Change saved setting")
            button.clicked.connect(lambda: self.edits.append(True))
            module.body.addWidget(button)
            module.body.addWidget(QPushButton("Another saved setting"))
            if index == 1:
                for _ in range(24):
                    module.body.addWidget(QLabel("A retained control with useful content"))
            self.controls.append(module)
            capabilities.append(feature_ledger.Capability(
                str(index), f"Capability {index}", module, lambda: "Off", "This PC",
                "Explains this setting's effect.", "gesture", lambda: "Off"))
        self.ledger = feature_ledger.CapabilityLedgerPage(
            None, [("Move", capabilities)], self.selections.append)
        layout.addWidget(self.ledger, 1)
        self.page.resize(1300, 640)
        self.page.show()
        self.settle()

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        theme.set_dark(self.previous_dark)

    def settle(self):
        for _ in range(10):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def test_wide_page_scroll_moves_the_attached_row_and_controls_together(self):
        self.ledger.select("0")
        self.settle()
        item = self.ledger.register.currentItem()
        before = self.ledger.detail.mapTo(self.page.viewport(), QPoint())
        self.assertEqual(self.ledger.register.verticalScrollBar().maximum(), 0)
        self.assertGreater(self.page.verticalScrollBar().maximum(), 0)
        self.page.verticalScrollBar().setValue(min(120, self.page.verticalScrollBar().maximum()))
        self.settle()
        after = self.ledger.detail.mapTo(self.page.viewport(), QPoint())
        self.assertEqual(before.y() - after.y(), self.page.verticalScrollBar().value())
        row = self.ledger.register.visualItemRect(item)
        self.assertEqual(self.ledger.detail.mapTo(self.ledger.register.viewport(), QPoint()).y(), row.bottom() + 1)
        self.assertTrue(self.ledger.detail_column.isHidden())

    def test_closed_narrow_register_uses_page_space_without_hidden_inspector_scroll(self):
        self.page.resize(650, 640)
        self.settle()
        self.assertTrue(self.ledger._narrow)
        self.assertFalse(self.ledger._sheet_open)
        self.assertGreater(self.page.verticalScrollBar().maximum(), 0)
        self.assertGreater(self.ledger.register.height(), 350)
        self.page.verticalScrollBar().setValue(self.page.verticalScrollBar().maximum())
        self.settle()
        self.assertTrue(self.ledger.register.visualItemRect(self.ledger._records[-1][0]).intersects(
            self.ledger.register.viewport().rect()))
        last = self.ledger.register.visualItemRect(self.ledger._records[-1][0])
        top = self.ledger.register.viewport().mapTo(self.page.viewport(), last.topLeft()).y()
        self.assertLess(top, self.page.viewport().height())
        self.assertGreater(top + last.height(), 0)
        self.assertEqual(self.edits, [])

    def test_empty_inspector_is_short_helpful_and_has_no_empty_metadata(self):
        self.assertIsNone(self.ledger._active_capability)
        self.assertEqual(self.ledger.register.columnCount(), 1)
        self.assertTrue(self.ledger.register.isHeaderHidden())
        self.assertEqual(self.ledger.detail_heading.text(), 'Choose a capability')
        self.assertFalse(self.ledger.detail_hint.isHidden())
        self.assertTrue(all(row.isHidden() for row in self.ledger._detail_rows))
        self.assertTrue(self.ledger.detail_header.isHidden())
        self.assertTrue(all(not item.isExpanded() for item, _ in self.ledger._records))

    def test_late_child_has_visibility_baseline_and_keeps_real_changes(self):
        self.page.hide()
        child = QLabel("A late control")
        self.controls[0].body.addWidget(child)
        self.assertEqual(child.property("_ledger_explicit_hidden"), child.isHidden(),
                         "new children need an explicit visibility baseline")
        child.show()
        self.assertTrue(self.ledger._column_content_dirty)
        self.ledger._column_content_dirty = False
        self.ledger._adapt_timer.stop()
        QCoreApplication.sendEvent(child, QEvent(QEvent.Type.ShowToParent))
        self.assertFalse(self.ledger._column_content_dirty,
                         "an unchanged inherited show is not new content")
        child.hide()
        self.assertTrue(self.ledger._column_content_dirty)
        self.assertFalse(self.ledger._adapt_timer.isActive(), "hidden pages must stay dormant")

    def test_narrow_selection_opens_sheet_and_return_keeps_selected_row(self):
        self.page.resize(650, 640)
        self.settle()
        self.ledger.select("23")
        self.settle()
        self.assertTrue(self.ledger._narrow)
        self.assertTrue(self.ledger.splitter.isHidden())
        self.assertFalse(self.ledger.register_column.isHidden())
        self.assertTrue(self.ledger.detail_column.isHidden())
        self.assertTrue(self.ledger.register.currentItem().isExpanded())
        self.assertLess(self.ledger.detail.mapTo(self.page.viewport(), QPoint()).y(),
                        self.page.viewport().height())
        self.ledger._show_register()
        self.settle()
        self.assertFalse(self.ledger.register_column.isHidden())
        self.assertTrue(self.ledger.detail_column.isHidden())
        self.assertEqual(self.page.verticalScrollBar().value(), 0)
        item = self.ledger.register.currentItem()
        self.assertEqual(item.data(0, Qt.ItemDataRole.UserRole).key, "23")
        self.assertTrue(self.ledger.register.visualItemRect(item).intersects(
            self.ledger.register.viewport().rect()))
        self.ledger.register.itemActivated.emit(item, 0)
        self.settle()
        self.assertTrue(item.isExpanded())
        self.assertTrue(self.ledger._sheet_open)
        self.assertEqual(self.edits, [])

    def test_clicking_open_row_header_closes_drawer_without_moving_the_row(self):
        self.page.resize(650, 640)
        self.settle()
        self.ledger.select("23")
        self.settle()
        item = self.ledger.register.currentItem()
        before = self.ledger.register.visualItemRect(item)
        scroll = self.page.verticalScrollBar().value()
        self.ledger.register.itemClicked.emit(item, 0)
        self.settle()
        self.assertTrue(self.ledger.detail_column.isHidden())
        self.assertEqual(self.page.verticalScrollBar().value(), min(scroll, self.page.verticalScrollBar().maximum()))
        self.assertFalse(item.isExpanded())
        after = self.ledger.register.visualItemRect(item)
        self.assertEqual(after.topLeft(), before.topLeft())
        self.assertEqual(after.height(), before.height())
        self.ledger.register.itemClicked.emit(item, 0)
        self.settle()
        self.assertTrue(item.isExpanded())
        self.assertTrue(self.ledger._sheet_open)

    def test_clicking_another_row_switches_the_open_drawer(self):
        self.ledger.select("23")
        self.settle()
        other = self.ledger._records[1][0]
        self.ledger.register.scrollToItem(other)
        self.settle()
        row = self.ledger.register.visualItemRect(other)
        point = self.ledger.register.viewport().mapTo(self.page.widget(), row.center())
        self.page.ensureVisible(point.x(), point.y(), 0, row.height() // 2)
        self.settle()
        # Qt ignores row presses until the drawer animation finishes.
        for _ in range(100):
            if self.ledger.register.state() == QAbstractItemView.State.NoState:
                break
            QTest.qWait(10)
        self.assertEqual(self.ledger.register.state(), QAbstractItemView.State.NoState)
        self.settle()
        position = self.ledger.register.visualItemRect(other).center()
        self.assertIs(self.ledger.register.itemAt(position), other)
        visible = self.ledger.register.viewport().mapTo(self.page.viewport(), position)
        self.assertTrue(self.page.viewport().rect().contains(visible))
        QTest.mouseClick(self.ledger.register.viewport(), Qt.MouseButton.LeftButton,
                         pos=position)
        self.settle()
        self.assertEqual(self.ledger._active_capability.key,
                         other.data(0, Qt.ItemDataRole.UserRole).key)
        self.assertTrue(self.ledger._sheet_open)

    def test_short_owner_shrinks_after_long_owner_without_stretching_controls(self):
        self.ledger.select("0")
        self.settle()
        short = self.ledger.detail.height()
        self.ledger.select("1")
        self.settle()
        self.assertGreater(self.ledger.detail.height(), short)
        self.assertEqual(self.ledger.detail_column.verticalScrollBar().maximum(), 0)
        long_extent = self.page.verticalScrollBar().maximum()
        self.ledger.select("0")
        self.settle()
        self.assertAlmostEqual(self.ledger.detail.height(), short, delta=1)
        self.assertLess(self.page.verticalScrollBar().maximum(), long_extent)
        self.assertEqual(self.ledger.detail_column.verticalScrollBar().value(), 0)
        self.assertIs(self.controls[0].parentWidget(), self.ledger.detail_content)
        self.assertTrue(self.controls[1].isHidden())
        self.assertEqual(self.edits, [])

    def test_hidden_content_change_refits_when_the_page_returns(self):
        self.ledger.select("0")
        label = widgets.label("Brief explanation", "note", wrap=True)
        self.controls[0].body.addWidget(label)
        self.settle()
        original = self.ledger.detail.height()
        self.page.hide()
        label.setText("A changed explanation that must wrap at the retained width. " * 30)
        self.settle()
        self.page.show()
        self.settle()
        self.assertGreater(self.ledger.detail.height(), original)
        self.page.hide()
        label.setText("Brief explanation")
        self.settle()
        self.page.show()
        self.settle()
        heights = []
        node = label
        while node is not None and node is not self.ledger:
            heights.append((type(node).__name__, node.minimumHeight(), node.sizeHint().height(),
                            node.heightForWidth(node.width()) if node.hasHeightForWidth() else None,
                            getattr(node, "_column_fit_base_height", None),
                            getattr(node, "_column_fit_applied_height", None)))
            node = node.parentWidget()
        self.assertAlmostEqual(self.ledger.detail.height(), original, delta=1, msg=str(heights))

    def test_active_wrapped_control_adapts_after_narrowing_and_widening(self):
        label = widgets.label("A useful explanation that wraps when the page becomes narrow. " * 14,
                              "note", wrap=True)
        self.controls[0].body.addWidget(label)
        self.ledger.select("0")
        self.settle()
        wide = label.height()
        self.page.resize(480, 640)
        self.settle()
        self.assertGreater(label.height(), wide)
        bottom = label.mapTo(self.ledger.detail, label.rect().bottomLeft()).y()
        self.assertLess(bottom, self.ledger.detail.height())
        self.page.resize(1300, 640)
        self.settle()
        self.assertAlmostEqual(label.height(), wide, delta=1)

    def test_content_change_retries_wider_width_even_when_narrow_height_is_unchanged(self):
        self.page.resize(800, 600)
        self.settle()
        bare_width = round(kvm_bridge_win.page_column_width(self.page.contentsRect().width()))
        shortened = False

        def natural_height():
            # Models a word moving onto the preceding line only at the wider width.
            return 180 if shortened and self.ledger.width() >= bare_width else 1000

        with patch.object(self.ledger, "natural_height", side_effect=natural_height):
            self.page.column_fit.invalidate()
            self.settle()
            self.assertLess(self.ledger.width(), bare_width)
            shortened = True
            self.ledger._notify_column_fit()
            self.settle()
            self.assertEqual(self.ledger.width(), bare_width)
            self.assertEqual(self.page.verticalScrollBar().maximum(), 0)

    def test_programmatic_selection_without_reveal_keeps_narrow_register_open(self):
        self.ledger.select("0", reveal=False)
        self.page.resize(650, 640)
        self.settle()
        self.assertTrue(self.ledger._narrow)
        self.assertFalse(self.ledger.register_column.isHidden())
        self.assertTrue(self.ledger.detail_column.isHidden())
        self.assertEqual(self.page.verticalScrollBar().value(), 0)
        self.ledger.select("1", reveal=False)
        self.settle()
        self.assertEqual(self.ledger._active_capability.key, "1")
        self.assertFalse(self.ledger.register_column.isHidden())
        self.assertTrue(self.ledger.detail_column.isHidden())
        self.assertEqual(self.page.verticalScrollBar().value(), 0)
        self.ledger.register.itemClicked.emit(self.ledger.register.currentItem(), 0)
        self.settle()
        self.assertTrue(self.ledger.register.currentItem().isExpanded())
        self.assertTrue(self.ledger._sheet_open)

    def test_inline_register_has_no_group_heading_that_can_open_a_sheet(self):
        self.page.resize(650, 640)
        self.ledger.select("0")
        self.settle()
        self.ledger._show_register()
        self.settle()
        self.assertEqual(self.ledger.register.topLevelItemCount(), len(self.controls))
        self.assertFalse(self.ledger._group_roots)
        self.assertFalse(self.ledger._sheet_open)
        self.assertTrue(all(not item.isExpanded() for item, _ in self.ledger._records))
        self.assertFalse(self.ledger.register_column.isHidden())
        self.assertTrue(self.ledger.detail_column.isHidden())
        self.assertEqual(self.page.verticalScrollBar().value(), 0)
        self.assertEqual(self.edits, [])

    def test_generic_diagrams_are_absent_and_all_surfaces_follow_appearance(self):
        self.ledger.select("0")
        self.settle()
        self.assertTrue(self.ledger.specimen.isHidden())
        for dark in (False, True, False):
            with self.subTest(dark=dark):
                theme.set_dark(dark)
                self.page.setStyleSheet(theme.stylesheet())
                self.settle()
                self.assertEqual(self.ledger.detail.palette().color(QPalette.ColorRole.Window).name(),
                                 theme.colour("panel"))
                self.assertEqual(self.controls[0].palette().color(QPalette.ColorRole.Window).name(),
                                 theme.colour("panel"))

    def test_keyboard_row_selection_does_not_change_settings(self):
        self.ledger.select("0")
        self.ledger.register.setFocus()
        QTest.keyClick(self.ledger.register, Qt.Key.Key_Down)
        self.settle()
        self.assertEqual(self.ledger._active_capability.key, "1")
        self.assertEqual(self.edits, [])


if __name__ == "__main__":
    unittest.main()
