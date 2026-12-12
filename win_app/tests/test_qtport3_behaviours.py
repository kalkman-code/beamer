"""Qt page journeys using synthetic settings, signing seeds and in-memory messages.

Run alone with QT_QPA_PLATFORM=offscreen and a synthetic HOME. No native capture,
input, pairing transport, protected store or installed application is exercised.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT), str(Path(__file__).parent)]

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QAbstractSlider,
                               QApplication, QComboBox, QLineEdit, QSpinBox, QWidget)

import app_config
import kvm_bridge_win as kvm
import theme
import tokens
from core import group_runtime, protocol, support_matrix
from core.beam_gestures import CaptureResult, GateEvent
from core.return_edge import Rect
from core.tests.test_group_pairing import Network
from design_library import Flow
from phone_features_fixture import phone_features
import test_qtport_pages as render_fixture
import test_settings_layout_acceptance as layout_fixture


class QtLibraryFlowTests(unittest.TestCase):
    def setUp(self):
        self.values = dict(glow_style="glow", glow_colour="custom:0:#336699", effect_pace=1.234567,
            effect_size_fraction=.045, effect_length="normal", effect_size="medium",
            shortcut_arrival_style="match", shortcut_colour="match", surprise_style=True,
            frame_rate="quarter")
        self.locked, self.fail_commit = False, False
        self.library = Mock(current=None)
        self.library.active.return_value = None
        self.library.set_active.side_effect = lambda value: setattr(self.library, "current", copy.deepcopy(value))

        def commit(values):
            if self.fail_commit:
                return False
            self.values.update(values)
            return True

        with patch("design_library.presets.Library", return_value=self.library):
            self.flow = Flow("synthetic-unused", lambda: dict(self.values), commit,
                lambda: self.locked, lambda _colour: ["#336699"])
        from core import design_presets
        self.design = design_presets.from_settings(dict(self.values,
            shortcut_colour="custom:0:#0080ff", effect_pace=1.876543, effect_length=None), "Synthetic design")

    def test_apply_and_undo_restore_shuffle_and_independent_colour_without_reverting_policy(self):
        self.flow.apply(self.design)
        self.assertFalse(self.values["surprise_style"])
        self.assertEqual(self.values["shortcut_colour"], "custom:0:#0080ff")
        self.values["frame_rate"] = "half"
        self.flow.undo()
        self.assertTrue(self.values["surprise_style"])
        self.assertEqual(self.values["shortcut_colour"], "match")
        self.assertEqual(self.values["frame_rate"], "half")
        self.assertEqual(self.values["effect_pace"], 1.234567)
        self.assertIsNone(self.library.current)

    def test_failed_apply_and_undo_retain_library_state_and_retry_snapshot(self):
        self.fail_commit = True
        with self.assertRaisesRegex(ValueError, "could not be saved"):
            self.flow.apply(self.design)
        self.assertIsNone(self.library.current)
        self.assertIsNone(self.flow.snapshot)
        self.assertTrue(self.values["surprise_style"])
        self.fail_commit = False
        self.flow.apply(self.design)
        self.fail_commit = True
        with self.assertRaisesRegex(ValueError, "could not be saved"):
            self.flow.undo()
        self.assertEqual(self.library.current, self.design)
        self.assertIsNotNone(self.flow.snapshot)
        self.assertFalse(self.values["surprise_style"])
        self.fail_commit = False
        self.flow.undo()
        self.assertTrue(self.values["surprise_style"])
        self.assertIsNone(self.library.current)

    def test_locked_apply_and_undo_do_not_change_library_or_shuffle(self):
        self.locked = True
        with self.assertRaisesRegex(ValueError, "Choose None in Match design with"):
            self.flow.apply(self.design)
        with self.assertRaisesRegex(ValueError, "Choose None in Match design with"):
            self.flow.undo()
        self.library.set_active.assert_not_called()
        self.assertTrue(self.values["surprise_style"])

    def test_changes_round_only_visible_pace(self):
        text = self.flow.changes(self.design)
        self.assertIn("Length: 1.23× → 1.88×", text)
        self.assertEqual(self.values["effect_pace"], 1.234567)
        self.assertEqual(self.design["design"]["pace"], 1.876543)


class QtPort3Behaviours(unittest.TestCase):
    maxDiff = None
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(phone_features())
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="qtport3-")))
        self.seeds = {}
        self.enterContext(patch.object(group_runtime, "protected_seed", side_effect=self.protected_seed))
        self.enterContext(patch.object(kvm.WindowsApplication, "_make_pairing", return_value=None))
        self.enterContext(patch.object(kvm.WindowsApplication, "_start_sending", return_value=None))
        self.enterContext(patch.object(kvm.WindowsApplication, "_start_receiver", return_value=None))
        self.enterContext(patch.object(kvm.WindowsApplication, "_stop_sending", return_value=None))
        self.enterContext(patch.object(kvm.WindowsApplication, "_groups_changed", return_value=None))
        if sys.platform == "win32":
            self.enterContext(patch.object(kvm.secure_desktop_win, "input_desktop_name", return_value="Default"))
            self.enterContext(patch("file_drag_win.NativeFileDrag", return_value=Mock(
                handing_off=False, native_running=threading.Event())))
        if sys.platform.startswith("linux") and not kvm.platform_parts.WAYLAND:
            desktop = kvm.platform_parts.desktop
            self.enterContext(patch.object(desktop, "monitors", return_value=layout_fixture.responder_harness.MONITORS))
            self.enterContext(patch.object(desktop, "local_display_map", return_value={
                "synthetic-display": layout_fixture.responder_harness.MONITORS[0]}))
        self.path = layout_fixture.write_synthetic_settings(self.directory)
        self.window = self.make_window(self.path)

    def protected_seed(self, machine_id, _path):
        return self.seeds.setdefault(machine_id, bytes([37 + len(self.seeds)]) * 32)

    def make_window(self, path):
        window = layout_fixture.SyntheticWindow(path)
        window.refresh_timer.stop()
        window.full_screen_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.addCleanup(self.dispose, window)
        return window

    def dispose(self, window):
        window.server.stop()
        if window.audio_service is not None:
            window.audio_service.close()
        if window.beam_endpoint is not None and window.beam_endpoint.runtime is not None:
            window.beam_endpoint.runtime.close()
        window.close()
        window.deleteLater()
        render_fixture.settle(self.app)

    def test_screen_added_attaches_geometry_listener_and_removed_persists_topology(self):
        screen = self.app.primaryScreen()
        screen.geometryChanged.disconnect(self.window._displays_changed)
        mapping = {"first": Rect(0, 0, 1920, 1080), "attached": Rect(1920, 0, 1280, 720)}

        def refresh():
            self.window._own_display_map = dict(mapping)

        def saved_displays():
            saved = app_config.load_settings(self.path)
            return saved["layout"][saved["machine_id"]]["displays"]

        with patch.object(self.window, "_refresh_own_displays", side_effect=refresh) as hardware:
            self.app.screenAdded.emit(screen)
            self.assertEqual(saved_displays()["attached"]["w"], 1280)
            hardware.assert_called_once()
            mapping["attached"] = Rect(1920, 0, 2560, 1440)
            screen.geometryChanged.emit(screen.geometry())
            self.assertEqual(saved_displays()["attached"]["w"], 2560)
            self.assertEqual(hardware.call_count, 2)
            del mapping["attached"]
            self.app.screenRemoved.emit(screen)
            self.assertEqual(set(saved_displays()), {"first"})
            self.assertEqual(hardware.call_count, 3)

    def test_each_page_and_revealed_control_has_an_accessible_name(self):
        self.window.show()
        unnamed = set()
        kinds = (QAbstractButton, QAbstractItemView, QAbstractSlider, QComboBox, QLineEdit, QSpinBox)
        for key in self.window._page_indexes:
            self.window._select_page(key)
            ledger = self.window._page_ledgers.get(key)
            states = [None]
            if ledger is not None and not getattr(ledger, "always_open", False):
                states += [capability.key for _item, capability in ledger._records]
            for state in states:
                if state is not None:
                    # Crossing's Advanced edges (464584752) is a deck of its own, not one of the
                    # extras: selecting its capability opens it.
                    if (ledger._visible_keys is not None and state not in ledger._visible_keys
                            and state not in getattr(ledger, "advanced_keys", ())):
                        getattr(self.window, f"_toggle_{key}_extras")()
                        self.assertTrue(ledger._visible_keys is None or state in ledger._visible_keys)
                    ledger.select(state)
                    self.assertTrue(ledger._visible_keys is None or state in ledger._visible_keys, state)
                render_fixture.settle(self.app)
                for control in self.window.findChildren(QWidget):
                    if not isinstance(control, kinds) or not control.isVisibleTo(self.window):
                        continue
                    # Qt supplies names and values through the owner of these internal editors.
                    if isinstance(control, QLineEdit) and isinstance(control.parentWidget(), (QComboBox, QSpinBox)):
                        continue
                    interface = QAccessible.queryAccessibleInterface(control)
                    name = interface.text(QAccessible.Text.Name) if interface else ""
                    if not name.strip():
                        owner = next((name for name, value in vars(self.window).items() if value is control), "")
                        if not owner:
                            owner = next((f"{name}.{field}" for name, obj in vars(self.window).items()
                                if hasattr(obj, '__dict__') for field, value in vars(obj).items()
                                if value is control), "")
                        unnamed.add((key, state or "page", type(control).__name__, owner, control.objectName(),
                                     control.toolTip()))
        self.assertEqual([], sorted(unnamed), "Every exposed interactive control needs a spoken name")

    def test_qt_cancel_stops_capture_and_execution_without_dispatching_a_shape(self):
        capture, runtime = Mock(), Mock()
        with patch.object(self.window, "_beam_capture", capture), \
                patch.object(self.window, "beam_endpoint", Mock(runtime=runtime)):
            self.window._cancel_beam_capture()
            with patch.object(self.window, "_beam_execution_status") as status:
                self.window._dispatch_beam_result(CaptureResult(event=GateEvent.CANCELLED))
        capture.cancel.assert_called_once_with("escape")
        runtime.stop_all.assert_called_once()
        runtime.dispatch_capture.assert_not_called()
        status.assert_not_called()

    def test_tray_groups_input_support_and_keeps_quit_last(self):
        with patch.object(kvm, 'QSystemTrayIcon'):
            kvm.WindowsApplication._build_tray(self.window)
        actions = self.window.tray_menu.actions()
        self.assertEqual(actions[-1].text(), 'Quit Beamer')
        self.assertIn(self.window.input_menu.menuAction(), actions)
        self.assertIn(self.window.pause_action, actions)
        self.assertIn(self.window.redirect_action, actions)
        self.assertIn(self.window.send_action, self.window.input_menu.actions())
        self.assertIn(self.window.drive_action, self.window.input_menu.actions())
        support = next(action.menu() for action in actions if action.text() == 'Support')
        self.assertEqual([action.text() for action in support.actions()],
            ['Open log folder', 'Reload settings from disk', 'About Beamer'])
        for action in self.window.machine_actions.values():
            self.assertIn(action, self.window.send_input_menu.actions())
            self.assertNotIn(action, self.window.input_menu.actions())

    def test_linux_capability_decision_keeps_context_and_native_drag_unavailable(self):
        with patch.object(kvm, "OWN_PLATFORM", "linux"), patch.object(self.window, "file_drag", None):
            identity = self.window._identity()
        self.assertNotIn("desktop_context_v1", identity["caps"])
        self.assertNotIn("file_drag_v1", identity["caps"])
        self.assertIn("files_v1", identity["caps"])
        self.assertIn("files_v2", identity["caps"])

    def test_matrix_long_labels_all_answers_fixed_headings_back_and_maximum_zoom(self):
        self.window.show()
        self.window._select_page("app")
        self.window.parity_button.click()
        page = self.window.stack.currentWidget()
        expected = dict(support_matrix.MATRIX)
        for feature, _answers in page.comparison.rows:
            feature.setText(feature.text() + " — synthetic long translated feature description")
        for zoom in (1.0, 3.0):
            self.window._set_zoom(zoom)
            for width in (640, 1300):
                with self.subTest(zoom=zoom, width=width):
                    self.window.resize(width, 720)
                    render_fixture.settle(self.app)
                    expected_width = page.scroll.viewport().width()
                    self.assertEqual(page.column.width(), min(tokens.PAGE_CONTENT_MAX, max(1, page.width() - 56)))
                    self.assertEqual(page.comparison.width(), expected_width)
                    values = page.comparison.rows[0][1][0].parentWidget()
                    self.assertIs(page.header.parentWidget(), page.header_host)
                    self.assertEqual(page.header.width(), values.width())
                    self.assertEqual(page.header.mapTo(page.column, QPoint()).x(),
                                     values.mapTo(page.column, QPoint()).x())
                    self.assertGreaterEqual(page.header.x(), 0)
                    self.assertLessEqual(page.header.x() + page.header.width(), page.header_host.width())
                    self.assertEqual(page.scroll.horizontalScrollBar().maximum(), 0)
                    for feature, answers in page.comparison.rows:
                        title = feature.text().split(" — synthetic", 1)[0]
                        self.assertEqual([answer.text() for answer in answers],
                                         [support_matrix.LABELS[state] for state in expected[title]])
                        self.assertGreaterEqual(feature.height(), feature.heightForWidth(feature.width()))
                        for index, answer in enumerate(answers):
                            self.assertEqual(answer.parentWidget().width(), page.header.width())
                            self.assertGreaterEqual(answer.height(), answer.heightForWidth(answer.width()))
                            self.assertAlmostEqual(answer.geometry().center().x(),
                                page.header.systems[index].geometry().center().x(), delta=1)
                    header = page.header.geometry()
                    page.scroll.verticalScrollBar().setValue(page.scroll.verticalScrollBar().maximum())
                    render_fixture.settle(self.app)
                    self.assertEqual(page.header.geometry(), header)
        page.back.click()
        self.assertEqual(self.window._page, "app")
        self.window._set_zoom(1.0)

    def test_saved_design_apply_and_undo_preserve_qt_shuffle_intent_and_shortcut_colour(self):
        self.window._config.surprise_style = True
        self.window._config.shortcut_colour = "custom:0:#0080ff"
        self.assertTrue(self.window._persist())
        with patch("design_library.LibraryDialog.exec", return_value=0):
            self.window._open_design_library()
        flow = self.window._design_library_flow
        entry = flow.save("Synthetic retained design")
        self.window._config.shortcut_colour = "match"
        flow.apply(entry["preset"])
        self.assertFalse(self.window._config.surprise_style)
        self.assertEqual(self.window._config.shortcut_colour, "custom:0:#0080ff")
        saved = app_config.load_config(self.path, unpaired_ok=True)
        self.assertFalse(saved.surprise_style)
        self.assertEqual(saved.shortcut_colour, "custom:0:#0080ff")
        self.window._config.frame_rate = "half"
        flow.undo()
        self.assertTrue(self.window._config.surprise_style)
        self.assertEqual(self.window._config.shortcut_colour, "match")
        self.assertEqual(self.window._config.frame_rate, "half")
        self.assertTrue(app_config.load_config(self.path, unpaired_ok=True).surprise_style)

    def test_restored_group_uses_qt_peerbook_and_survives_window_recreation(self):
        net = Network()
        owner, target = net.node(1), net.node(2)
        window = self.window
        runtime = window.groups
        self.assertTrue(runtime.enabled, runtime.reason)
        runtime.service.clock = lambda: net.now

        class QtNode:
            @property
            def id(self):
                return window._config.machine_id

            @property
            def service(self):
                return runtime.service

            @property
            def peers(self):
                return window.book.peers()

            @peers.setter
            def peers(self, entries):
                settings = app_config.load_settings(window.config_path)
                settings["peers"] = entries
                app_config.write_settings(window.config_path, settings)

        member = QtNode()
        runtime.service._send = lambda peer, message: net.queue.append((member.id, peer, copy.deepcopy(message))) or True
        net.nodes[member.id] = member
        member.peers = []

        def pair(left, right):
            token = protocol.id_text(bytes([40 + len(left.peers)]) * 32)
            for one, other in ((left, right), (right, left)):
                one.peers = one.peers + [dict(other.service.identity, token=token, send=True,
                    allow_drive=True, host="192.0.2.10", paired_at=net.now)]
            left.service.on_link(right.id)
            right.service.on_link(left.id)
            net.drain()

        pair(owner, member)
        pair(owner, target)
        gid = owner.service.create_group("Synthetic desk")
        for node in (member, target):
            owner.service.offer_group(gid, node.id)
            net.drain()
            node.service.approve(next(p["id"] for p in node.service.pending() if p["kind"] == "setup"))
            net.drain()
        owner.service.introduce(gid, member.id, target.id, forward=True, reverse=False)
        net.drain()
        for node in (member, target):
            node.service.approve(next(p["id"] for p in node.service.pending() if p["kind"] == "intro"))
            net.drain()
        target_permissions = {entry["id"]: {"group": entry.get("group_id"), "key": entry.get("group_key"),
            "send": entry.get("send") is True, "allow_drive": entry.get("allow_drive") is True}
            for entry in target.peers if entry.get("group_id")}
        target.service.recovery_permissions = lambda: copy.deepcopy(target_permissions)
        old_id, old_key = member.id, runtime.service.identity["key"]
        old_token = next(entry["token"] for entry in member.peers if entry["id"] == target.id)
        self.path.rename(self.path.with_name("before-reinstall.json"))
        window = self.make_window(self.path)
        runtime = window.groups
        runtime.service.clock = lambda: net.now
        self.assertNotEqual(old_id, member.id)
        self.assertEqual(old_key, runtime.service.identity["key"])
        runtime.service._send = lambda peer, message: net.queue.append((member.id, peer, copy.deepcopy(message))) or True
        net.nodes[member.id] = member
        owner.peers = [entry for entry in owner.peers if entry["id"] != old_id]
        pair(owner, member)
        restored = next(entry for entry in member.peers if entry["id"] == target.id)
        reciprocal = next(entry for entry in target.peers if entry["id"] == member.id)
        self.assertNotEqual(old_token, restored["token"])
        self.assertEqual(restored["token"], reciprocal["token"])
        self.assertTrue(restored["send"])
        self.assertFalse(restored["allow_drive"])
        self.assertFalse(restored["clipboard_send"])
        self.assertFalse(restored["files"])
        window = self.make_window(self.path)
        self.assertEqual(old_key, window.groups.service.identity["key"])
        self.assertEqual(restored, next(entry for entry in window.book.peers() if entry["id"] == target.id))
        self.assertTrue(any(group["id"] == gid for group in window.groups.view()["groups"]))


if __name__ == "__main__":
    unittest.main()
