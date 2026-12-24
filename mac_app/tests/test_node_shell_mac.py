import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import AppKit
from core.tests.test_node_receiver_runtime import PARENT, CHILD
from core import node_receiver_runtime as node_mode, protocol
import node_shell_mac


class NodeShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = AppKit.NSApplication.sharedApplication()
        app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'settings.json'
        self.path.write_text(json.dumps({'machine_id': CHILD, 'name': 'Node', 'port': 24821,
            'peers': [{'id': PARENT, 'name': 'Parent', 'platform': 'macos', 'port': 24821,
                       'token': base64.urlsafe_b64encode(b't' * 32).decode().rstrip('=') }]}))

    def test_node_overview_keeps_preferences_read_only_and_can_pause_then_leave(self):
        runtime = node_mode.NodeRuntime(self.path, platform='macos', app_version='test')
        runtime.enrol(PARENT, consent=True)
        exits = []
        panel = node_shell_mac.NodeWindow(runtime, restart=lambda: exits.append('restart'), confirm=lambda text: True)
        self.addCleanup(panel.window.close)
        self.assertTrue(all(not view.isEnabled() for view in (panel.pointer, panel.scroll, panel.reverse)))
        self.assertEqual(panel.leave_button.state(), AppKit.NSControlStateValueOn)
        panel.pause_(None)
        self.assertTrue(runtime.state()['paused'])
        panel.leave_(None)
        self.assertEqual(runtime.state()['role'], 'full')
        self.assertEqual(exits, ['restart'])
        self.assertFalse(panel.window.isVisible())

    def test_node_overview_shows_the_parents_values_or_waits_for_them(self):
        import kvm_bridge_app
        runtime = node_mode.NodeRuntime(self.path, platform='macos', app_version='test')
        runtime.enrol(PARENT, consent=True)
        runtime.set_local(pointer_speed=0.5, scroll_speed=0.75, reverse_scroll=False)
        panel = node_shell_mac.NodeWindow(runtime, restart=lambda: None)
        self.addCleanup(panel.window.close)
        rows = (panel.pointer.superview(), panel.scroll.superview(), panel.reverse)
        self.assertTrue(all(row.isHidden() for row in rows))
        self.assertFalse(panel.waiting.isHidden())
        self.assertEqual(panel.waiting.stringValue(), 'Waiting for Parent…')
        # The parent answers the Node's announcement through its own settings handler.
        sent = []
        parent_settings = {'pointer_speed': 2.5, 'scroll_speed': 3.0, 'reverse_scroll': True}
        owner = SimpleNamespace(controller=SimpleNamespace(identity=lambda: {'id': protocol.read_id(PARENT)}),
                                settings_store=SimpleNamespace(current=lambda: parent_settings),
                                _node_send=lambda peer, message: sent.append((peer, message)) or True)
        owner._share_node_preferences = lambda *peers: kvm_bridge_app.TrayApp._share_node_preferences(owner, *peers)
        kvm_bridge_app.TrayApp._settings(owner, runtime.announcement(), CHILD)
        self.assertEqual([peer for peer, _ in sent], [CHILD])
        self.assertTrue(runtime.receive(PARENT, sent[0][1]['data']))
        panel.refresh()
        self.assertTrue(all(not row.isHidden() for row in rows))
        self.assertTrue(panel.waiting.isHidden())
        self.assertEqual((panel.pointer.doubleValue(), panel.scroll.doubleValue(), panel.reverse.state()),
                         (2.5, 3.0, AppKit.NSControlStateValueOn))
        self.assertTrue(all(not view.isEnabled() for view in (panel.pointer, panel.scroll, panel.reverse)))
        self.assertEqual(runtime.local_settings()['pointer_speed'], 0.5)
        # A change on the parent reaches every connected Node, not only at its next announcement.
        parent_settings['pointer_speed'] = 1.5
        kvm_bridge_app.TrayApp._share_node_preferences(owner)
        self.assertEqual([peer for peer, _ in sent], [CHILD, CHILD])
        self.assertTrue(runtime.receive(PARENT, sent[1][1]['data']))
        panel.refresh()
        self.assertEqual(panel.pointer.doubleValue(), 1.5)
        runtime.stop()
        panel.refresh()
        self.assertTrue(all(row.isHidden() for row in rows))
        self.assertFalse(panel.waiting.isHidden())

    def test_receiver_shell_exposes_only_local_preferences_and_membership_controls(self):
        runtime = node_mode.NodeRuntime(self.path, platform='macos', app_version='test')
        runtime.enrol(PARENT, consent=True)
        panel = node_shell_mac.NodeWindow(runtime, restart=lambda: None)
        self.addCleanup(panel.window.close)
        pending, buttons, sliders = [panel.window.contentView()], [], []
        while pending:
            view = pending.pop()
            if isinstance(view, AppKit.NSButton):
                buttons.append(view.title())
            elif isinstance(view, AppKit.NSSlider):
                sliders.append(view.accessibilityLabel())
            pending.extend(view.subviews())
        self.assertCountEqual(buttons, ['Reverse scrolling', 'Pause Node', 'Node mode'])
        self.assertCountEqual(sliders, ['Pointer speed', 'Scroll speed'])
        self.assertFalse(panel.window.isVisible())

    def test_receiver_shell_updates_parent_text_when_addresses_are_hidden(self):
        settings = json.loads(self.path.read_text())
        settings["peers"][0].update(name="fixture-node-parent.example", host="192.0.2.13")
        self.path.write_text(json.dumps(settings))
        runtime = node_mode.NodeRuntime(self.path, platform="macos", app_version="test")
        runtime.enrol(PARENT, consent=True)
        panel = node_shell_mac.NodeWindow(runtime, restart=lambda: None)
        self.addCleanup(panel.window.close)
        self.assertIn("fixture-node-parent.example", panel.waiting.stringValue())

        settings = json.loads(self.path.read_text())
        settings["hide_addresses"] = True
        self.path.write_text(json.dumps(settings))
        panel.refresh()
        for text in (panel.waiting.stringValue(), panel.status.stringValue()):
            self.assertNotIn("fixture-node-parent.example", text)
            self.assertNotIn("192.0.2.13", text)
            self.assertIn("Approved parent", text)

    def test_management_only_manages_the_child_and_sends_parent_policy(self):
        state = node_mode.ParentState(CHILD)
        events = []
        panel = node_shell_mac.ManagementWindow(self.path, PARENT, state,
                send=lambda peer, message: events.append((peer, message)) or True)
        self.addCleanup(panel.window.close)
        pending, words = [panel.window.contentView()], []
        while pending:
            view = pending.pop()
            if isinstance(view, (AppKit.NSButton, AppKit.NSTextField)):
                words.append(view.title() if isinstance(view, AppKit.NSButton) else view.stringValue())
            pending.extend(view.subviews())
        self.assertFalse([text for text in words if 'as parent' in text or 'parent.' in text], words)
        self.assertFalse(hasattr(panel, 'enrol_button'))
        self.assertEqual(node_mode.preflight(self.path)['role'], 'full')
        state.receive(PARENT, {node_mode.STATE: {'schema': 1, 'role': 'node', 'parent_id': CHILD,
                'generation': 3, 'revision': 4, 'consent': True, 'paused': False,
                'policy': {'capabilities': []}}})
        panel.refresh()
        panel.input_check.setState_(AppKit.NSControlStateValueOn)
        panel.apply_(None)
        self.assertEqual(events[0][0], PARENT)
        self.assertEqual(events[0][1]['data'][node_mode.MESSAGE]['revision'], 5)
        self.assertEqual(events[0][1]['data'][node_mode.MESSAGE]['policy'], {'capabilities': ['input']})

    def test_saved_node_startup_never_constructs_full_controller_or_store(self):
        import kvm_bridge_app
        runtime = node_mode.NodeRuntime(self.path, platform='macos', app_version='test')
        runtime.enrol(PARENT, consent=True)
        before = self.path.read_bytes()
        lock = SimpleNamespace(close=lambda: None)
        with patch.object(kvm_bridge_app, 'acquire_instance_lock', return_value=lock), \
                patch.object(kvm_bridge_app, 'configure_logging', side_effect=AssertionError('Full logging started')), \
                patch.object(kvm_bridge_app, 'SettingsStore', side_effect=AssertionError('Full store constructed')), \
                patch.object(kvm_bridge_app, 'WakingController', side_effect=AssertionError('Full capture constructed')), \
                patch.object(node_shell_mac, 'run', return_value='node-runtime') as run:
            self.assertEqual(kvm_bridge_app.main(['--config', str(self.path), '--hidden']), 'node-runtime')
        self.assertEqual(run.call_args.args[0], self.path)
        self.assertTrue(run.call_args.kwargs['hidden'])
        self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_role_opens_recovery_without_full_controller_and_cmd_w_menu_closes_only_window(self):
        import kvm_bridge_app
        self.path.write_text('{')
        run = Mock()
        lock = Mock()
        with patch.object(kvm_bridge_app, 'acquire_instance_lock', return_value=lock), \
                patch.object(kvm_bridge_app, 'configure_logging'), \
                patch.object(kvm_bridge_app.crash_log, 'install'), \
                patch('core.thread_cpu_log.start'), \
                patch.object(kvm_bridge_app, 'WakingController', side_effect=AssertionError('Full capture constructed')), \
                patch.dict(sys.modules, {'node_window': SimpleNamespace(run=run)}):
            kvm_bridge_app.main(['--config', str(self.path)])
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0].view()['role'], 'recovery')
        lock.close.assert_called_once_with()
        self.assertEqual(self.path.read_text(), '{')
        close = node_shell_mac.install_window_menu()
        self.assertEqual(close.keyEquivalent(), 'w')
        self.assertEqual(close.action(), 'performClose:')
        self.assertTrue(close.keyEquivalentModifierMask() & AppKit.NSEventModifierFlagCommand)

    def test_computer_row_has_no_node_entry_at_either_width(self):
        from tests.test_window_geometry import offscreen_control_window
        from tests.design_offscreen import settle
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        from core.receiver import PeerBook
        control.controller.book = PeerBook(control.settings_store.current, control.settings_store.save_settings)
        for width in (640, 960):
            control.window.setFrame_display_(((100000, 100000), (width, 700)), False)
            control._select_page('computers')
            control.panel.refresh()
            settle(control.window)
            stack, buttons = [control.panel.list], []
            while stack:
                view = stack.pop()
                if view.isHidden():
                    continue
                if isinstance(view, AppKit.NSButton) and view.title() == 'Node mode…':
                    buttons.append(view)
                stack.extend(view.subviews())
            self.assertEqual(buttons, [])


if __name__ == '__main__':
    unittest.main()
