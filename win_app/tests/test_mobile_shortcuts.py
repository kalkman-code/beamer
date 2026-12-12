"""Exercise mobile shortcuts with offscreen Qt."""
import os
import sys
import unittest
from copy import deepcopy
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

from core import desktop_shortcuts_wire as wire
from mobile_page import ICON_PATHS, MobilePage, ShortcutDialog
import theme


def shortcut(name='Copy', key='c', icon='copy'):
    return wire.new_shortcut(name, icon, {'key': key, 'modifiers': ['primary']})


class MobileShortcutsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def setUp(self):
        self.errors = []
        hook = mock.patch.object(sys, 'excepthook', lambda *error: self.errors.append(error))
        hook.start()
        self.addCleanup(hook.stop)
        self.paired = True
        self.doc = {'revision': 2, 'shortcuts': [shortcut(), shortcut('Paste', 'v', 'paste')]}
        self.saves = []
        self.page = MobilePage(
            has_paired=lambda: self.paired, mobile_shortcuts=lambda: deepcopy(self.doc),
            update_mobile_shortcuts=self.save)

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertEqual(self.errors, [], 'Qt callbacks must not hide Python exceptions')

    def save(self, items):
        self.saves.append(deepcopy(items))
        self.doc = wire.saved(self.doc, items)
        return deepcopy(self.doc)

    def rows(self):
        return [self.page.shortcut_rows.itemAt(i).widget() for i in range(self.page.shortcut_rows.count())]

    def action(self, row, name):
        return self.rows()[row].findChild(QPushButton, f'shortcut_{name}')

    def test_list_preserves_order_and_displays_names_and_chords(self):
        self.assertEqual([row.findChild(QLabel, 'shortcut_row_name').text() for row in self.rows()],
                         ['Copy', 'Paste'])
        self.assertEqual([row.findChild(QLabel, 'shortcut_row_chord').text() for row in self.rows()],
                         ['Ctrl+C', 'Ctrl+V'])
        self.assertFalse(self.action(0, 'up').isEnabled())
        self.assertFalse(self.action(1, 'down').isEnabled())
        self.assertTrue(self.page.shortcuts_empty.isHidden())
        self.assertEqual(self.page.shortcuts_module.property('vernier'), 'module')

    def test_add_uses_editor_and_saves_through_callback(self):
        def edit(dialog):
            dialog.name.setText('Terminal')
            dialog.icon_buttons['terminal'].click()
            dialog.modifiers['ctrl'].click()
            dialog.named_key.setCurrentIndex(dialog.named_key.findData('f24'))
            self.assertTrue(dialog.save_button.isEnabled())
            dialog.save_button.click()
            return dialog.result()

        with mock.patch.object(ShortcutDialog, 'exec', edit):
            self.page.add_shortcut_button.click()
        added = self.doc['shortcuts'][-1]
        self.assertEqual((added['name'], added['icon'], added['chord']),
                         ('Terminal', 'terminal', {'key': 'f24', 'modifiers': ['ctrl']}))
        self.assertEqual(self.doc['revision'], 3)
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(self.saves[-1], self.doc['shortcuts'])

    def test_edit_keeps_id_and_position(self):
        original = deepcopy(self.doc['shortcuts'])

        def edit(dialog):
            self.assertEqual(dialog.name.text(), 'Copy')
            self.assertEqual(dialog.key.text(), 'c')
            self.assertTrue(dialog.modifiers['primary'].isChecked())
            dialog.name.setText('Cut')
            dialog.key.setText('x')
            dialog.icon_buttons['cut'].click()
            dialog.save_button.click()
            return dialog.result()

        with mock.patch.object(ShortcutDialog, 'exec', edit):
            self.action(0, 'edit').click()
        changed = self.doc['shortcuts'][0]
        self.assertEqual(changed['id'], original[0]['id'])
        self.assertEqual((changed['name'], changed['icon'], changed['chord']['key']), ('Cut', 'cut', 'x'))
        self.assertEqual(self.doc['shortcuts'][1], original[1])
        self.assertEqual(self.rows()[0].findChild(QLabel, 'shortcut_row_name').text(), 'Cut')

    def test_delete_and_empty_state(self):
        self.action(0, 'delete').click()
        self.assertEqual([item['name'] for item in self.doc['shortcuts']], ['Paste'])
        self.action(0, 'delete').click()
        self.assertEqual(self.doc['shortcuts'], [])
        self.assertEqual(self.rows(), [])
        self.assertFalse(self.page.shortcuts_empty.isHidden())

    def test_up_and_down_publish_the_new_order(self):
        original = deepcopy(self.doc['shortcuts'])
        self.action(0, 'down').click()
        self.assertEqual(self.doc['shortcuts'], original[::-1])
        self.action(1, 'up').click()
        self.assertEqual(self.doc['shortcuts'], original)
        self.assertEqual(len(self.saves), 2)
        self.page._move_shortcut(original[0]['id'], -1)
        self.page._move_shortcut(original[-1]['id'], 1)
        self.assertEqual(len(self.saves), 2)

    def test_pairing_gate_blocks_all_mutations_and_dialogs(self):
        self.paired = False
        self.page.refresh()
        self.assertFalse(self.page.shortcuts_module.isEnabled())
        ident = self.doc['shortcuts'][0]['id']
        with mock.patch.object(ShortcutDialog, 'exec') as editor:
            self.page._add_shortcut()
            self.page._edit_shortcut(ident)
            self.page._delete_shortcut(ident)
            self.page._move_shortcut(ident, 1)
        editor.assert_not_called()
        self.assertEqual(self.saves, [])
        self.paired = True
        self.page.refresh()
        self.assertTrue(self.page.shortcuts_module.isEnabled())

    def test_limit_disables_add_and_reenables_after_delete(self):
        self.doc = {'revision': 3, 'shortcuts': [shortcut(f'Key {i}') for i in range(wire.MAX_SHORTCUTS)]}
        self.page.refresh()
        self.assertFalse(self.page.add_shortcut_button.isEnabled())
        self.assertFalse(self.page.shortcuts_limit.isHidden())
        with mock.patch.object(ShortcutDialog, 'exec') as editor:
            self.page._add_shortcut()
        editor.assert_not_called()
        self.action(0, 'delete').click()
        self.assertTrue(self.page.add_shortcut_button.isEnabled())
        self.assertTrue(self.page.shortcuts_limit.isHidden())

    def test_cancel_and_save_failure_leave_list_intact(self):
        previous = deepcopy(self.doc)
        with mock.patch.object(ShortcutDialog, 'exec', return_value=QDialog.DialogCode.Rejected):
            self.page.add_shortcut_button.click()
            self.action(0, 'edit').click()
        self.assertEqual(self.saves, [])
        with mock.patch.object(self.page, '_update_mobile_shortcuts', side_effect=OSError('Disk full')):
            self.action(0, 'delete').click()
        self.assertEqual(self.doc, previous)
        self.assertEqual(len(self.rows()), 2)
        self.assertIn('Disk full', self.page.shortcuts_error.text())
        self.action(0, 'delete').click()
        self.assertEqual(self.page.shortcuts_error.text(), '')

    def test_editor_symbols_modifiers_keys_and_inline_validation(self):
        dialog = ShortcutDialog(parent=self.page)
        self.assertFalse(dialog.save_button.isEnabled())
        self.assertEqual(dialog.heading.text(), 'Add shortcut')
        self.assertEqual([dialog.modifier_layout.columnStretch(column) for column in range(3)], [1, 1, 1])
        primary = dialog.modifiers['primary']
        self.assertGreaterEqual(primary.minimumWidth(),
                                primary.fontMetrics().horizontalAdvance(primary.text()) + 32)
        self.assertEqual(set(dialog.icon_buttons), set(ICON_PATHS))
        self.assertEqual(len(dialog.icon_buttons), 16)
        for control in dialog.icon_buttons.values():
            self.assertTrue(control.isCheckable())
            self.assertTrue(control.accessibleName())
            self.assertFalse(control.icon().isNull())
        self.assertEqual(set(dialog.modifiers), set(wire.MODIFIERS))
        self.assertEqual([dialog.named_key.itemData(i) for i in range(1, dialog.named_key.count())],
                         list(wire.NAMED_KEYS))
        dialog.name.setText('a' * 60)
        self.assertEqual(len(dialog.name.text()), wire.MAX_NAME)
        dialog.name.setText('Copy')
        dialog.key.setText('C')
        self.assertFalse(dialog.save_button.isEnabled())
        self.assertEqual(dialog.error.text(), 'Shortcut key must be lower case')
        dialog.key.setText('c')
        self.assertTrue(dialog.save_button.isEnabled())
        for modifier in dialog.modifiers.values():
            modifier.click()
        self.assertEqual(dialog.value['chord']['modifiers'], list(wire.MODIFIERS))
        dialog.named_key.setCurrentIndex(dialog.named_key.findData('enter'))
        self.assertEqual(dialog.key.text(), '')
        self.assertEqual(dialog.value['chord']['key'], 'enter')
        dialog.key.setText('x')
        self.assertIsNone(dialog.named_key.currentData())
        self.assertEqual(dialog.value['chord']['key'], 'x')
        dialog.key.clear()
        self.assertFalse(dialog.save_button.isEnabled())
        self.assertTrue(dialog.error.text())
        dialog.accept()
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)


if __name__ == '__main__':
    unittest.main()
