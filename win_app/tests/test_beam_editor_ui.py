"""Qt Beam editor guardrails. Run only in the native Windows test environment."""

import json
from contextlib import nullcontext
from types import SimpleNamespace
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

from PySide6.QtCore import Qt, QCoreApplication, QEvent, QTimer
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QMessageBox

import beam_page
from beam_page import BeamSettingsPage
from core import beam_flow
from core.beam_editor import FlowEditor
from core.beam_store import BeamStore
import theme


OWNER = "AQEBAQEBAQEBAQEBAQEBAQ"
PEER = "AgICAgICAgICAgICAgICAg"


class BeamEditorUiTests(unittest.TestCase):
    def test_existing_sets_do_not_silently_choose_a_local_gesture_scope(self):
        class Runtime:
            local_set_id = ''
            def stop_all(self): pass
        runtime = Runtime()
        page = BeamSettingsPage(self.store, runtime=runtime, capture_available=False,
            capture_reason='Capture unavailable', preferences={}, on_preferences=lambda _: True)
        self.addCleanup(page.close)
        self.assertEqual(runtime.local_set_id, '')
        self.assertEqual(page.sets.currentData(), '')

    def test_selected_local_set_scopes_runtime_and_cancels_pending_work(self):
        class Runtime:
            local_set_id = None
            def __init__(self): self.stops = 0
            def stop_all(self): self.stops += 1
        runtime = Runtime()
        page = BeamSettingsPage(self.store, runtime=runtime, capture_available=False,
            capture_reason='Capture unavailable', preferences={}, on_preferences=lambda _: True)
        self.addCleanup(page.close)
        self.assertEqual(runtime.local_set_id, '')
        page.sets.setCurrentIndex(page.sets.findData(self.first_set))
        self.assertEqual(runtime.local_set_id, self.first_set)
        before = runtime.stops
        page.sets.setCurrentIndex(page.sets.findData(self.second_set))
        self.assertEqual(runtime.local_set_id, self.second_set)
        self.assertEqual(runtime.stops, before + 1)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def setUp(self):
        for target in ("BeamSettingsPage._confirm_destructive", "QMessageBox.question", "QMessageBox.warning", "QMessageBox.information",
                       "QMessageBox.critical", "QDialog.exec"):
            patcher = mock.patch(f"beam_page.{target}", side_effect=self.unexpected_dialog)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.store = BeamStore(Path(self.temp.name) / "beam.json", OWNER)
        self.first_set = str(uuid.uuid4())
        self.second_set = str(uuid.uuid4())
        self.store.create_set(self.first_set, "First")
        self.store.create_set(self.second_set, "Second", private=True)
        self.page = BeamSettingsPage(
            self.store, capture_available=False, capture_reason="Capture unavailable",
            preferences={}, on_preferences=lambda _changes: True,
        )
        self.page.sets.setCurrentIndex(self.page.sets.findData(self.first_set))

    def tearDown(self):
        self.page.close()
        self.temp.cleanup()

    @staticmethod
    def unexpected_dialog(*args, **kwargs):
        raise AssertionError(f"Unexpected modal dialog: {args[1:]!r} {kwargs!r}")

    @staticmethod
    def action(name="Action"):
        return {"version": 1, "name": name,
                "steps": [{"kind": "beamer", "action": "show_action_list"}]}

    def assert_transients_released(self, invoke, widget_type=QDialog):
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        before = len(self.page.findChildren(widget_type))
        for _ in range(3):
            invoke()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertEqual(len(self.page.findChildren(widget_type)), before)

    def test_editor_menu_and_step_and_audit_dialogs_release_children(self):
        self.page._new_action()
        self.page._insert_step("beamer")
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: [menu.close() for menu in self.page.findChildren(QMenu)])
        def dismiss_menu():
            timer.start(0)
            try:
                self.page._add_step_menu()
            finally:
                timer.stop()
        self.assert_transients_released(dismiss_menu, QMenu)
        for result in (QDialog.DialogCode.Rejected, QDialog.DialogCode.Accepted):
            with mock.patch.object(QDialog, "exec", return_value=result) as execute:
                self.assert_transients_released(self.page._edit_step)
                self.assertEqual(execute.call_count, 3)
        self.page.runtime = SimpleNamespace(audit_snapshot=lambda: [])
        with mock.patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Rejected) as execute:
            self.assert_transients_released(self.page._show_audit)
            self.assertEqual(execute.call_count, 3)

    def test_cancelled_import_and_both_export_stages_release_dialogs(self):
        action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(self.first_set, action_id, "circle", self.action(),
            base_revision=0, base_collection_revision=self.store.collection_revision)
        self.store.approve_draft(draft_id)
        self.page.refresh()
        self.page.actions.setCurrentRow(0)
        source = Path(self.temp.name) / "flow.beamerflow"
        source.write_bytes(beam_flow.export_flow(self.action(), licence="CC0-1.0"))
        with mock.patch.object(beam_page.QFileDialog, "getOpenFileName", return_value=(str(source), "")), \
                mock.patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Rejected) as execute:
            self.assert_transients_released(self.page._import_flow)
            self.assert_transients_released(self.page._export_flow)
            self.assertEqual(execute.call_count, 6)
        def reject_review(dialog):
            licence = dialog.findChild(beam_page.QLineEdit, "flow-licence")
            if licence is not None:
                licence.setText("CC0-1.0")
                return QDialog.DialogCode.Accepted
            return QDialog.DialogCode.Rejected
        with mock.patch.object(QDialog, "exec", new=reject_review), \
                mock.patch.object(beam_page.QFileDialog, "getSaveFileName") as save:
            self.assert_transients_released(self.page._export_flow)
            save.assert_not_called()

    def test_cancelled_draft_and_grants_review_release_dialogs(self):
        self.page.runtime = SimpleNamespace(authority_review=nullcontext, physical_serial=lambda: 0,
            local_approval=lambda serial: serial == 0, local_set_id=self.first_set, stop_all=lambda: None)
        self.store.reconcile_paired([PEER])
        draft_id = self.store.local_put(self.first_set, str(uuid.uuid4()), "circle", self.action(),
            base_revision=0, base_collection_revision=self.store.collection_revision)
        self.page.refresh()
        row = next(index for index in range(self.page.drafts.count())
                   if self.page.drafts.item(index).data(Qt.ItemDataRole.UserRole) == draft_id)
        self.page.drafts.setCurrentRow(row)
        with mock.patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Rejected) as execute:
            self.assert_transients_released(self.page._approve_selected_draft)
            self.assert_transients_released(self.page._manage_peer_grants)
            self.assertEqual(execute.call_count, 6)
        self.assertEqual(self.store.get_draft(draft_id)["status"], "pending")

    def test_close_and_replacing_editor_confirm_dirty_changes(self):
        self.page._new_action()
        self.page.name.setText("Unsaved")
        with mock.patch("beam_page.BeamSettingsPage._confirm_destructive", return_value=False):
            self.assertFalse(self.page._close_editor())
        self.assertEqual(self.page.name.text(), "Unsaved")
        with mock.patch("beam_page.BeamSettingsPage._confirm_destructive", return_value=True):
            self.page._new_action()
        self.assertEqual(self.page.name.text(), "New action")
        self.assertIsNotNone(self.page.editor)

    def test_cancel_capture_is_only_shown_for_an_armed_capture(self):
        class Owner:
            _beam_capture = type("Capture", (), {"active": False})()

            def cancel(self):
                pass

        owner = Owner()
        page = BeamSettingsPage(
            self.store, capture_available=True, capture_reason="",
            preferences={}, on_preferences=lambda _changes: True, on_cancel_capture=owner.cancel,
        )
        self.assertTrue(page.cancel_capture.isHidden())
        owner._beam_capture.active = True
        page.set_feedback("Studio: Beam armed. Draw, then release; Cancel stops capture.")
        self.assertFalse(page.cancel_capture.isHidden())
        owner._beam_capture.active = False
        page.set_feedback("Beam cancelled. No action ran.")
        self.assertTrue(page.cancel_capture.isHidden())
        page.deleteLater()

    def test_cancel_capture_is_polled_only_while_armed_and_shown(self):
        class Owner:
            _beam_capture = type("Capture", (), {"active": False})()

            def cancel(self):
                pass

        owner = Owner()
        page = BeamSettingsPage(
            self.store, capture_available=True, capture_reason="",
            preferences={}, on_preferences=lambda _changes: True, on_cancel_capture=owner.cancel,
        )
        self.addCleanup(page.deleteLater)
        page.show()
        self.assertFalse(page._capture_timer.isActive())
        # Arming alone, with no feedback message, shows the button and starts the poll.
        owner._beam_capture.active = True
        page.capture_armed()
        self.assertFalse(page.cancel_capture.isHidden())
        self.assertTrue(page._capture_timer.isActive())
        page.hide()
        self.assertFalse(page._capture_timer.isActive())
        page.show()
        self.assertTrue(page._capture_timer.isActive())
        owner._beam_capture.active = False
        QTest.qWait(250)
        self.assertTrue(page.cancel_capture.isHidden())
        self.assertFalse(page._capture_timer.isActive())
        # A page armed while hidden picks the capture up when it is shown.
        page.hide()
        owner._beam_capture.active = True
        page.capture_armed()
        self.assertFalse(page._capture_timer.isActive())
        page.show()
        self.assertFalse(page.cancel_capture.isHidden())
        self.assertTrue(page._capture_timer.isActive())

    def test_changing_set_can_be_cancelled_without_losing_editor_state(self):
        self.page._new_action()
        self.page.name.setText("Unsaved")
        with mock.patch("beam_page.BeamSettingsPage._confirm_destructive", return_value=False):
            self.page.sets.setCurrentIndex(self.page.sets.findData(self.second_set))
        self.assertEqual(self.page.sets.currentData(), self.first_set)
        self.assertEqual(self.page.name.text(), "Unsaved")
        self.assertIsNotNone(self.page.editor)

    def test_deleting_the_action_being_edited_closes_its_editor(self):
        action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(self.first_set, action_id, "circle", self.action("Gone"),
                                        base_revision=0, base_collection_revision=self.store.collection_revision)
        self.store.approve_draft(draft_id)
        self.page.refresh()
        self.page.actions.setCurrentRow(0)
        self.page._edit_selected()
        self.assertIsNotNone(self.page.editor)
        record = self.store.owner_snapshot()["actions"][0]
        self.store.delete_local(self.first_set, action_id, base_revision=record["revision"],
                                base_collection_revision=self.store.collection_revision)
        self.page.refresh()
        self.assertIsNone(self.page.editor)

    def test_approving_the_draft_being_edited_closes_its_editor(self):
        draft_id = self.store.local_put(self.first_set, str(uuid.uuid4()), "circle", self.action("Draft"),
                                        base_revision=0, base_collection_revision=self.store.collection_revision)
        self.page.refresh()
        self.page.drafts.setCurrentRow(0)
        self.page._edit_selected_draft()
        self.assertIsNotNone(self.page.editor)
        self.store.approve_draft(draft_id)
        self.page.refresh()
        self.assertIsNone(self.page.editor)

    def test_unrelated_refresh_keeps_a_new_action_editor(self):
        self.page._open_editor(FlowEditor(), None, 0, set_id=self.first_set, bindings={})
        self.page.refresh()
        self.assertIsNotNone(self.page.editor)

    def test_store_error_is_not_called_an_invalid_step(self):
        titles = []
        with mock.patch("beam_page.QMessageBox.warning", side_effect=lambda *a, **k: titles.append(a[2])):
            self.page._show_store_error(ValueError("collection changed"))
            self.page._show_editor_error(ValueError("bad"))
        self.assertNotIn("invalid", titles[0])
        self.assertIn("collection changed", titles[0])
        self.assertIn("This step is invalid", titles[1])

    def test_save_uses_the_set_captured_when_editor_opened(self):
        action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(
            self.first_set, action_id, "circle", self.action("Original"),
            base_revision=0, base_collection_revision=self.store.collection_revision,
        )
        self.store.approve_draft(draft_id)
        self.page.refresh()
        self.page.actions.setCurrentRow(0)
        self.page._edit_selected()
        self.page._building = True
        self.page.sets.setCurrentIndex(self.page.sets.findData(self.second_set))
        self.page._building = False
        self.page.name.setText("Revised")
        self.page._save_draft()
        draft = self.store.owner_snapshot()["drafts"][-1]
        self.assertEqual(draft["set_id"], self.first_set)
        self.assertEqual(draft["action_id"], action_id)

    def test_local_draft_edit_replaces_the_same_disabled_draft(self):
        action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(
            self.first_set, action_id, "circle", self.action("Before"),
            base_revision=0, base_collection_revision=self.store.collection_revision,
        )
        self.page.refresh()
        row = next(index for index in range(self.page.drafts.count())
                   if self.page.drafts.item(index).data(Qt.ItemDataRole.UserRole) == draft_id)
        self.page.drafts.setCurrentRow(row)
        self.page._edit_selected_draft()
        self.page.name.setText("After")
        self.page._save_draft()
        drafts = self.store.owner_snapshot()["drafts"]
        self.assertEqual(len(drafts), 1)
        self.assertEqual(drafts[0]["draft_id"], draft_id)
        self.assertEqual(drafts[0]["action"]["name"], "After")
        self.assertFalse(drafts[0]["enabled"])

    def test_remote_draft_reopen_keeps_remote_and_saves_a_separate_local_draft(self):
        self.store.pair_peer(PEER)
        self.store.set_peer_grants(PEER, self.first_set, read=False, run=False, edit=True)
        action_id = str(uuid.uuid4())
        request = {
            "set_id": self.first_set, "action_id": action_id,
            "base_revision": 0, "base_collection_revision": self.store.collection_revision,
            "shape": "circle", "action": self.action("Remote proposal"),
        }
        result = self.store.remote_put(PEER, str(uuid.uuid4()), request)
        remote_id = result["draft_id"]
        self.page.refresh()
        row = next(index for index in range(self.page.drafts.count())
                   if self.page.drafts.item(index).data(Qt.ItemDataRole.UserRole) == remote_id)
        self.page.drafts.setCurrentRow(row)
        self.page._edit_selected_draft()
        self.page.name.setText("Local revision")
        self.page._save_draft()
        drafts = self.store.owner_snapshot()["drafts"]
        by_id = {item["draft_id"]: item for item in drafts}
        self.assertEqual(by_id[remote_id]["source"], "remote")
        self.assertEqual(by_id[remote_id]["action"]["name"], "Remote proposal")
        self.assertEqual(sum(item["source"] == "local" for item in drafts), 1)

    def test_draft_needs_explicit_review_before_it_is_enabled(self):
        self.page.runtime = SimpleNamespace(authority_review=nullcontext, physical_serial=lambda: 0,
            local_approval=lambda serial: serial == 0, local_set_id=self.first_set, stop_all=lambda: None)
        action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(
            self.first_set, action_id, "circle", self.action(),
            base_revision=0, base_collection_revision=self.store.collection_revision,
        )
        self.page.refresh()
        row = next(index for index in range(self.page.drafts.count())
                   if self.page.drafts.item(index).data(Qt.ItemDataRole.UserRole) == draft_id)
        self.page.drafts.setCurrentRow(row)
        self.assertNotIn("draft_id", self.store.get_draft(draft_id))
        with mock.patch("beam_page.QDialog.exec", return_value=QDialog.DialogCode.Rejected):
            self.page._approve_selected_draft()
        self.assertIsNone(self.store.get_action(self.first_set, action_id))
        with mock.patch("beam_page.QDialog.exec", return_value=QDialog.DialogCode.Accepted):
            with mock.patch("beam_page.QMessageBox.warning"):
                self.page._approve_selected_draft()
        self.assertTrue(self.store.get_action(self.first_set, action_id)["enabled"])

    def test_replacing_draft_during_consent_never_enables_the_replacement(self):
        self.page.runtime = SimpleNamespace(authority_review=nullcontext, physical_serial=lambda: 0,
            local_approval=lambda serial: serial == 0, local_set_id=self.first_set, stop_all=lambda: None)
        action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(
            self.first_set, action_id, "circle", self.action("Before consent"),
            base_revision=0, base_collection_revision=self.store.collection_revision,
        )
        original = self.store.get_draft(draft_id)
        self.page.refresh()
        row = next(index for index in range(self.page.drafts.count())
                   if self.page.drafts.item(index).data(Qt.ItemDataRole.UserRole) == draft_id)
        self.page.drafts.setCurrentRow(row)
        replacement = self.action("Changed during consent")

        def replace_while_dialog_is_open():
            self.store.replace_local_draft(draft_id, original, "circle", replacement)
            return QDialog.DialogCode.Accepted

        with mock.patch("beam_page.QDialog.exec", side_effect=replace_while_dialog_is_open):
            with mock.patch("beam_page.QMessageBox.warning"):
                self.page._approve_selected_draft()

        self.assertIsNone(self.store.get_action(self.first_set, action_id))
        current = self.store.get_draft(draft_id)
        self.assertEqual(replacement, current["action"])
        self.assertFalse(current["enabled"])

    def test_run_requires_preview_of_the_exact_current_reviewed_action(self):
        class FakeRuntime:
            def __init__(self):
                self.calls = []
                self.stopped = False
                self.local_set_id = None
            def invoke_local(self, set_id, action_id, *, expected_review=None, complete=None, context=None, anchor=None):
                self.calls.append((set_id, action_id, expected_review))
                return "accepted"
            def stop_all(self):
                self.stopped = True
                return True

        runtime = FakeRuntime()
        self.page.runtime = runtime
        self.page.stop_button.setEnabled(True)
        action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(
            self.first_set, action_id, "circle", self.action(),
            base_revision=0, base_collection_revision=self.store.collection_revision,
        )
        self.store.approve_draft(draft_id)
        self.page.refresh()
        self.page.actions.setCurrentRow(0)
        self.page._edit_selected()
        self.page._preview()
        self.assertTrue(self.page.run_button.isEnabled())
        self.page._run_reviewed()
        self.assertEqual((self.first_set, action_id), runtime.calls[0][:2])
        self.assertEqual({'set_id': self.first_set, 'action_id': action_id, 'revision': 1,
                          'content_hash': self.store.get_action(self.first_set, action_id)['content_hash'],
                          'collection_revision': self.store.collection_revision}, runtime.calls[0][2])
        self.page._stop_all()
        self.assertTrue(runtime.stopped)
        self.store.local_put(
            self.first_set, action_id, "circle", self.action("Changed"),
            base_revision=1, base_collection_revision=self.store.collection_revision,
        )
        self.page._run_reviewed()
        self.assertEqual(1, len(runtime.calls))

    def test_worker_completion_is_delivered_to_page_through_queued_signal(self):
        class WorkerRuntime:
            local_set_id = None
            def invoke_local(self, _set_id, _action_id, *, expected_review=None, complete=None,
                             context=None, anchor=None):
                worker = threading.Thread(target=lambda: complete(type("Result", (), {"status": "success"})()))
                worker.start()
                worker.join()
                return "accepted"
            def stop_all(self):
                return True

        self.page.runtime = WorkerRuntime()
        action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(
            self.first_set, action_id, "circle", self.action(),
            base_revision=0, base_collection_revision=self.store.collection_revision,
        )
        self.store.approve_draft(draft_id)
        self.page.refresh()
        self.page.actions.setCurrentRow(0)
        self.page._edit_selected()
        self.page._preview()
        completed = QSignalSpy(self.page._runtime_completion.finished)

        self.page._run_reviewed()

        self.assertEqual(1, completed.count())
        self.assertEqual("Run request: accepted.", self.page.run_status.text())
        self.app.processEvents()
        self.assertEqual("Flow finished: success.", self.page.run_status.text())

    def test_flow_import_shows_metadata_and_duplicates_then_adds_disabled_draft(self):
        flow = {"format": "beamer-flow", "version": 1, "name": "Imported flow",
                "creator": "Unverified author", "licence": "Unverified terms", "steps": [
                    {"kind": "if", "condition": {"kind": "machine", "is": "workstation"},
                     "then": [{"kind": "text", "text": "Exact branch text"}],
                     "else": [{"kind": "open_url", "url": "https://example.test/private"}]}]}
        action = {"version": 1, "name": flow["name"], "steps": flow["steps"]}
        action_id = str(uuid.uuid4())
        existing = self.store.local_put(self.first_set, action_id, "circle", action,
            base_revision=0, base_collection_revision=self.store.collection_revision)
        self.store.approve_draft(existing)
        self.page.refresh()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "import.beamerflow"
            source.write_bytes(json.dumps(flow).encode("utf-8"))

            class Picker:
                @staticmethod
                def getOpenFileName(*_args): return str(source), ""
                @staticmethod
                def getSaveFileName(*_args): raise AssertionError("Import must not open a save picker")

            def accept_preview(dialog):
                body = dialog.findChild(beam_page.QPlainTextEdit)
                self.assertIsNotNone(body)
                self.assertIn("Exact branch text", body.toPlainText())
                self.assertIn("https://example.test/private", body.toPlainText())
                self.assertIn("Otherwise", body.toPlainText())
                labels = " ".join(label.text() for label in dialog.findChildren(beam_page.QLabel))
                self.assertIn("Unverified author", labels)
                self.assertIn("Unverified terms", labels)
                self.assertIn(action_id, labels)
                return QDialog.DialogCode.Accepted

            with mock.patch.object(beam_page, "QFileDialog", Picker):
                with mock.patch.object(QDialog, "exec", new=accept_preview):
                    self.page.show()
                    self.app.processEvents()
                    QTest.mouseClick(self.page.import_flow_button, Qt.MouseButton.LeftButton)

        after = self.store.owner_snapshot()
        self.assertEqual(action, self.store.get_action(self.first_set, action_id)["action"])
        self.assertEqual(1, len(after["drafts"]))
        imported = after["drafts"][0]
        self.assertNotEqual(action_id, imported["action_id"])
        self.assertFalse(imported["enabled"])
        self.assertEqual({}, imported["bindings"])
        self.assertEqual("local", imported["source"])

    def test_sensitive_export_requires_exact_review_and_explicit_inclusion(self):
        action = {"version": 1, "name": "Sensitive export", "steps": [
            {"kind": "text", "text": "Exact words leaving this computer"},
            {"kind": "open_url", "url": "https://example.test/private"}]}
        action_id = str(uuid.uuid4())
        draft_id = self.store.local_put(self.first_set, action_id, "circle", action,
            base_revision=0, base_collection_revision=self.store.collection_revision)
        self.store.approve_draft(draft_id)
        self.page.refresh()
        self.page.actions.setCurrentRow(0)

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "shared.beamerflow"

            class Picker:
                save_calls = 0
                @staticmethod
                def getOpenFileName(*_args): raise AssertionError("Export must not open an import picker")
                @staticmethod
                def getSaveFileName(*_args):
                    Picker.save_calls += 1
                    return str(target), ""

            def refuse_sensitive(dialog):
                body = dialog.findChild(beam_page.QPlainTextEdit)
                if body is None:
                    dialog.findChild(beam_page.QLineEdit, "flow-licence").setText("CC0-1.0")
                    return QDialog.DialogCode.Accepted
                self.assertIn("Exact words leaving this computer", body.toPlainText())
                self.assertIn("https://example.test/private", body.toPlainText())
                return QDialog.DialogCode.Accepted

            with mock.patch.object(beam_page, "QFileDialog", Picker):
                with mock.patch.object(QDialog, "exec", new=refuse_sensitive):
                    self.page.show()
                    self.app.processEvents()
                    QTest.mouseClick(self.page.export_flow_button, Qt.MouseButton.LeftButton)
            self.assertEqual(0, Picker.save_calls)
            self.assertFalse(target.exists())

            def include_sensitive(dialog):
                body = dialog.findChild(beam_page.QPlainTextEdit)
                if body is None:
                    for field in dialog.findChildren(beam_page.QLineEdit):
                        if field.objectName() == "flow-creator":
                            field.setText("Local author")
                        elif field.objectName() == "flow-licence":
                            field.setText("CC0-1.0")
                    return QDialog.DialogCode.Accepted
                self.assertIsNotNone(body)
                self.assertIn("Exact words leaving this computer", body.toPlainText())
                self.assertIn("https://example.test/private", body.toPlainText())
                consent = dialog.findChild(beam_page.QCheckBox, "include-sensitive")
                self.assertIsNotNone(consent)
                self.assertFalse(consent.isChecked())
                QTest.mouseClick(consent, Qt.MouseButton.LeftButton)
                return QDialog.DialogCode.Accepted

            with mock.patch.object(beam_page, "QFileDialog", Picker):
                with mock.patch.object(QDialog, "exec", new=include_sensitive):
                    QTest.mouseClick(self.page.export_flow_button, Qt.MouseButton.LeftButton)
            self.assertTrue(target.exists())
            exported = beam_flow.preview_flow(target.read_bytes())
            self.assertEqual(action, exported.action)
            self.assertEqual("Local author", exported.creator)
            self.assertEqual("CC0-1.0", exported.licence)

    def test_local_file_binding_uses_the_native_file_picker(self):
        action = {"version": 1, "name": "Open", "steps": [{"kind": "open_file", "binding": "document"}]}
        self.page._open_editor(FlowEditor(action), None, 0, set_id=self.first_set, bindings={})
        self.page.binding_rows.setCurrentRow(0)
        with tempfile.NamedTemporaryFile(suffix=".pdf") as document:
            expected_identity = str(Path(document.name).resolve(strict=True))
            with mock.patch("beam_page.QFileDialog.getOpenFileName", return_value=(document.name, "")):
                self.page._bind_selected_slot()
        self.assertEqual("file", self.page.bindings["document"]["kind"])
        self.assertEqual(expected_identity, self.page.bindings["document"]["identity"])


if __name__ == "__main__":
    unittest.main()
