"""Retained help and disclosure content invalidate their former native layout items."""

import json
import unittest

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QVBoxLayout, QWidget
import shiboken6

import app_settings
import feature_details
import grouped_remaining_pages
import grouped_settings
import theme
import widgets


def slot(widget):
    parent = widget.parentWidget()
    for layout in parent.findChildren(widgets.QLayout):
        index = layout.indexOf(widget)
        if index >= 0:
            return layout, layout.itemAt(index)
    raise AssertionError('Retained widget has no previous layout item')


class RemainingTransferItems(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def tearDown(self):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_property_help_keeps_identity_and_invalidates_old_item(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        control = QLineEdit('Synthetic property value')
        legacy = app_settings.PropertyRow('Synthetic property', control, 'Synthetic retained help')
        layout.addWidget(legacy)
        former_row_item = layout.itemAt(0)
        help_label = legacy.help
        former_layout, former_item = slot(help_label)
        try:
            grouped_remaining_pages._convert_rows(root)
            row = layout.itemAt(0).widget()
            self.assertIsInstance(row, grouped_settings.OptionRow)
            self.assertIs(row.help, help_label)
            self.assertTrue(row.isAncestorOf(help_label))
            self.assertTrue(row.isAncestorOf(control))
            self.assertFalse(shiboken6.isValid(former_row_item), 'Removed property row retained its former item')
            self.assertEqual(former_layout.indexOf(help_label), -1)
            self.assertFalse(shiboken6.isValid(former_item), 'Property help retained its former native item')
            self.assertTrue(shiboken6.isValid(help_label))
        finally:
            root.deleteLater()

    def test_form_notes_keep_identity_and_invalidate_old_items(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        notes = (QLabel('First retained note'), QLabel('Second retained note'))
        control = QLineEdit('Synthetic form value')
        legacy = widgets.FormRow(QLabel('Synthetic form'), control, notes)
        layout.addWidget(legacy)
        former = [slot(note) for note in notes]
        try:
            grouped_remaining_pages._convert_rows(root)
            row = layout.itemAt(0).widget()
            self.assertIsInstance(row, grouped_settings.OptionRow)
            self.assertTrue(row.isAncestorOf(control))
            observations = []
            for note, (former_layout, former_item) in zip(notes, former):
                self.assertTrue(row.isAncestorOf(note))
                self.assertEqual(former_layout.indexOf(note), -1)
                self.assertTrue(shiboken6.isValid(note))
                observations.append(shiboken6.isValid(former_item))
            self.assertEqual(observations, [False, False], 'Form notes retained their former native items')
        finally:
            root.deleteLater()

    def test_detail_shape_changes_invalidate_content_items_in_both_directions(self):
        view, body = feature_details.details('Synthetic retained detail')
        first, second = QLineEdit('First control'), QLineEdit('Second control')
        body.addWidget(first)
        body.addWidget(second)
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        view.resize(400, 300)
        view.show()
        self.app.processEvents()
        feature_details._Details.reconcile(view)
        home = view.content_home.parentWidget()
        self.assertIs(view.content.parentWidget(), home)
        observations = []
        try:
            for single in (True, False):
                former_layout, former_item = slot(view.content)
                second.setVisible(not single)
                feature_details._Details.reconcile(view)
                self.assertIs(view.content.parentWidget(), view if single else home)
                self.assertEqual(former_layout.indexOf(view.content), -1)
                self.assertTrue(shiboken6.isValid(view.content))
                self.assertTrue(view.content.isAncestorOf(first))
                self.assertTrue(view.content.isAncestorOf(second))
                observations.append(dict(single=single, old_item_valid=shiboken6.isValid(former_item)))
            print(json.dumps(dict(detail_transfers=observations)), flush=True)
            self.assertTrue(all(not item['old_item_valid'] for item in observations), observations)
        finally:
            view.deleteLater()

    def test_fold_notes_explicit_removal_already_invalidates_the_note_item(self):
        module = widgets.Module('Synthetic notes')
        note = widgets.label('Synthetic long explanation for the retained option. ' * 20,
                             'note', wrap=True)
        module.body.addWidget(note)
        former_layout, former_item = slot(note)
        text = note.text()
        try:
            feature_details.fold_notes(module)
            folded = module.findChildren(feature_details._Details)
            self.assertEqual(len(folded), 1)
            self.assertTrue(folded[0].content.isAncestorOf(note))
            self.assertEqual(note.text(), text)
            self.assertEqual(former_layout.indexOf(note), -1)
            self.assertFalse(shiboken6.isValid(former_item), 'Explicit note removal retained its former item')
            self.assertTrue(shiboken6.isValid(note))
        finally:
            module.deleteLater()
