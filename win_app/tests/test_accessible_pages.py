"""Walk from the window, as UIA does, instead of querying isolated controls."""

import sys
import unittest

from PySide6.QtGui import QAccessible, QAccessibleActionInterface
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QAbstractSlider, QAbstractSpinBox,
                               QComboBox, QLineEdit, QWidget)

import test_qtport_pages as fixture
from PySide6.QtCore import QCoreApplication, QEvent, QSize
from PySide6.QtGui import QResizeEvent
import feature_ledger


def walk(interface):
    yield interface
    for index in range(interface.childCount()):
        child = interface.child(index)
        if child is not None:
            yield from walk(child)


class AccessiblePages(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_height_fitting_does_not_schedule_itself_but_width_changes_do(self):
        self.window._select_page('features')
        fixture.settle(self.app)
        ledger = self.window._page_ledgers['features']
        control = self.window.independent_sources_switch
        if not hasattr(ledger, '_adapt_timer'):
            ledger.select('input-sources')
            fixture.settle(self.app)
            self.assertTrue(control.isVisibleTo(ledger))
            self.assert_grouped_row_fits_once(ledger, control)
            return
        ledger._adapt_timer.stop()
        width, height = control.width(), control.height()
        QCoreApplication.sendEvent(control, QResizeEvent(QSize(width, height + 1), QSize(width, height)))
        self.assertFalse(ledger._adapt_timer.isActive(), 'Height fitting must not schedule another height fit')
        QCoreApplication.sendEvent(control, QResizeEvent(QSize(width + 1, height), QSize(width, height)))
        self.assertTrue(ledger._adapt_timer.isActive(), 'Width changes must still recalculate wrapped rows')
        for _ in range(20):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()
        self.assertFalse(ledger._adapt_timer.isActive(), 'A fixed-width page must settle')

    def assert_grouped_row_fits_once(self, page, control):
        # Grouped rows fit themselves in OptionRow.reflow on their own resize; there is no page
        # timer (f05af31a1). The same promise: a height change refits once and schedules nothing,
        # a width change still refits, and a fixed-width page settles.
        from unittest import mock
        from grouped_settings import OptionRow
        row = next(row for row in page.findChildren(OptionRow) if row.control is control)
        calls = []
        reflow = OptionRow.reflow

        def counted(target, *args):
            if target is row:
                calls.append(target.width())
            return reflow(target, *args)

        def drain():
            for _ in range(20):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                self.app.processEvents()

        self.window.resize(1000, 800)
        drain()
        with mock.patch.object(OptionRow, 'reflow', new=counted):
            drain()
            self.assertEqual(calls, [], 'A settled page must not refit its rows')
            width, height = row.width(), row.height()
            direction = row.line.direction()
            QCoreApplication.sendEvent(row, QResizeEvent(QSize(width, height + 1), QSize(width, height)))
            self.assertEqual(len(calls), 1)
            self.assertEqual(row.line.direction(), direction, 'Height alone must not change the row layout')
            drain()
            self.assertEqual(len(calls), 1, 'Height fitting must not schedule another height fit')
            self.window.resize(700, 800)
            drain()
            self.assertNotEqual(row.width(), width)
            self.assertGreater(len(calls), 1, 'Width changes must still recalculate wrapped rows')
            self.assertEqual(calls[-1], row.width())
            settled = len(calls)
            drain()
            self.assertEqual(len(calls), settled, 'A fixed-width page must settle')

    def test_every_visible_control_is_reachable_named_and_actionable(self):
        kinds = (QAbstractButton, QAbstractItemView, QAbstractSlider, QAbstractSpinBox, QComboBox, QLineEdit)
        pages = []
        for key in self.window._page_indexes:
            self.window._select_page(key)
            fixture.settle(self.app)
            interfaces = list(walk(QAccessible.queryAccessibleInterface(self.window)))
            objects = [interface.object() for interface in interfaces]
            content = self.window._zoom_content
            expected = [control for control in content.findChildren(QWidget)
                        if isinstance(control, kinds) and control.isVisibleTo(content)
                        and not (isinstance(control, feature_ledger.CapabilityRegister) and control.widget_rows)
                        and not (isinstance(control, QLineEdit)
                                 and isinstance(control.parentWidget(), (QComboBox, QAbstractSpinBox)))]
            self.assertTrue(expected, key)
            for control in expected:
                with self.subTest(page=key, control=control.accessibleName() or control.objectName()):
                    self.assertTrue(control in objects, 'Visible control is missing from the window accessibility tree')
                    interface = interfaces[objects.index(control)]
                    self.assertTrue(interface.text(QAccessible.Text.Name).strip())
                    self.assertTrue(interface.actionInterface() is not None or interface.valueInterface() is not None
                                    or interface.editableTextInterface() is not None or interface.tableInterface() is not None)
            pages.append(key)
        self.assertGreaterEqual(len(pages), 10)

    def test_embedded_switch_action_changes_the_real_setting(self):
        self.window._select_page('features')
        self.window.features_page.select('input-sources')
        fixture.settle(self.app)
        controls = list(walk(QAccessible.queryAccessibleInterface(self.window)))
        interface = next(i for i in controls if i.object() is self.window.independent_sources_switch)
        action = interface.actionInterface()
        before = self.window._config.independent_sources
        action.doAction(QAccessibleActionInterface.toggleAction())
        fixture.settle(self.app)
        self.assertEqual(self.window._config.independent_sources, not before)
        action.doAction(QAccessibleActionInterface.toggleAction())
        fixture.settle(self.app)
        self.assertEqual(self.window._config.independent_sources, before)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows enum combo provider')
    def test_combo_accessible_value_commits_and_rejects_unknown_or_disabled_choices(self):
        self.window._select_page('app')
        fixture.settle(self.app)
        interface = next(i for i in walk(QAccessible.queryAccessibleInterface(self.window))
                         if i.object() is self.window.window_size_choice)
        interface.setText(QAccessible.Text.Value, '300%')
        fixture.settle(self.app)
        self.assertEqual(self.window._ui_zoom, 3.0)
        interface.setText(QAccessible.Text.Value, 'unknown zoom')
        self.assertEqual(self.window._ui_zoom, 3.0)
        option = self.window.window_size_choice.model().item(self.window.window_size_choice.findText('100%'))
        option.setEnabled(False)
        interface.setText(QAccessible.Text.Value, '100%')
        self.assertEqual(self.window._ui_zoom, 3.0)
        option.setEnabled(True)
        self.window.window_size_choice.setEnabled(False)
        interface.setText(QAccessible.Text.Value, '100%')
        self.assertEqual(self.window._ui_zoom, 3.0)
        self.window.window_size_choice.setEnabled(True)
        interface.setText(QAccessible.Text.Value, '100%')
        fixture.settle(self.app)
        self.assertEqual(self.window._ui_zoom, 1.0)

    def test_zoom_keeps_controls_reachable_and_actionable_from_the_window(self):
        for zoom in (3.0, 0.75, 1.0):
            self.window._set_zoom(zoom)
            view = QAccessible.queryAccessibleInterface(self.window._zoom_view)
            content = view.child(0)
            self.assertEqual(view.childCount(), 1)
            self.assertIs(content.object(), self.window._zoom_content)
            self.assertIs(content.parent().object(), self.window._zoom_view)
            self.assertEqual(view.indexOfChild(content), 0)
            self.test_every_visible_control_is_reachable_named_and_actionable()
            self.test_embedded_switch_action_changes_the_real_setting()


if __name__ == '__main__':
    unittest.main()
