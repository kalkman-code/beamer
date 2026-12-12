"""Exercise window interactions through real Qt controllers with isolated synthetic boundaries."""

import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import traceback
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT / "win_app" / "tests"), str(ROOT)]

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import (QApplication, QAbstractButton, QAbstractSpinBox, QComboBox,
    QDialogButtonBox, QDoubleSpinBox, QLabel, QLineEdit, QPlainTextEdit, QSlider, QSpinBox, QTextEdit)

import app_config
import feature_ledger
import kvm_bridge_win as kvm
import pages_win
import theme
from core import feature_flags, group_runtime, pairing, protocol
from core.beam_gestures import CaptureContext, GateEvent
from core.return_edge import Rect
from core.tests.test_beam_native import Backend, action
from core.tests.test_beam_runtime import SET, ACTION
from core.tests.test_group_pairing import ident
from group_controls import GroupControls
from grouped_settings import SectionPanel
from links_rig import B, Rig
from phone_features_fixture import phone_features
from test_desktop_context_ui import phone
from test_settings_layout_acceptance import SyntheticWindow
from beam_capture import BeamCaptureController
import beam_consent_ui as consent_ui
from beam_consent_ui import Prompt

# Grouped Keyboard and mouse headings that differ from their capability titles (grouped_input_pages).
GROUPED_HEADINGS = {
    "input-sources": "Receive keyboard and mouse from separate computers",
    "key-routes": "Media keys go to",
    "pointer-speed": "Pointer speed",
    "fullscreen-hold": "Hold this computer\u2019s edges while an app is full screen",
}


class Window(SyntheticWindow):
    def _send_group(self, peer, message):
        self.network.append((self._config.machine_id, peer, copy.deepcopy(message)))
        return True


class MissingQtBehaviours(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def setUp(self):
        self.enterContext(phone_features())
        self.enterContext(patch("core.audio_service.library_path", return_value=None))
        self.folder = self.enterContext(tempfile.TemporaryDirectory(prefix="qt-missing-"))
        self.windows = []
        self.network = []
        self.seeds = {ident(n): bytes([n]) * 32 for n in (1, 2, 3)}
        self.enterContext(patch.object(kvm.WindowsApplication, "_make_pairing", return_value=None))
        self.enterContext(patch.object(theme, "watch_system", return_value=None))
        self.enterContext(patch.object(group_runtime, "protected_seed", side_effect=lambda key, _: self.seeds[key]))
        self.enterContext(patch.object(kvm, "_NATIVE_PLATFORM", "synthetic"))

    def tearDown(self):
        for window in reversed(self.windows):
            if window.beam_endpoint and window.beam_endpoint.runtime:
                window.beam_endpoint.runtime.close()
            window.hide()
            window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def window(self, number=1):
        directory = Path(self.folder) / str(number)
        directory.mkdir(exist_ok=True)
        path = directory / "settings.json"
        if not path.exists():
            saved = app_config.migrate(None, machine_id=ident(number))
            saved.update(name="Synthetic desktop %s" % number, check_updates=False)
            app_config.write_settings(path, saved)
        window = Window.__new__(Window)
        window.network = self.network
        keyring_setups = []

        def no_native_worker(thread):
            # Linux opens the group keyring off the GUI thread (core/group_runtime.py). Seeds are
            # synthetic here, so that setup runs once the window exists, as the real thread would
            # finish; any other worker is still a failure.
            if thread.name == "Beamer-groups":
                keyring_setups.append(thread)
                return
            raise AssertionError("native worker started")

        with patch.object(threading.Thread, "start", no_native_worker):
            Window.__init__(window, path)
        for thread in keyring_setups:
            thread.run()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        for timer in window.findChildren(kvm.QTimer):
            timer.stop()
        self.windows.append(window)
        return window

    def pump_until(self, predicate, timeout=2):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.002)
        self.assertTrue(predicate(), "synthetic Qt journey did not settle: " +
                        json.dumps(getattr(self, "_journey_trace", [])))

    def audit_controls(self, page, scope):
        kinds = (QAbstractButton, QComboBox, QLineEdit, QSlider, QSpinBox, QDoubleSpinBox,
                 QPlainTextEdit, QTextEdit)
        audited = []
        for control in page.findChildren(kvm.QWidget):
            if not isinstance(control, kinds) or not control.isVisibleTo(page) or not control.isEnabled():
                continue
            if isinstance(control, QLineEdit) and isinstance(control.parentWidget(), (QAbstractSpinBox, QComboBox)):
                continue
            accessible = QAccessible.queryAccessibleInterface(control)
            self.assertIsNotNone(accessible)
            name = accessible.text(QAccessible.Text.Name)
            self.assertTrue(name, "%s has an unnamed %s (%s)" %
                            (scope, type(control).__name__, control.objectName()))
            self.assertNotEqual(accessible.role(), QAccessible.Role.NoRole,
                                "%s has a control with no accessible role" % scope)
            audited.append((type(control).__name__, name))
        return audited

    def test_accessibility_journey_visits_every_current_page_and_feature(self):
        window = self.window()
        for key, _title, purpose in pages_win.PAGES:
            with self.subTest(page=key):
                window._select_page(key)
                page = window.stack.currentWidget()
                self.assertIs(page, window.stack.widget(window._page_indexes[key]))
                self.assertEqual(bool(purpose), key != "audio")
                interface = QAccessible.queryAccessibleInterface(window.page_choice)
                self.assertEqual(window.page_choice.accessibleName(), "Settings page")
                self.assertEqual(interface.role(), QAccessible.Role.ComboBox)
                self.assertIn(interface.text(QAccessible.Text.Name),
                              ("Settings page", window.page_choice.currentText()))
                self.assertEqual(window.page_choice.currentData(), key)
                self.assertIn(window.page_choice.currentText(), [title for _, title, _ in pages_win.PAGES])
                self.assertTrue(self.audit_controls(page, key), "page has no audited controls")
        window._select_page("features")
        ledger = window.features_page
        for item, capability in ledger._records:
            with self.subTest(feature=capability.key):
                ledger.select(capability.key)
                ledger.refresh_states()
                if hasattr(ledger, "register"):
                    self.assertIn(capability.title, item.data(0, Qt.ItemDataRole.AccessibleTextRole))
                    self.assertIn(capability.description, item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole))
                    self.assertIn(str(capability.state()), item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole))
                else:
                    # Grouped Keyboard and mouse (f05af31a1) has no register item to carry row
                    # text: the record root is the mounted row, read through its named controls.
                    self.assertIs(capability.controls, item)
                    self.assertTrue(ledger.isAncestorOf(item))
                    if feature_ledger.is_available(item):
                        self.assertTrue(item.isVisibleTo(ledger))
                        # The register item's accessible text promise, kept in Grouped terms: the
                        # row's heading reaches assistive technology as the row's name, a visible
                        # label, a switch's name (Grouped moves switch text there) or the title of
                        # the section it opens. Some Grouped headings differ from the capability
                        # title by design (GROUPED_HEADINGS).
                        heading = GROUPED_HEADINGS.get(capability.key, capability.title)
                        names = [item.accessibleName()]
                        names += [label.text() for label in item.findChildren(QLabel) if label.isVisibleTo(ledger)]
                        names += [control.accessibleName() for control in feature_ledger.row_controls(item)]
                        section = item.parentWidget()
                        while section is not None and not isinstance(section, SectionPanel):
                            section = section.parentWidget()
                        if section is not None:
                            names.append(section.title.text())
                        self.assertTrue(any(heading in name for name in names), (capability.key, heading, names))
                        self.assertTrue(self.audit_controls(item, capability.key) or
                                        not feature_ledger.row_controls(item), capability.key)
                self.audit_controls(capability.controls, capability.key)

    def test_screen_added_attaches_geometry_listener_and_removed_reconciles(self):
        window = self.window()
        screen = self.app.primaryScreen()
        screen.geometryChanged.disconnect(window._displays_changed)
        topology = {"added": Rect(0, 0, 1600, 900)}
        def refresh():
            window._own_display_map = dict(topology)
        with patch.object(window, "_refresh_own_displays", side_effect=refresh):
            self.app.screenAdded.emit(screen)
            settings = app_config.load_settings(window.config_path)
            self.assertEqual(settings["layout"][ident(1)]["displays"]["added"]["w"], 1600)
            topology["added"] = Rect(0, 0, 2560, 1440)
            screen.geometryChanged.emit(screen.geometry())
            settings = app_config.load_settings(window.config_path)
            self.assertEqual(settings["layout"][ident(1)]["displays"]["added"]["w"], 2560)
            topology.clear()
            topology["remaining"] = Rect(0, 0, 1920, 1080)
            self.app.screenRemoved.emit(screen)
            settings = app_config.load_settings(window.config_path)
            self.assertEqual(set(settings["layout"][ident(1)]["displays"]), {"remaining"})

    def test_corner_stationary_time_never_substitutes_for_diagonal_pressure(self):
        rig = Rig(cursor=(0, 0), zones=[dict(peer=protocol.id_text(B), kind="corner",
                                           corner="top_left", edge="left")])
        for now in (0, 1, 10, 600):
            with patch("sender.time.monotonic", return_value=now):
                rig.push(1, 0, 0)
        self.assertFalse(rig.sender.redirecting)
        self.assertEqual(rig.sent(B, "focus"), [])
        rig.push(4, -20, -20)
        self.assertTrue(rig.sender.redirecting)
        self.assertEqual(rig.sent(B, "focus")[0]["data"]["edge"], "right")

    def test_linux_desktop_context_is_explicitly_unsupported(self):
        with patch.object(kvm, "OWN_PLATFORM", "linux"), patch.object(kvm, "_NATIVE_PLATFORM", "linux"):
            window = self.window()
            self.assertIsNone(window.desktop_context)
            caps = window._identity()["caps"]
            self.assertNotIn("desktop_context_v1", caps)
            window._select_page("computers")
            row = kvm.machines_win.PeerRow("synthetic-token", lambda *_: None,
                lambda *_: None, lambda *_: None, lambda *_: None, lambda *_: None)
            self.addCleanup(row.deleteLater)
            row.refresh(phone(), "Synthetic phone", SimpleNamespace(tone="off", word="Waiting", detail=""), "")
            self.assertIn("unavailable", row.context_status.text())
            self.assertTrue(all(not control.isEnabled() for control in row.context_switches.values()))

    def test_linux_file_drag_has_no_native_adapter_or_published_capability(self):
        with patch.object(kvm, "OWN_PLATFORM", "linux"), patch.object(kvm, "_NATIVE_PLATFORM", "linux"):
            window = self.window()
            self.assertIsNone(window.file_drag)
            self.assertIsNone(window.server._callbacks.get("file_drag"))
            self.assertNotIn("file_drag_v1", window._identity()["caps"])
            self.assertIn("files_v1", window._identity()["caps"])

    def pair(self, left, right, serial):
        for one, other in ((left, right), (right, left)):
            saved = app_config.load_settings(one.config_path)
            descriptor = other.groups.service.identity
            saved["peers"] = [p for p in saved["peers"] if p["id"] != descriptor["id"]]
            saved["peers"].append(dict(descriptor, token=protocol.id_text(bytes([serial]) * 32),
                                       send=True, allow_drive=True))
            app_config.write_settings(one.config_path, saved)
            one._refresh_settings_from_disk()
        left.groups.on_link(right._config.machine_id)
        right.groups.on_link(left._config.machine_id)
        self.drain()

    def drain(self):
        by_id = {window._config.machine_id: window for window in self.windows}
        for _ in range(1000):
            if not self.network:
                return
            source, target, message = self.network.pop(0)
            by_id[target].groups.handle(source, message)
        self.fail("synthetic group network did not settle")

    def test_qt_group_restore_survives_settings_loss_and_app_restart(self):
        owner, target, member = [self.window(n) for n in (1, 2, 3)]
        self.assertTrue(all(window.groups.enabled for window in (owner, target, member)))
        for other in (target, member):
            self.pair(owner, other, 20 + len(self.network) + int(other._config.machine_id == ident(3)))
        controls = owner.machines.groups
        controls.name.setText("Synthetic durable desk")
        controls.create.click()
        gid = owner.groups.view()["groups"][0]["id"]
        for other in (target, member):
            owner.groups.call("offer_group", gid, other._config.machine_id)
            self.drain()
            other.groups.call("approve", other.groups.view()["pending"][0]["id"])
            self.drain()
        owner.groups.call("introduce", gid, ident(3), ident(2), forward=True, reverse=False)
        self.drain()
        for other in (member, target):
            other.groups.call("approve", next(p["id"] for p in other.groups.view()["pending"] if p["kind"] == "intro"))
            self.drain()
        before = next(p for p in member.book.peers() if p["id"] == ident(2))
        self.assertTrue(before["send"])
        self.assertFalse(before["allow_drive"])
        old_token = before["token"]
        self.windows.remove(member)
        if member.beam_endpoint and member.beam_endpoint.runtime:
            member.beam_endpoint.runtime.close()
        member.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        lost = app_config.migrate(None, machine_id=ident(4))
        lost.update(name="Synthetic reinstalled desktop", check_updates=False)
        app_config.write_settings(Path(self.folder) / "3" / "settings.json", lost)
        member = self.window(3)
        self.pair(owner, member, 39)
        controls.refresh(force=True)
        controls.group.setCurrentIndex(controls.group.findData(gid))
        controls.member.setCurrentIndex(controls.member.findData(ident(4)))
        controls.restore.click()
        self.drain()
        restored = next(p for p in member.book.peers() if p["id"] == ident(2))
        reciprocal = next(p for p in target.book.peers() if p["id"] == ident(4))
        self.assertNotEqual(restored["token"], old_token)
        self.assertEqual(restored["token"], reciprocal["token"])
        self.assertTrue(restored["send"])
        self.assertFalse(restored["allow_drive"])
        self.assertFalse(restored["clipboard_send"])
        self.assertFalse(restored["files_send"])
        self.assertFalse(any(p["id"] == ident(3) for p in target.book.peers()))
        self.windows.remove(member)
        if member.beam_endpoint and member.beam_endpoint.runtime:
            member.beam_endpoint.runtime.close()
        member.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        restarted = self.window(3)
        persisted = next(p for p in restarted.book.peers() if p["id"] == ident(2))
        self.assertEqual(restored["token"], persisted["token"])
        self.assertEqual((persisted["send"], persisted["allow_drive"]), (True, False))
        self.assertEqual(restarted.groups.view()["groups"][0]["id"], gid)

    @patch.object(feature_flags, "BEAM_ENABLED", True)
    def test_qt_beam_capture_review_execution_and_escape_cancellation(self):
        window = self.window()
        runtime = window.beam_endpoint.runtime
        backend = Backend()
        runtime.backend_factory = lambda: backend
        store = window.beam_endpoint.store
        peer = ident(2)
        saved = app_config.load_settings(window.config_path)
        saved["peers"] = [pairing.peer_entry(protocol.read_id(peer), "Synthetic sender", "windows", 24820,
            protocol.id_text(bytes([42]) * 32), "192.0.2.2", 1_700_000_000)]
        app_config.write_settings(window.config_path, saved)
        window._refresh_settings_from_disk()
        window.server.peers_changed()
        self.app.processEvents()
        self.assertEqual([entry["id"] for entry in window.book.peers()], [peer])
        self.assertEqual([entry["peer_id"] for entry in store.owner_peer_grants()], [peer])
        store.create_set(SET, "Synthetic actions")
        draft = store.local_put(SET, ACTION, "circle", action({"kind": "key", "key": "b", "app": "editor"}),
            bindings={"editor": {"kind": "app", "identity": "com.example.Editor", "label": "Synthetic editor"}},
            base_revision=0, base_collection_revision=store.collection_revision)
        self.assertEqual(runtime.invoke_local(SET, ACTION), "not_found")
        store.approve_draft(draft)
        record = store.get_action(SET, ACTION)
        store.set_peer_grants(peer, SET, read=True, run=True, run_hashes=[record["content_hash"]])
        trace = self._journey_trace = []
        started = time.monotonic()
        def note(event, **values):
            trace.append(dict(event=event, seconds=round(time.monotonic() - started, 6),
                              thread=threading.get_ident(), **values))

        class TracedPrompt(Prompt):
            def _present(self, record, choose):
                note("present_enter", serial=self.runtime.physical_serial())
                def traced_choose(approved):
                    note("choose_enter", approved=approved)
                    result = choose(approved)
                    note("choose_return", accepted=result)
                    return result
                super()._present(record, traced_choose)
                note("present_return")

            def _dismiss(self, closed):
                note("dismiss_enter")
                def traced_closed():
                    note("closed_ack_enter")
                    result = closed()
                    note("closed_ack_return")
                    return result
                super()._dismiss(traced_closed)
                note("dismiss_return")

        prompt = TracedPrompt(window, SimpleNamespace(WAYLAND=True))
        self.enterContext(patch.object(consent_ui, "sys", SimpleNamespace(platform="synthetic")))
        self.enterContext(patch.object(consent_ui.ctypes, "WinDLL",
            side_effect=AssertionError("native focus API attempted"), create=True))
        prompt.runtime = runtime
        runtime.confirmation = prompt.confirmation
        local_approval = runtime.local_approval
        def traced_approval(after):
            release = runtime._last_physical_release
            note("approval_enter", after=after, serial=runtime.physical_serial(),
                 release_serial=release[0] if release else None,
                 release_age=round(time.monotonic() - release[1], 6) if release else None,
                 held=list(runtime.hardware_held()))
            result = local_approval(after)
            note("approval_return", accepted=result)
            return result
        self.enterContext(patch.object(runtime, "local_approval", side_effect=traced_approval))
        stop_all = runtime.stop_all
        def traced_stop():
            note("stop_all", stack=["%s:%s:%s" % (Path(frame.filename).name, frame.name, frame.lineno)
                                    for frame in traceback.extract_stack(limit=16)])
            return stop_all()
        self.enterContext(patch.object(runtime, "stop_all", side_effect=traced_stop))
        self.addCleanup(lambda: print("MOS_QT_BEAM_TRACE=" + json.dumps(trace)))
        results = []
        self.assertEqual(runtime.invoke_remote(peer, record, {}, lambda: True, results.append), "accepted")
        self.pump_until(lambda: prompt.dialog is not None)
        details = prompt.dialog.findChild(QPlainTextEdit).toPlainText()
        self.assertIn(record["content_hash"], details)
        self.assertIn("Synthetic editor", details)
        self.assertTrue(runtime.input_fenced)
        approve = prompt.dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
        approve.click()
        self.assertEqual(backend.events, [])
        runtime.physical_input("key", "space", True)
        runtime.physical_input("key", "space", False)
        approve.click()
        self.pump_until(lambda: bool(results))
        self.assertEqual(results[0].status, "success", json.dumps(dict(trace=trace,
            result=vars(results[0]), backend_events=backend.events)))
        self.assertEqual(backend.events, [("key", "b", True), ("key", "b", False)])
        self.assertIsNone(prompt.dialog)
        self.assertFalse(runtime.input_fenced)
        results.clear()
        backend.events.clear()
        self.assertEqual(runtime.invoke_remote(peer, record, {}, lambda: True, results.append), "accepted")
        self.pump_until(lambda: prompt.dialog is not None)
        window._beam_physical("key", "escape", True)
        self.pump_until(lambda: bool(results))
        self.assertEqual(results[0].status, "cancelled")
        self.assertEqual(backend.events, [])
        self.assertIsNone(prompt.dialog)
        self.pump_until(lambda: not runtime.input_fenced)
        window._beam_physical("key", "escape", False)
        results.clear()
        self.assertEqual(runtime.invoke_remote(peer, record, {}, lambda: True, results.append), "accepted")
        self.pump_until(lambda: prompt.dialog is not None)
        saved = app_config.load_settings(window.config_path)
        saved["peers"] = []
        app_config.write_settings(window.config_path, saved)
        window._refresh_settings_from_disk()
        window.server.peers_changed()
        self.pump_until(lambda: bool(results))
        self.assertEqual(results[0].status, "cancelled", json.dumps(trace))
        self.assertEqual(backend.events, [])
        self.assertEqual(store.owner_peer_grants(), [])
        self.pump_until(lambda: prompt.dialog is None and not runtime.input_fenced)
        context = CaptureContext(store.owner_id, store.owner_id, 0, store.collection_revision, (50, 60))
        runtime.local_set_id = SET
        self.enterContext(patch.object(window, "_beam_context", return_value=context))
        recognised = []
        def dispatch(result):
            recognised.append(result)
            window._beam_result(result)
        capture = BeamCaptureController("button:back", context=lambda: context,
            input_epoch=runtime.capture_epoch, on_result=dispatch)
        self.addCleanup(capture.close)
        capture.enabled = True
        self.assertTrue(capture.button_event("back", True))
        vectors = json.loads((ROOT / "tools" / "beam_gesture_vectors.json").read_text())
        points = next(row["points"] for row in vectors["positive"] if row["id"] == "circle-template")
        for start, end in zip(points, points[1:]):
            capture.motion(end[0] - start[0], end[1] - start[1])
        self.assertTrue(capture.button_event("back", False))
        self.pump_until(lambda: bool(recognised))
        self.assertEqual((recognised[0].event, recognised[0].shape), (GateEvent.RECOGNISED, "circle"))
        self.pump_until(lambda: backend.events == [("key", "b", True), ("key", "b", False)])
        now = time.monotonic()
        capture.gate.neutral((100, 100), away_from_edge=True, now=now)
        self.assertEqual(capture.gate.complete_rearm(now=now + .151), GateEvent.READY)
        self.assertTrue(capture.button_event("back", True))
        capture.key_event("esc", True)
        self.assertTrue(capture.button_event("back", False))
        self.assertEqual(len(recognised), 1)
        self.assertEqual(backend.events, [("key", "b", True), ("key", "b", False)])


if __name__ == "__main__":
    unittest.main()
