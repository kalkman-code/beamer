"""Open the real Overview combo popups and check each row has room to paint."""

import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QStyle, QStyleOptionComboBox, QStyleOptionViewItem

import platform_parts
import test_map160
import test_qtport_pages as fixture
import tokens


def load_tests(loader, tests, pattern):
    # The inherited map fixture runs its own tests separately.
    return unittest.TestSuite([OverviewPopupWidth('test_overview_combo_popups_fit_their_items')])


class OverviewPopupWidth(test_map160.PageMap):
    def test_overview_combo_popups_fit_their_items(self):
        window = self.window
        page = self.overview()
        name = 'Home office with a shared display'
        with patch('overview_page.overview.profile_choices', return_value=([('home', name), ('desk', 'Desk')], 'home')):
            page.refresh()
        for appearance in ('light', 'dark'):
            window._apply_appearance(appearance)
            for width in (640, 1004):
                window.resize(width, 720)
                fixture.settle(self.app)
                self.assertEqual(window.width(), width)
                with self.subTest(appearance=appearance, width=width):
                    self.assert_profile_inline(page, name)
                    self.assert_popup_fits(page.controls['profile'])

    def assert_profile_inline(self, page, name):
        row = page.rows['profile']
        caption = page.headings['profile']
        combo = page.controls['profile']
        self.scroll_to_control(row, margin=4)
        self.assertTrue(row.visibleRegion().contains(row.rect()))
        self.assertFalse(row.grab().isNull())
        caption_bounds, combo_bounds, manage_bounds = (
            QRect(widget.mapTo(row, QPoint()), widget.size()) for widget in (caption, combo, page.profile_manage))
        self.assertGreaterEqual(caption.contentsRect().width(), caption.fontMetrics().horizontalAdvance(caption.text()))
        self.assertLess(caption_bounds.right(), combo_bounds.left())
        self.assertLess(combo_bounds.right(), manage_bounds.left())
        self.assertAlmostEqual(combo_bounds.center().y(), manage_bounds.center().y(), delta=1)
        for bounds in (caption_bounds, combo_bounds, manage_bounds):
            self.assertTrue(row.rect().contains(bounds), bounds)

        option = QStyleOptionComboBox()
        combo.initStyleOption(option)
        field = combo.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo)
        arrow = combo.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxArrow, combo)
        self.assertTrue(combo.rect().contains(arrow))
        self.assertTrue(arrow.isValid())
        elided = combo.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, field.width() - 2)
        self.assertTrue(elided.startswith('Home'), elided)
        self.assertTrue(elided.endswith('\u2026'), elided)
        self.assertEqual(combo.currentData(), 'home')
        self.assertEqual(combo.currentText(), name)
        self.assertEqual(combo.toolTip(), name)
        self.assertEqual(combo.accessibleName(), 'Profile')
        accessible = QAccessible.queryAccessibleInterface(combo)
        self.assertEqual(accessible.text(QAccessible.Text.Value), name)

    def assert_popup_fits(self, combo):
        self.scroll_to_control(combo)
        self.assertTrue(combo.isEnabled())
        self.assertTrue(combo.visibleRegion().contains(combo.rect()))
        initial_width = combo.width()
        selected = combo.currentIndex()
        QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
        view = combo.view()
        opened = view.isVisible()
        fixture.settle(self.app)
        try:
            if platform_parts.WAYLAND:
                # The compositor dismisses a grabbing popup opened by synthetic input (no input
                # serial); the popup still opened and keeps the geometry checked below.
                self.assertTrue(opened)
            else:
                self.assertTrue(view.isVisible())
            self.assertEqual(combo.width(), initial_width)
            column = combo.modelColumn()
            option = QStyleOptionViewItem()
            view.initViewItemOption(option)
            metrics = combo.fontMetrics()
            for row in range(combo.count()):
                index = combo.model().index(row, column, combo.rootModelIndex())
                title = combo.itemText(row)
                option.rect = QRect(0, 0, metrics.horizontalAdvance(title), metrics.height())
                required = view.itemDelegate().sizeHint(option, index).width() + tokens.STATE_PADDING[0]
                available = view.visualRect(index).intersected(view.viewport().rect()).width()
                self.assertGreaterEqual(available, required, title)
        finally:
            QTest.keyClick(view, Qt.Key.Key_Escape)
            fixture.settle(self.app)
        self.assertFalse(view.isVisible())
        self.assertEqual(combo.currentIndex(), selected)
