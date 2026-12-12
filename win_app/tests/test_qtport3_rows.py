"""Flat Qt settings and Mobile property rows with synthetic offscreen widgets."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton, QStyle, QStyleOptionComboBox, QStyleOptionViewItem, QVBoxLayout, QWidget

import feature_ledger
import mobile_page
import theme
import widgets


class FlatRowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def settle(self):
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def show(self, page, width=640):
        page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        page.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        page.resize(width, 800)
        page.show()
        self.addCleanup(page.deleteLater)
        self.settle()

    def ledger(self):
        capabilities = []
        roots = []
        for key in ('first', 'second'):
            root = QWidget()
            layout = QVBoxLayout(root)
            layout.addWidget(QPushButton('One'))
            layout.addWidget(QPushButton('Two'))
            roots.append(root)
            capabilities.append(feature_ledger.Capability(
                key, key.title(), root, lambda: 'Ready', 'This computer',
                'Choose the setting.', 'app', lambda: ''))
        page = feature_ledger.CapabilityLedgerPage(None, [('Settings', capabilities)], always_open=True)
        self.show(page)
        return page, roots

    def test_rich_cards_stay_open_together_and_headers_do_not_toggle(self):
        page, roots = self.ledger()
        for item, capability in page._records:
            self.assertTrue(item.isExpanded())
            self.assertTrue(capability.controls.isVisibleTo(page))
            self.assertFalse(item.flags() & Qt.ItemFlag.ItemIsSelectable)
            self.assertNotIn('Collapsed', item.data(0, Qt.ItemDataRole.AccessibleTextRole))
            page._open_item(item, 0)
        page.collapse_all()
        page.select('first')
        self.settle()
        self.assertTrue(all(root.isVisibleTo(page) for root in roots))
        self.assertTrue(all(item.isExpanded() for item, _ in page._records))

    def test_wrapped_content_changes_refit_an_open_row_at_the_same_width(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        label = QLabel('Short status')
        label.setWordWrap(True)
        layout.addWidget(label)
        layout.addWidget(QPushButton('Export'))
        layout.addWidget(QPushButton('Import'))
        capability = feature_ledger.Capability(
            'status', 'Status', root, lambda: 'Ready', 'This computer',
            'Export status.', 'app', lambda: '')
        page = feature_ledger.CapabilityLedgerPage(None, [('Settings', [capability])], always_open=True)
        self.show(page)
        item = page._records[0][0]
        body = page._inline_detail_containers[item.data(0, Qt.ItemDataRole.UserRole + 3)]
        original_width, original_height = body.width(), body.height()
        label.setText('An export error with enough detail to wrap across several lines. ' * 10)
        self.settle()
        self.assertEqual(body.width(), original_width)
        self.assertGreater(body.height(), original_height)
        self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
        self.assertLess(root.geometry().bottom(), body.height())
        with patch.object(page, '_fit_active_controls', wraps=page._fit_active_controls) as fit:
            self.settle()
            fit.assert_not_called()
        label.setText('Short status')
        self.settle()
        self.assertEqual(body.height(), original_height)
        with patch.object(page, '_fit_active_controls', wraps=page._fit_active_controls) as fit:
            self.settle()
            fit.assert_not_called()

    def test_flat_header_has_one_text_renderer_and_no_disclosure_behind_it(self):
        page, _roots = self.ledger()
        item = page._records[0][0]
        option = QStyleOptionViewItem()
        option.rect = QRect(0, 0, 640, 80)
        image = QImage(option.rect.size(), QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        page.register.itemDelegate().paint(painter, option, page.register.indexFromItem(item))
        painter.end()
        panel = QColor(theme.colour('panel')).rgba()
        self.assertTrue(all(image.pixel(x, y) == panel
                            for y in range(image.height()) for x in range(image.width())),
                        'The delegate must paint only the background behind a widget header')
        header = page.register.itemWidget(item, 0)
        raster = header.grab().toImage()
        colours = {raster.pixel(x, y) for y in range(raster.height()) for x in range(raster.width())}
        self.assertGreater(len(colours), 1, 'The widget header must still render its text')

    def test_hidden_ledger_defers_fitting_until_shown_again(self):
        page, roots = self.ledger()
        item = page._records[0][0]
        body = page._inline_detail_containers[item.data(0, Qt.ItemDataRole.UserRole + 3)]
        original_height = body.height()
        page.hide()
        label = QLabel('A detailed status that must wrap when the page returns. ' * 20)
        label.setWordWrap(True)
        roots[0].layout().addWidget(label)
        with patch.object(page, '_fit_register', wraps=page._fit_register) as fit:
            page.refresh_states()
            self.settle()
            fit.assert_not_called()
            page.show()
            self.settle()
            self.assertGreater(fit.call_count, 0)
        self.assertGreater(body.height(), original_height)
        self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
        self.assertLess(roots[0].geometry().bottom(), body.height())

    def test_register_fits_actual_rows_when_native_widget_minimum_exceeds_row_hint(self):
        page, _roots = self.ledger()
        for item, _capability in page._records:
            page.register.itemWidget(item, 0).setMinimumHeight(140)
        page.schedule_fit()
        self.settle()
        for item, _capability in page._records:
            self.assertLess(page.register.visualItemRect(item).bottom(), page.register.viewport().height())
            detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
            self.assertLess(page.register.visualItemRect(detail).bottom(), page.register.viewport().height())

    def test_owner_availability_survives_refresh_and_page_return(self):
        page, roots = self.ledger()
        feature_ledger.set_available(roots[0], False)
        for _ in range(3):
            page.refresh_states()
            page.collapse_all()
            page.hide()
            page.show()
        self.settle()
        self.assertFalse(roots[0].isVisibleTo(page))
        self.assertTrue(page._records[0][0].isHidden())
        self.assertTrue(roots[1].isVisibleTo(page))
        feature_ledger.set_available(roots[0], True)
        self.settle()
        self.assertTrue(roots[0].isVisibleTo(page))

    def test_refresh_immediately_reconciles_one_two_one_controls(self):
        page, roots = self.ledger()
        item = page._records[0][0]
        first, second = roots[0].findChildren(QPushButton)
        second.hide()
        page.refresh_states()
        self.assertIs(page._inline_controls[item][0].control, first)
        second.show()
        page.refresh_states()
        self.assertNotIn(item, page._inline_controls)
        self.assertTrue(item.isExpanded())
        self.assertTrue(roots[0].isVisibleTo(page))
        second.hide()
        page.refresh_states()
        self.assertIs(page._inline_controls[item][0].control, first)
        self.settle()
        header = page._inline_controls[item][0]
        self.assertTrue(header.scope_badge.isVisibleTo(header))

    def test_owner_survives_deferred_deletion_between_rich_and_single_states(self):
        import shiboken6

        page, roots = self.ledger()
        root = roots[0]
        item = page._records[0][0]
        first, second = root.findChildren(QPushButton)
        changes = []
        first.clicked.connect(lambda: changes.append('first'))
        second.clicked.connect(lambda: changes.append('second'))
        for _ in range(3):
            second.hide()
            page.refresh_states()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertTrue(shiboken6.isValid(root))
            self.assertTrue(shiboken6.isValid(first))
            self.assertTrue(shiboken6.isValid(second))
            self.assertIs(page._inline_controls[item][0].control, first)
            first.click()
            second.show()
            page.refresh_states()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.settle()
            self.assertTrue(shiboken6.isValid(root))
            self.assertTrue(first.isVisibleTo(root))
            self.assertTrue(second.isVisibleTo(root))
            second.click()
        self.assertEqual(changes, ['first', 'second'] * 3)

    def test_single_switch_is_unboxed_and_keeps_its_callback(self):
        switch = widgets.Switch('Enabled')
        changes = []
        switch.toggled.connect(changes.append)
        capability = feature_ledger.Capability('switch', 'Enabled', switch, lambda: 'Off',
            'This computer', 'Enable the setting.', 'app', lambda: '')
        page = feature_ledger.CapabilityLedgerPage(None, [('Settings', [capability])], always_open=True)
        self.show(page)
        self.assertEqual(switch.text(), '')
        self.assertLessEqual(switch.width(), 44)
        switch.click()
        self.assertEqual(changes, [True])

    def test_native_options_keep_complete_titles_and_shrink_with_the_card(self):
        choice = QComboBox()
        title = 'A complete longer native option title'
        choice.addItem(title)
        capability = feature_ledger.Capability('choice', 'Choice', choice, lambda: title,
            'This computer', 'Choose the setting.', 'app', lambda: '')
        page = feature_ledger.CapabilityLedgerPage(None, [('Settings', [capability])], always_open=True)
        self.show(page, 800)
        natural = choice.sizeHint().width()
        self.assertGreaterEqual(choice.width(), natural)
        page.resize(340, 800)
        self.settle()
        self.assertLessEqual(choice.width(), page.register.viewport().width() - 24)
        page.resize(800, 800)
        self.settle()
        self.assertGreaterEqual(choice.width(), natural)

    def test_module_body_has_one_heading_and_no_nested_border(self):
        root = widgets.Module('Choice')
        root.body.addWidget(QPushButton('First'))
        root.body.addWidget(QPushButton('Second'))
        capability = feature_ledger.Capability('choice', 'Choice', root, lambda: 'Ready',
            'This computer', 'Choose the setting.', 'app', lambda: '')
        page = feature_ledger.CapabilityLedgerPage(None, [('Settings', [capability])], always_open=True)
        self.show(page)
        self.assertTrue(root.eyebrow.isHidden())
        self.assertEqual(root.property('vernier'), 'plain')

    def test_mobile_properties_remain_trailing_and_save_on_change(self):
        old_style = self.app.styleSheet()
        self.app.setStyleSheet(theme.stylesheet())
        self.addCleanup(self.app.setStyleSheet, old_style)
        state = dict(config=dict(enabled=True, screen_id='primary', position='right', size='standard'),
                     displays=[dict(id='primary', name='Primary display', rect=(0, 0, 1920, 1080))],
                     supported=True, fallback=False)
        calls = []
        def change(**values):
            calls.append(values)
            state['config'].update(values)
        page = mobile_page.MobilePage(phone_zone_state=lambda: state,
            update_phone_zone=change, has_paired=lambda: True)
        self.show(page)
        for width in (640, 1024, 480):
            page.resize(width, 800)
            self.settle()
            for name, control in page.zone_control_rows:
                self.assertLess(name.geometry().right(), control.geometry().left())
                self.assertLessEqual(control.width(), 240)
                self.assertLessEqual(control.height(), 40)
                self.assertLess(abs(name.geometry().center().y() - control.geometry().center().y()), 4)
                option = QStyleOptionComboBox()
                control.initStyleOption(option)
                room = control.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                    QStyle.SubControl.SC_ComboBoxEditField, control).width()
                self.assertGreaterEqual(room, control.fontMetrics().horizontalAdvance(control.currentText()))
        page.phone_zone_size.setCurrentIndex(page.phone_zone_size.findData('large'))
        self.assertEqual(calls[-1], {'size': 'large'})
        page.refresh()
        self.assertEqual(page.phone_zone_size.currentData(), 'large')

    def test_mobile_first_layout_fits_360_without_a_phone_zone_adapter(self):
        old_style, old_font = self.app.styleSheet(), self.app.font()
        self.addCleanup(self.app.setStyleSheet, old_style)
        self.addCleanup(self.app.setFont, old_font)
        self.app.setFont(theme.font(13))
        self.app.setStyleSheet(theme.stylesheet())
        page = mobile_page.MobilePage(has_paired=lambda: True)
        self.show(page, 360)
        self.assertEqual(page.width(), 360)
        note = page.phone_zone_note
        self.assertLessEqual(note.mapTo(page, note.rect().bottomRight()).x(), 360)


if __name__ == '__main__':
    unittest.main()
