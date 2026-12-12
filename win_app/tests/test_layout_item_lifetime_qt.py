"""Detached Qt layout items have independent native ownership."""
import os
import gc
import json
from pathlib import Path
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel, QLayout,
                               QLayoutItem, QPushButton, QSlider, QVBoxLayout, QWidget)
from shiboken6 import getAllValidWrappers, isValid
from shiboken6 import delete

import app_config
import kvm_bridge_win
import test_pages_win as pages_fixture
import widgets
from crossing_ledger import _Flow
from group_controls import ActionBar


def drain():
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


class LayoutItemLifetimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def owner(self):
        parent = QWidget()
        self.addCleanup(drain)
        self.addCleanup(parent.deleteLater)
        return parent

    def test_widget_and_spacer_items_are_deleted_without_deleting_widgets(self):
        parent = self.owner()
        layout = QVBoxLayout(parent)
        child = QWidget(parent)
        layout.addWidget(child)
        layout.addStretch()
        first, second = layout.itemAt(0), layout.itemAt(1)
        self.assertIs(widgets.take_widget(layout), child)
        self.assertFalse(isValid(first))
        self.assertTrue(isValid(child))
        self.assertIsNone(widgets.take_widget(layout))
        self.assertFalse(isValid(second))
        self.assertEqual(layout.count(), 0)
        self.assertIsNone(widgets.take_widget(layout))

    def test_replaced_item_is_deleted_without_deleting_either_widget(self):
        parent = self.owner()
        layout = QVBoxLayout(parent)
        previous, replacement = QWidget(parent), QWidget(parent)
        layout.addWidget(previous)
        item = layout.replaceWidget(previous, replacement)
        widgets.delete_layout_item(item)
        self.assertFalse(isValid(item))
        self.assertTrue(isValid(previous))
        self.assertTrue(isValid(replacement))
        self.assertIs(layout.itemAt(0).widget(), replacement)
        widgets.delete_layout_item(None)

    def test_value_pill_invalidates_removed_item_before_its_old_owner_dies(self):
        parent = QWidget()
        layout = QHBoxLayout(parent)
        control = QPushButton('Synthetic control')
        control.setFixedHeight(24)
        layout.addWidget(control)
        item = layout.itemAt(0)
        pill = widgets.SettingValuePill(control)
        immediate = isValid(item)
        transferred = layout.count() == 0 and control.parentWidget() is pill
        parent.deleteLater()
        pill.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertTrue(transferred)
        self.assertFalse(isValid(parent))
        self.assertFalse(isValid(pill))
        self.assertFalse(isValid(control))
        self.assertFalse(isValid(item))
        self.assertFalse(immediate, 'Implicit transfer kept a deleted native item binding valid')

    def test_inline_slider_invalidates_both_removed_native_items_immediately(self):
        import feature_ledger
        control = QSlider(Qt.Orientation.Horizontal)
        control.setProperty('balanced_setting_rows', False)
        state = lambda: '50'
        capability = feature_ledger.Capability(
            'future', 'Synthetic setting', control, state, 'This computer',
            'Synthetic setting description', 'app', state)
        row = feature_ledger._InlineCapabilityRow(capability, control)
        previous = row.control_well
        layout = previous.layout()
        self.assertEqual(layout.count(), 2)
        items = tuple(layout.itemAt(index) for index in range(layout.count()))
        row.setProperty('balanced_setting_rows', True)
        row.row_height(500)
        immediate = tuple(isValid(item) for item in items)
        transferred = (layout.count() == 0 and control.parentWidget() is row.control_well
                       and row.value.parentWidget() is row.control_well)
        row.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertTrue(transferred)
        self.assertFalse(isValid(previous))
        self.assertFalse(isValid(control))
        self.assertFalse(isValid(row))
        self.assertTrue(all(not isValid(item) for item in items))
        self.assertEqual(immediate, (False, False),
                         'Control and value transfers must invalidate their deleted native items')

    def test_desktop_compaction_invalidates_its_two_removed_native_items(self):
        from unittest.mock import patch
        from machines_win import PeerRow
        from shiboken6 import ownedByPython

        row = PeerRow('synthetic-peer', *(lambda *_: None for _ in range(5)))
        side = row._name_line.parentWidget()
        layout = side.layout()
        self.assertIsInstance(side, widgets.SideBySide)
        self.assertEqual(layout.count(), 2)
        items = tuple(layout.itemAt(index) for index in range(2))
        self.assertIs(items[0].widget(), row._name_line)
        self.assertIs(items[1].widget(), row.rename_button)
        self.assertTrue(all(isValid(item) and not ownedByPython(item) for item in items))

        class CompactionBoundary(Exception):
            pass

        add_widget = QVBoxLayout.addWidget
        holders = []

        def stop_after_name_line(destination, control, *args, **kwargs):
            if control is row._name_line:
                holder = destination.parentWidget()
                add_widget(destination, control, *args, **kwargs)
                holders.append(holder)
                raise CompactionBoundary()
            return add_widget(destination, control, *args, **kwargs)

        try:
            with patch.object(QVBoxLayout, 'addWidget', stop_after_name_line):
                try:
                    row._compact_computer()
                except CompactionBoundary:
                    immediate = tuple(isValid(item) for item in items)
                else:
                    self.fail('The actual name-line transfer boundary was not reached')
            old_count = layout.count()
            renamed = row.rename_button.parentWidget() is row._name_line
            moved = row._name_line.parentWidget() is holders[0]
        finally:
            row.deleteLater()
            for holder in holders:
                holder.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(old_count, 0)
        self.assertTrue(renamed and moved)
        self.assertFalse(isValid(row))
        self.assertFalse(isValid(side))
        self.assertFalse(isValid(layout))
        self.assertTrue(all(not isValid(holder) for holder in holders))
        self.assertTrue(all(not isValid(item) for item in items))
        self.assertEqual(immediate, (False, False),
                         'Desktop compaction kept deleted native-item bindings valid')

    def test_balanced_rows_retire_native_items_and_keep_the_selected_value(self):
        from list_rows import balance_switches
        parent = self.owner()
        layout = QVBoxLayout(parent)
        label, combo = QLabel('Synthetic choice', parent), QComboBox(parent)
        label.setBuddy(combo)
        combo.addItems(['First', 'Second'])
        combo.setCurrentIndex(1)
        layout.addWidget(label)
        layout.addWidget(combo)
        parent.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        parent.show()
        self.app.processEvents()
        original = [layout.itemAt(index) for index in range(layout.count())]
        balance_switches(parent)
        self.assertIsNot(combo.parentWidget(), parent)
        self.assertTrue(all(not isValid(item) for item in original))
        self.assertTrue(isValid(combo))
        self.assertEqual(combo.currentText(), 'Second')
        self.assertTrue(parent.isAncestorOf(combo))

    def test_nested_layout_rejection_preserves_its_existing_owner(self):
        parent = self.owner()
        outer, nested = QVBoxLayout(parent), QHBoxLayout()
        nested.addWidget(QWidget(parent))
        outer.addLayout(nested)
        with self.assertRaises((TypeError, ValueError)):
            widgets.take_widget(outer)
        self.assertEqual(outer.count(), 1)
        self.assertTrue(isValid(nested))

    def test_control_transfer_preserves_nested_layout_and_frees_leaf_items(self):
        parent = self.owner()
        outer, nested = QVBoxLayout(parent), QHBoxLayout()
        child, inner_child = QWidget(parent), QWidget(parent)
        outer.addWidget(child)
        outer.addStretch()
        nested.addWidget(inner_child)
        outer.addLayout(nested)
        old_widget, old_spacer = outer.itemAt(0), outer.itemAt(1)
        controls = kvm_bridge_win.WindowsApplication._take_layout_controls(outer)
        for control in controls:
            self.addCleanup(control.deleteLater)
        self.assertEqual(outer.count(), 0)
        self.assertFalse(isValid(old_widget))
        self.assertFalse(isValid(old_spacer))
        self.assertIs(controls[0], child)
        self.assertTrue(isValid(child))
        self.assertTrue(isValid(nested))
        self.assertIs(controls[1].layout(), nested)
        self.assertIs(nested.itemAt(0).widget(), inner_child)

    def test_custom_layout_parent_destruction_deletes_its_items(self):
        for layout_type in (_Flow, ActionBar):
            with self.subTest(layout=layout_type.__name__):
                parent = QWidget()
                layout = layout_type(parent)
                layout.addWidget(QWidget(parent))
                item = layout.itemAt(0)
                delete(parent)
                self.assertFalse(isValid(item))
                self.assertEqual(layout.count(), 0)

    def test_transferred_nested_layout_items_invalidate_with_the_new_owner(self):
        parent = self.owner()
        outer, nested = QVBoxLayout(parent), QHBoxLayout()
        child = QWidget(parent)
        nested.addWidget(child)
        nested.addStretch()
        outer.addLayout(nested)
        nested.setDirection(QHBoxLayout.Direction.RightToLeft)
        nested.setContentsMargins(3, 5, 7, 11)
        nested.setSpacing(13)
        leaf_items = [nested.itemAt(index) for index in range(nested.count())]
        controls = kvm_bridge_win.WindowsApplication._take_layout_controls(outer)
        self.assertEqual(len(controls), 1)
        holder = controls[0]
        self.assertIs(holder.layout(), nested)
        self.assertEqual(nested.direction(), QHBoxLayout.Direction.RightToLeft)
        self.assertEqual(nested.getContentsMargins(), (3, 5, 7, 11))
        self.assertEqual(nested.spacing(), 13)
        self.assertEqual(nested.count(), 2)
        self.assertIs(nested.itemAt(0).widget(), child)
        self.assertIsNotNone(nested.itemAt(1).spacerItem())
        self.assertTrue(all(isValid(item) for item in leaf_items))
        delete(holder)
        self.assertFalse(isValid(nested))
        self.assertFalse(isValid(child))
        self.assertTrue(all(not isValid(item) for item in leaf_items))

    def test_deferred_nested_layout_destruction_leaves_no_registered_leaf_wrappers(self):
        self._assert_deferred_transfer_retires_leaf_wrappers(
            kvm_bridge_win.WindowsApplication._take_layout_controls)

    def test_crossing_transfer_deferred_destruction_retires_leaf_wrappers(self):
        from grouped_crossing_pages import _take_contents
        self._assert_deferred_transfer_retires_leaf_wrappers(_take_contents)

    def test_design_transfer_deferred_destruction_retires_leaf_wrappers(self):
        from grouped_design_pages import _stash_layout
        legacy = self.owner()

        def transfer(layout):
            _stash_layout(layout, legacy)
            return legacy.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)

        self._assert_deferred_transfer_retires_leaf_wrappers(transfer)

    def test_support_grouped_transfer_deferred_destruction_retires_leaf_wrappers(self):
        from support_page import SupportPage

        def registered_leaves():
            return {id(item) for item in getAllValidWrappers()
                    if isinstance(item, QLayoutItem) and not isinstance(item, QLayout)}

        baseline = registered_leaves()
        page = SupportPage(lambda: None, self.owner())
        page.grouped()
        page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(isValid(page))
        self.assertEqual(registered_leaves() - baseline, set())

    def _assert_deferred_transfer_retires_leaf_wrappers(self, transfer):
        def registered_leaves():
            return {id(item) for item in getAllValidWrappers()
                    if isinstance(item, QLayoutItem) and not isinstance(item, QLayout)}

        baseline = registered_leaves()
        parent = self.owner()
        outer, nested = QVBoxLayout(parent), QHBoxLayout()
        nested.addWidget(QLabel('Synthetic first'))
        nested.addWidget(QLabel('Synthetic second'))
        nested.addStretch()
        outer.addLayout(nested)
        controls = transfer(outer)
        self.assertEqual(len(controls), 1)
        self.assertIs(controls[0].layout(), nested)
        controls[0].deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(isValid(nested))
        # Only inspect Python identity and type after native destruction.
        self.assertEqual(registered_leaves() - baseline, set())

    def test_custom_layout_transfer_survives_old_parent_destruction(self):
        for layout_type in (_Flow, ActionBar):
            with self.subTest(layout=layout_type.__name__):
                source = QWidget()
                layout = layout_type(source)
                child = QWidget(source)
                layout.addWidget(child)
                item = layout.takeAt(0)
                destination = self.owner()
                destination_layout = QVBoxLayout(destination)
                child.setParent(destination)
                destination_layout.addItem(item)
                delete(source)
                self.assertTrue(isValid(item))
                self.assertTrue(isValid(child))
                self.assertIs(destination_layout.itemAt(0), item)

    def test_custom_layout_manual_widget_removal_does_not_double_delete_items(self):
        for layout_type in (_Flow, ActionBar):
            with self.subTest(layout=layout_type.__name__):
                parent = QWidget()
                layout = layout_type(parent)
                child = QWidget(parent)
                layout.addWidget(child)
                delete(child)
                self.assertEqual(layout.count(), 0)
                delete(parent)

    def test_flow_reordering_keeps_the_destruction_cleanup_list(self):
        parent = QWidget()
        layout = _Flow(parent)
        children = [QWidget(parent), QWidget(parent)]
        for child in children:
            layout.addWidget(child)
        items = layout._items
        saved = list(items)
        layout.order(children[::-1])
        self.assertIs(layout._items, items)
        delete(parent)
        self.assertEqual(items, [])
        self.assertTrue(all(not isValid(item) for item in saved))


class CrossingLayoutLifetimeTests(unittest.TestCase):
    def test_repeated_peer_row_rebuilds_release_all_old_native_items(self):
        fixture = pages_fixture.CrossingPageTest()
        try:
            fixture.setUp()
            page = fixture.page
            settings = app_config.load_settings(fixture.path)
            rebuilds = int(os.environ.get("LINUXLEAK_LAYOUT_REBUILDS", "8"))
            self.assertGreater(rebuilds, 0)
            for iteration in range(rebuilds):
                old = [page.crossing_computer_rows.itemAt(index)
                       for index in range(page.crossing_computer_rows.count())]
                page._refresh_crossing_computers(settings, settings["peers"])
                drain()
                self.assertTrue(old)
                self.assertTrue(all(not isValid(item) for item in old))
                if (iteration + 1) % 64 == 0:
                    gc.collect()
                    print(json.dumps({"row_rebuilds": iteration + 1,
                                      "widgets": len(QApplication.allWidgets()),
                                      "layout_items": page.crossing_computer_rows.count()}), flush=True)
        finally:
            fixture.doCleanups()
            drain()


if __name__ == "__main__":
    unittest.main()
