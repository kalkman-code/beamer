"""Open the real Overview combo popups and check each row has room to paint."""

import unittest
from unittest.mock import PropertyMock, patch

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
        service = window.audio_service
        outputs = [
            dict(id='studio', name='Studio headphones', available=True),
            dict(id='usb', name='Headphones (USB Audio Interface with Surround Sound)', available=True),
        ]
        snapshot = service.snapshot
        with patch.object(service, 'snapshot', side_effect=lambda *a, **k: dict(snapshot(*a, **k), outputs=outputs)), \
                patch.object(type(service), 'available', new_callable=PropertyMock, return_value=True), \
                patch.object(service, 'configure'):
            window.audio_page._change(enabled=True, output='usb')
            page = self.overview()
            page.refresh()

        keys = ['output', 'appearance', 'profile']
        if not platform_parts.WAYLAND:
            keys.insert(0, 'input')
        for appearance in ('light', 'dark'):
            window._apply_appearance(appearance)
            for width in (640, 1004):
                window.resize(width, 720)
                fixture.settle(self.app)
                self.assertEqual(window.width(), width)
                with self.subTest(appearance=appearance, width=width, control='closed output'):
                    self.assert_output_inline(page, outputs[1]['name'])
                for key in keys:
                    with self.subTest(appearance=appearance, width=width, control=key):
                        self.assert_popup_fits(page.controls[key])

    def assert_output_inline(self, page, device):
        row = page.rows['output']
        caption = page.captions['output']
        combo = page.controls['output']
        chevron = next(label for label in page.links['output'].findChildren(type(caption))
                       if label.property('vernier') == 'overview-chevron')
        self.scroll_to_control(row, margin=4)
        self.assertTrue(row.visibleRegion().contains(row.rect()))
        self.assertFalse(row.grab().isNull())

        caption_bounds, chevron_bounds, combo_bounds = (
            QRect(widget.mapTo(row, QPoint()), widget.size()) for widget in (caption, chevron, combo))
        self.assertGreaterEqual(caption.contentsRect().width(), caption.fontMetrics().horizontalAdvance(caption.text()))
        self.assertLess(caption.height(), 2 * caption.fontMetrics().lineSpacing())
        self.assertAlmostEqual(caption_bounds.center().y(), chevron_bounds.center().y(), delta=1)
        self.assertAlmostEqual(caption_bounds.center().y(), combo_bounds.center().y(), delta=1)
        self.assertLess(caption_bounds.right(), chevron_bounds.left())
        self.assertLess(chevron_bounds.right(), combo_bounds.left())
        for bounds in (caption_bounds, chevron_bounds, combo_bounds):
            self.assertTrue(row.rect().contains(bounds), bounds)

        option = QStyleOptionComboBox()
        combo.initStyleOption(option)
        field = combo.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo)
        arrow = combo.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxArrow, combo)
        self.assertTrue(combo.rect().contains(arrow))
        self.assertTrue(arrow.isValid())
        elided = combo.fontMetrics().elidedText(device, Qt.TextElideMode.ElideRight, field.width() - 2)
        self.assertTrue(elided.startswith('Headphones'), elided)
        self.assertTrue(elided.endswith('\u2026'), elided)
        self.assertEqual(combo.currentData(), 'usb')
        self.assertEqual(combo.currentText(), device)
        self.assertEqual(combo.toolTip(), device)
        self.assertEqual(combo.accessibleName(), f'Output device, {device}')
        accessible = QAccessible.queryAccessibleInterface(combo)
        self.assertIn(device, accessible.text(QAccessible.Text.Name))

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
