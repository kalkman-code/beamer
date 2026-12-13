import os
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

import app_config
from clipboard_view import ClipboardPrivacy


class ClipboardPrivacyViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.current = app_config.default_config()
        self.state = {"state": "idle", "done": 0, "total": 0, "detail": ""}
        self.changes = []
        self.reject = False

        def save(**changes):
            if self.reject:
                raise app_config.ConfigError("The setting could not be saved")
            self.changes.append(changes)

        self.controller = SimpleNamespace(clipboard_status=lambda: self.state, set_clipboard_settings=save)
        self.view = ClipboardPrivacy(self.controller, self.current)
        self.addCleanup(self.view.deleteLater)

    def test_switches_save_immediately_and_roll_back_when_save_fails(self):
        self.view.send.setChecked(False)
        self.assertEqual(self.changes[-1], {"send_enabled": False})
        self.assertFalse(self.current.clipboard_send_enabled)
        self.reject = True
        self.view.send.setChecked(True)
        self.assertFalse(self.view.send.isChecked())
        self.assertIn("could not be saved", self.view.feedback.text())

    def test_exclusions_are_editable_and_split_into_apps(self):
        self.view.exclusions.setText("Private App, org.example.Editor")
        self.view.save_exclusions()
        self.assertEqual(self.changes[-1], {"excluded_apps": ["Private App", "org.example.Editor"]})
        self.assertLessEqual(self.view.exclusions.sizeHint().height(), self.view.exclusions.fontMetrics().lineSpacing() * 2)

    def test_failed_save_replaces_stale_success_without_hiding_transfer_details(self):
        self.state['detail'] = 'Clipboard settings saved.'
        self.view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.view.resize(640, self.view.sizeHint().height())
        self.view.show()
        self.app.processEvents()
        QTest.mouseClick(self.view.send, Qt.MouseButton.LeftButton)
        self.assertIn('Clipboard settings saved.', self.view.status.text())
        self.reject = True
        QTest.mouseClick(self.view.send, Qt.MouseButton.LeftButton)
        self.assertFalse(self.view.send.isChecked())
        self.assertIn('could not be saved', self.view.feedback.text())
        self.assertNotIn('Clipboard settings saved.', self.view.status.text())
        self.view.refresh()
        self.assertNotIn('Clipboard settings saved.', self.view.status.text())
        self.state.update(state='receiving', direction='receive', detail='Synthetic transfer detail')
        self.view.refresh()
        self.assertIn('Synthetic transfer detail', self.view.status.text())
        self.state.update(state='idle', detail='Clipboard settings saved.')
        self.reject = False
        QTest.mouseClick(self.view.send, Qt.MouseButton.LeftButton)
        self.assertEqual(self.view.feedback.text(), '')
        self.assertIn('Clipboard settings saved.', self.view.status.text())

    def test_exclusions_stay_in_one_line_without_changing_mandatory_defaults(self):
        self.view.exclusions.setText(", ".join(self.current.clipboard_excluded_apps))
        self.assertLessEqual(self.view.exclusions.sizeHint().height(), self.view.exclusions.fontMetrics().lineSpacing() * 2)
        self.assertTrue(self.current.clipboard_excluded_apps)

    def test_saved_exclusions_start_at_the_first_name(self):
        self.assertEqual(self.view.exclusions.cursorPosition(), 0)

    def test_exclusions_use_available_wide_row_width(self):
        self.view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.view.resize(1840, 600)
        self.view.show()
        self.app.processEvents()
        field = self.view.exclusions
        row = self.view.exclusions_row
        left = field.mapTo(row, field.rect().topLeft()).x()
        right = field.mapTo(row, field.rect().topRight()).x()
        self.assertGreater(field.width(), row.width() * 0.8)
        self.assertEqual(right, row.contentsRect().right(), (left, right, row.width()))

    def test_exclusions_stay_in_one_line_after_the_field_width_changes(self):
        height = self.view.exclusions.sizeHint().height()
        self.view.resize(180, 400)
        self.view.exclusions.setText("Private application name, Another long application name")
        self.assertEqual(self.view.exclusions.sizeHint().height(), height)

    def test_transfer_progress_and_blocked_status_are_clear(self):
        self.state.update(state="receiving", direction="receive", done=512, total=1024)
        self.view.refresh()
        self.assertEqual(self.view.progress.value(), 500)
        self.assertFalse(self.view.progress.isHidden())
        self.assertIn("Receiving clipboard", self.view.status.text())
        self.state.update(state="blocked", detail="Password manager content is excluded")
        self.view.refresh()
        self.assertTrue(self.view.progress.isHidden())
        self.assertIn("Clipboard blocked", self.view.status.text())
        self.assertIn(self.state["detail"], self.view.status.text())

    def test_controls_fit_a_narrow_settings_column_without_horizontal_scroll(self):
        self.view.exclusions.setText("Very long application identifier, " * 30)
        self.state.update(state="receiving", direction="receive", done=512, total=1024)
        self.view.refresh()
        for width in (360, 640):
            self.view.resize(width, self.view.sizeHint().height())
            self.view.layout().activate()
            for widget in self.view.findChildren(QWidget):
                if widget.layout() is not None:
                    widget.layout().activate()
            for control in (self.view.send, self.view.receive, self.view.exclusions, self.view.status, self.view.progress):
                point = control.mapTo(self.view, control.rect().topRight())
                self.assertLessEqual(point.x(), width)

    def test_grouped_option_row_fills_width_for_exclusions_field(self):
        import grouped_remaining_pages
        from grouped_settings import OptionRow

        grouped_remaining_pages._convert_rows(self.view, nested=True)
        self.view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.view.resize(640, 500)
        self.view.show()
        self.app.processEvents()
        field = self.view.exclusions
        row = next(r for r in self.view.findChildren(OptionRow) if r.control is field)
        self.assertGreater(field.width(), row.width() * 0.85)
        self.assertIs(row.title.parentWidget(), field.parentWidget())
        self.assertEqual(field.toolTip(), f"Excluded clipboard apps: {field.text()}")
        field.setText("Private App, org.example.Editor")
        self.assertEqual(field.toolTip(), "Excluded clipboard apps: Private App, org.example.Editor")
        field.clear()
        self.assertEqual(field.toolTip(), "")


if __name__ == "__main__":
    unittest.main()
