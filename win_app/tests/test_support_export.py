"""Support export checks for Windows or headless Linux."""

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(1, str(Path(__file__).resolve().parents[2]))

from PySide6.QtWidgets import QApplication

from core import alpha as core_alpha
from core import diagnostics as core_diagnostics
from core.diagnostics import DiagnosticBuffer
import support_export


class SupportExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        buffer = DiagnosticBuffer()
        buffer.record(code="connection_transition", feature="connection", to_state="connected")
        self.snapshot = buffer.export(platform="windows" if sys.platform == "win32" else "linux",
                                      app_version="1.5.0-rc.1", include_diagnostics=True)
        self.dialog = support_export.SupportExportDialog(self.snapshot)

    def tearDown(self):
        self.dialog.close()
        self.dialog.deleteLater()
        self.app.processEvents()

    def payload(self):
        return json.loads(self.dialog.preview.toPlainText())

    def test_preview_defaults_off_and_removes_attachment_on_toggle(self):
        self.assertFalse(self.dialog.include.isChecked())
        self.assertTrue(self.dialog.preview.isHidden())
        self.assertEqual(self.dialog.summary.text(), "Diagnostics: not included")
        self.dialog.show_json.click()
        self.assertFalse(self.dialog.preview.isHidden())
        self.assertTrue(self.dialog.preview.isReadOnly())
        self.assertNotIn("diagnostics", self.payload())
        self.snapshot["diagnostics"]["events"].clear()
        self.dialog.include.click()
        self.assertEqual(len(self.payload()["diagnostics"]["events"]), 1)
        self.assertEqual(self.dialog.summary.text(), "Connection events: 1")
        self.dialog.include.click()
        self.assertNotIn("diagnostics", self.payload())
        self.dialog.reject()

    def test_manual_save_exact_native_path_with_spaces_and_unicode(self):
        with tempfile.TemporaryDirectory() as folder:
            for filename in ("safe report café.json", "report without suffix"):
                path = Path(folder) / filename
                path.write_text("old contents", encoding="utf-8")
                with patch.object(support_export.QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                    self.dialog.save()
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), self.payload())
                self.assertIn("Nothing has been sent", self.dialog.status.text())
                self.assertFalse(Path(str(path) + ".json").exists())
            self.dialog.include.click()
            path = Path(folder) / "with diagnostics.json"
            with patch.object(support_export.QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                self.dialog.save()
            self.assertIn("diagnostics", json.loads(path.read_text(encoding="utf-8")))

    def test_cancel_does_not_write(self):
        with patch.object(support_export.QFileDialog, "getSaveFileName", return_value=("", "")), \
                patch.object(support_export, "QSaveFile") as output:
            self.dialog.save()
            output.assert_not_called()

    def test_save_failure_is_fixed_text_and_can_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "missing folder" / "private path.json"
            with patch.object(support_export.QFileDialog, "getSaveFileName", return_value=(str(target), "")):
                self.dialog.save()
            self.assertIn("Choose another location", self.dialog.status.text())
            self.assertNotIn("private", self.dialog.status.text())
            self.assertFalse(target.exists())

    def test_write_and_commit_failure_preserve_the_destination(self):
        for failure in ("write", "commit"):
            with self.subTest(failure=failure), \
                    patch.object(support_export.QFileDialog, "getSaveFileName", return_value=("unused.json", "")), \
                    patch.object(support_export, "QSaveFile") as output:
                output.return_value.open.return_value = True
                output.return_value.write.return_value = -1 if failure == "write" else len(self.dialog.preview.toPlainText().encode("utf-8"))
                output.return_value.commit.return_value = False
                self.dialog.save()
                self.assertIn("Could not save", self.dialog.status.text())
                if failure == "write":
                    output.return_value.cancelWriting.assert_called_once()
                    output.return_value.commit.assert_not_called()

    def test_app_opens_frozen_report_while_disconnected_without_tray_duplicate(self):
        import app_config
        import kvm_bridge_win

        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "settings.json"
            settings = app_config.load_settings(config)
            settings["check_updates"] = False
            app_config.write_settings(config, settings)
            if sys.platform == "win32":
                self.enterContext(patch("file_drag_win.NativeFileDrag", return_value=Mock(
                    handing_off=False, native_running=threading.Event())))
            window = kvm_bridge_win.WindowsApplication(config)
            try:
                import gc
                gc.collect()
                # PySide 6.11 on macOS deletes a submenu's C++ QMenu when the temporary wrapper of
                # its menu action is released, so the action list lives as long as the menus.
                tray_actions = window.tray_menu.actions()
                support_menus = [action.menu() for action in tray_actions
                                 if action.text() == kvm_bridge_win.tr("Support")]
                self.assertEqual(len(support_menus), 1)
                self.assertIsNotNone(support_menus[0])
                self.assertNotIn(core_alpha.titled("Save support report…"),
                              [action.text() for action in support_menus[0].actions()])
                window.support_export_button.click()
                dialog = window.findChild(support_export.SupportExportDialog)
                self.assertIsNotNone(dialog)
                self.assertFalse(dialog.include.isChecked())
                payload = json.loads(dialog.preview.toPlainText())
                self.assertNotIn("diagnostics", payload)
                version = kvm_bridge_win.VERSION
                self.assertEqual(payload["producer"]["app_version"],
                                 version if core_diagnostics._APP_VERSION.fullmatch(version) else None)
                self.assertEqual(payload["producer"]["wire_version"], 6)
                self.assertEqual(payload["producer"]["last_connection_outcome"], "never_attempted")
                dialog.include.click()
                self.assertEqual(json.loads(dialog.preview.toPlainText())["diagnostics"]["events"], [])
                dialog.resize(420, 420)
                self.app.processEvents()
                self.assertEqual(dialog.preview.horizontalScrollBar().maximum(), 0)
                dialog.reject()
            finally:
                window.quit()
                window.server.stop()
                window.tray.hide()
                window.deleteLater()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
