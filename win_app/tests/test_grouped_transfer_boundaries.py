"""Retained Grouped widgets must invalidate their former native layout items."""

import json
import sys
import unittest
from unittest import mock

from PySide6.QtWidgets import QApplication, QLabel, QLayout, QVBoxLayout, QWidget
import shiboken6

import grouped_input_pages
import grouped_design_pages
import grouped_settings
import test_qtport_pages as fixture
import widgets


def layout_slot(widget):
    parent = widget.parentWidget()
    if parent is not None:
        for layout in parent.findChildren(QLayout):
            index = layout.indexOf(widget)
            if index >= 0:
                return layout, layout.itemAt(index)
    return None, None


class NestedInputTransfer(unittest.TestCase):
    def test_take_invalidates_an_item_in_a_nested_source_layout(self):
        app = QApplication.instance() or QApplication([])
        source, target = QWidget(), QWidget()
        outer = QVBoxLayout(source)
        nested = QVBoxLayout()
        outer.addLayout(nested)
        control = QLabel('Synthetic retained input control')
        nested.addWidget(control)
        item = nested.itemAt(0)
        try:
            self.assertTrue(shiboken6.isValid(item))
            self.assertIs(grouped_input_pages.InputPage._take(target, control), control)
            self.assertEqual(nested.indexOf(control), -1)
            self.assertFalse(shiboken6.isValid(item), 'Nested transfer retained its deleted native item')
            self.assertTrue(shiboken6.isValid(control))
            self.assertIs(control.parentWidget(), target)
        finally:
            source.deleteLater()
            target.deleteLater()
            app.processEvents()


class ReusedPanelRow(unittest.TestCase):
    def test_section_panel_invalidates_a_reused_rows_previous_item(self):
        app = QApplication.instance() or QApplication([])
        source = QWidget()
        layout = QVBoxLayout(source)
        nested = QVBoxLayout()
        layout.addLayout(nested)
        row = grouped_settings.OptionRow('Synthetic retained row', QLabel('Value'))
        nested.addWidget(row)
        item = nested.itemAt(0)
        panel = grouped_settings.SectionPanel('Synthetic section')
        try:
            self.assertTrue(shiboken6.isValid(item))
            self.assertIs(panel.add(row), row)
            self.assertEqual(nested.indexOf(row), -1)
            self.assertFalse(shiboken6.isValid(item), 'Panel transfer retained its deleted native item')
            self.assertTrue(shiboken6.isValid(row))
            self.assertTrue(panel.isAncestorOf(row))
            self.assertIs(panel.rows[-1], row)
        finally:
            source.deleteLater()
            panel.deleteLater()
            app.processEvents()


class ReusedPlainColumn(unittest.TestCase):
    def test_plain_column_invalidates_each_retained_controls_previous_item(self):
        app = QApplication.instance() or QApplication([])
        source = QWidget()
        layout = QVBoxLayout(source)
        nested = QVBoxLayout()
        layout.addLayout(nested)
        controls = (QLabel('Synthetic retained caption'), QLabel('Synthetic retained note'))
        for control in controls:
            nested.addWidget(control)
        items = [nested.itemAt(index) for index in range(nested.count())]
        column = None
        try:
            column = grouped_design_pages._plain_column(*controls)
            for control, item in zip(controls, items):
                self.assertEqual(nested.indexOf(control), -1)
                self.assertFalse(shiboken6.isValid(item), 'Plain column retained a deleted native item')
                self.assertTrue(shiboken6.isValid(control))
                self.assertIs(control.parentWidget(), column)
        finally:
            source.deleteLater()
            if column is not None:
                column.deleteLater()
            app.processEvents()


class RealAdapterTransfers(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    dispose = fixture.QtPortPages.dispose

    def setUp(self):
        self.transfers = []
        original_parent = QWidget.setParent
        original_take = grouped_input_pages.InputPage._take
        original_detach = widgets.detach_widget
        original_panel_add = grouped_settings.SectionPanel.add
        original_well_add = grouped_settings.ChildWell.add
        original_plain_column = grouped_design_pages._plain_column
        watched = {'grouped_input_pages', 'grouped_design_pages', 'grouped_crossing_pages'}

        def record(control, call, operation):
            layout, item = layout_slot(control)
            description = dict(operation=operation, widget=type(control).__name__,
                               parent=type(control.parentWidget()).__name__,
                               layout=type(layout).__name__ if layout is not None else None)
            result = call()
            if item is not None:
                description['item_invalidated'] = not shiboken6.isValid(item)
                self.transfers.append(description)
            return result

        def set_parent(control, *args):
            caller = sys._getframe(1)
            module = caller.f_globals.get('__name__')
            if module not in watched:
                return original_parent(control, *args)
            operation = module + ':' + caller.f_code.co_name + ':' + str(caller.f_lineno)
            return record(control, lambda: original_parent(control, *args), operation)

        def take(page, control):
            return record(control, lambda: original_take(page, control), 'grouped_input_pages:_take')

        def detach(control):
            caller = sys._getframe(1)
            module = caller.f_globals.get('__name__')
            if module not in watched:
                return original_detach(control)
            operation = module + ':detach_widget:' + str(caller.f_lineno)
            return record(control, lambda: original_detach(control), operation)

        def panel_add(panel, row):
            caller = sys._getframe(1)
            operation = 'SectionPanel.add:' + caller.f_globals.get('__name__', '')
            return record(row, lambda: original_panel_add(panel, row), operation)

        def well_add(well, row):
            caller = sys._getframe(1)
            operation = 'ChildWell.add:' + caller.f_globals.get('__name__', '')
            return record(row, lambda: original_well_add(well, row), operation)

        def plain_column(*controls):
            previous = [(control, *layout_slot(control)) for control in controls]
            result = original_plain_column(*controls)
            for control, layout, item in previous:
                if item is not None:
                    self.transfers.append(dict(operation='grouped_design_pages:_plain_column',
                        widget=type(control).__name__, layout=type(layout).__name__,
                        item_invalidated=not shiboken6.isValid(item)))
            return result

        self.enterContext(mock.patch.object(QWidget, 'setParent', set_parent))
        self.enterContext(mock.patch.object(grouped_input_pages.InputPage, '_take', take))
        self.enterContext(mock.patch.object(widgets, 'detach_widget', detach))
        self.enterContext(mock.patch.object(grouped_settings.SectionPanel, 'add', panel_add))
        self.enterContext(mock.patch.object(grouped_settings.ChildWell, 'add', well_add))
        self.enterContext(mock.patch.object(grouped_design_pages, '_plain_column', plain_column))
        fixture.QtPortPages.setUp(self)

    def test_real_adapter_reparents_invalidate_each_previous_item(self):
        print(json.dumps(dict(transfers=self.transfers)), flush=True)
        self.assertTrue(self.transfers, 'No real adapter transfer was observed')
        self.assertTrue(any(row['operation'] == 'grouped_input_pages:_take' for row in self.transfers))
        for module in ('grouped_input_pages', 'grouped_design_pages', 'grouped_crossing_pages'):
            self.assertTrue(any(row['operation'].startswith(module + ':') for row in self.transfers), module)
        self.assertTrue(any(row['operation'].startswith('SectionPanel.add:') for row in self.transfers),
                        'No live SectionPanel row reuse was observed')
        self.assertTrue(any(row['operation'] == 'grouped_design_pages:_plain_column'
                            for row in self.transfers), 'No live Design column transfer was observed')
        failures = [row for row in self.transfers if not row['item_invalidated']]
        self.assertEqual(failures, [], json.dumps(failures, indent=2))


if __name__ == '__main__':
    unittest.main()
