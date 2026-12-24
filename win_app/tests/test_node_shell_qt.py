import json
from pathlib import Path
import tempfile
import unittest
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication, QCheckBox, QDoubleSpinBox, QPushButton
from core.tests.test_node_receiver_runtime import PARENT, CHILD
from core import node_receiver_runtime as node_mode, protocol
import node_shell_qt


class NodeShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'settings.json'
        import base64
        self.path.write_text(json.dumps({'machine_id': CHILD, 'name': 'Node', 'port': 24821,
            'peers': [{'id': PARENT, 'name': 'Parent', 'platform': 'macos', 'port': 24821,
                       'token': base64.urlsafe_b64encode(b't' * 32).decode().rstrip('=') }]}))

    def test_node_overview_keeps_preferences_read_only_and_can_pause_then_leave(self):
        runtime = node_mode.NodeRuntime(self.path, platform='windows', app_version='test')
        runtime.enrol(PARENT, consent=True)
        exits = []
        panel = node_shell_qt.NodeWindow(runtime, restart=lambda: exits.append('restart'), confirm=lambda text: True)
        self.addCleanup(panel.close)
        self.assertTrue(all(not view.isEnabled() for view in (panel.pointer, panel.scroll, panel.reverse)))
        self.assertTrue(panel.leave_button.isChecked())
        panel.pause_button.click()
        self.assertTrue(runtime.state()['paused'])
        panel.leave_button.click()
        self.assertEqual(runtime.state()['role'], 'full')
        self.assertEqual(exits, ['restart'])
        self.assertFalse(panel.isVisible())

    def test_receiver_shell_exposes_only_local_preferences_and_membership_controls(self):
        runtime = node_mode.NodeRuntime(self.path, platform='windows', app_version='test')
        runtime.enrol(PARENT, consent=True)
        panel = node_shell_qt.NodeWindow(runtime, restart=lambda: None)
        self.addCleanup(panel.close)
        self.addCleanup(panel.timer.stop)
        self.assertCountEqual([button.text() for button in panel.findChildren(QPushButton)],
                              ['Pause Node'])
        self.assertCountEqual([check.text() for check in panel.findChildren(QCheckBox)], ['Node mode', 'Reverse scrolling'])
        self.assertEqual(panel.findChildren(QDoubleSpinBox), [panel.pointer, panel.scroll])
        self.assertFalse(panel.isVisible())

    def test_receiver_rows_stay_grouped_at_the_top_of_large_windows(self):
        runtime = node_mode.NodeRuntime(self.path, platform='windows', app_version='test')
        runtime.enrol(PARENT, consent=True)
        panel = node_shell_qt.NodeWindow(runtime, restart=lambda: None)
        self.addCleanup(panel.close)
        self.addCleanup(panel.timer.stop)
        layout = panel.layout()
        margins = layout.contentsMargins()
        panel.show()
        for size in ((640, 540), (1280, 800), (1840, 2000)):
            with self.subTest(size=size):
                panel.resize(*size)
                self.app.processEvents()
                frame = panel.frameGeometry().size() - panel.size()
                room = panel.screen().availableGeometry().size() - frame
                if self.app.platformName() == 'windows' and (size[0] > room.width() or size[1] > room.height()):
                    # Windows may cap a window growing past a small screen (the SSH session's 1024x768
                    # desktop) at that screen's size; the rows must still group at whatever size it gives.
                    self.assertGreaterEqual(panel.width(), min(size[0], room.width()))
                    self.assertGreaterEqual(panel.height(), min(size[1], room.height()))
                else:
                    self.assertEqual(panel.size().toTuple(), size)
                rows = [layout.itemAt(index).widget() for index in range(layout.count())]
                rows = [row for row in rows if row is not None and row.isVisible()]
                self.assertGreaterEqual(len(rows), 3)
                self.assertEqual(rows[0].y(), margins.top())
                for row in rows:
                    natural = (row.heightForWidth(row.width()) if row.hasHeightForWidth()
                               else row.sizeHint().height())
                    # Spare height belongs below the rows, not inside them.
                    self.assertEqual(row.height(), natural, row.objectName() or type(row).__name__)
                for above, below in zip(rows, rows[1:]):
                    self.assertEqual(below.y(), above.geometry().bottom() + 1 + layout.spacing(),
                                     (above.objectName() or type(above).__name__, below.geometry()))

    def test_node_switch_caption_reads_on_light_and_dark_windows(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtGui import QColor, QPalette
        import theme

        def luminance(colour):
            values = [value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
                      for value in (colour.redF(), colour.greenF(), colour.blueF())]
            return 0.2126 * values[0] + 0.7152 * values[1] + 0.0722 * values[2]

        def contrast(first, second):
            high, low = sorted((luminance(first), luminance(second)), reverse=True)
            return (high + 0.05) / (low + 0.05)

        def caption_contrast(panel):
            # Background is the commonest pixel in the caption box; text is the pixel furthest from it.
            switch = panel.leave_button
            image = panel.grab().toImage()
            ratio = image.devicePixelRatio()
            origin = switch.mapTo(panel, QPoint())
            width = switch.width() - switch.TRACK.width() - 14.5
            pixels = [image.pixelColor(x, y)
                      for y in range(int(origin.y() * ratio), int((origin.y() + switch.height()) * ratio))
                      for x in range(int(origin.x() * ratio), int((origin.x() + width) * ratio))]
            counts = {}
            for colour in pixels:
                counts[colour.rgb()] = counts.get(colour.rgb(), 0) + 1
            background = QColor.fromRgb(max(counts, key=counts.get))
            return max(contrast(colour, background) for colour in pixels)

        original, dark_theme = QApplication.palette(), theme.is_dark()
        self.addCleanup(theme.set_dark, dark_theme)
        self.addCleanup(QApplication.setPalette, original)
        palettes = {'light': QPalette(QColor('#f0f0f0'), QColor('#f3f3f3')),
                    'dark': QPalette(QColor('#2d2d2d'), QColor('#202020'))}
        runtime = node_mode.NodeRuntime(self.path, platform='windows', app_version='test')
        runtime.enrol(PARENT, consent=True)
        for first, second in (('light', 'dark'), ('dark', 'light')):
            with self.subTest(start=first):
                QApplication.setPalette(palettes[first])
                panel = node_shell_qt.NodeWindow(runtime, restart=lambda: None)
                panel.timer.stop()
                panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
                panel.resize(640, 540)
                panel.show()
                self.app.processEvents()
                self.assertGreaterEqual(caption_contrast(panel), 4.5, first)
                # A system appearance change reaches the open window as a palette change.
                QApplication.setPalette(palettes[second])
                self.app.processEvents()
                self.assertGreaterEqual(caption_contrast(panel), 4.5, (first, second))
                panel.close()
                panel.deleteLater()
                self.app.processEvents()

    def test_node_overview_shows_the_parents_values_or_waits_for_them(self):
        import kvm_bridge_win
        runtime = node_mode.NodeRuntime(self.path, platform='windows', app_version='test')
        runtime.enrol(PARENT, consent=True)
        runtime.set_local(pointer_speed=0.5, scroll_speed=0.75, reverse_scroll=False)
        panel = node_shell_qt.NodeWindow(runtime, restart=lambda: None)
        self.addCleanup(panel.close)
        self.addCleanup(panel.timer.stop)
        self.assertTrue(panel.preferences.isHidden())
        self.assertFalse(panel.waiting.isHidden())
        self.assertEqual(panel.waiting.text(), 'Waiting for Parent…')
        # The parent answers the Node's announcement through its own settings handler.
        sent = []
        owner = SimpleNamespace(_config=SimpleNamespace(machine_id=PARENT, pointer_speed=2.5,
                                                        scroll_speed=3.0, reverse_scroll=True),
                                book=SimpleNamespace(peers=lambda: []),
                                _send_to=lambda peer, message: sent.append((peer, message)) or True)
        owner._share_node_preferences = lambda *peers: kvm_bridge_win.WindowsApplication._share_node_preferences(owner, *peers)
        kvm_bridge_win.WindowsApplication._on_settings(owner, CHILD, runtime.announcement())
        self.assertEqual([peer for peer, _ in sent], [protocol.read_id(CHILD)])
        self.assertTrue(runtime.receive(PARENT, sent[0][1]['data']))
        panel.timer.timeout.emit()
        self.assertFalse(panel.preferences.isHidden())
        self.assertTrue(panel.waiting.isHidden())
        self.assertEqual((panel.pointer.value(), panel.scroll.value(), panel.reverse.isChecked()), (2.5, 3.0, True))
        self.assertTrue(all(not view.isEnabled() for view in (panel.pointer, panel.scroll, panel.reverse)))
        self.assertEqual(runtime.local_settings()['pointer_speed'], 0.5)
        # A change on the parent reaches every connected Node through its own input-scale path.
        owner.server = SimpleNamespace(input_scale=None)
        owner._config.pointer_speed = 1.5
        kvm_bridge_win.WindowsApplication._apply_input_scale(owner, owner._config)
        self.assertEqual(len(sent), 2)
        self.assertTrue(runtime.receive(PARENT, sent[1][1]['data']))
        panel.timer.timeout.emit()
        self.assertEqual(panel.pointer.value(), 1.5)
        runtime.stop()
        panel.timer.timeout.emit()
        self.assertTrue(panel.preferences.isHidden())
        self.assertFalse(panel.waiting.isHidden())

    def test_management_only_manages_the_child_and_sends_parent_policy(self):
        from PySide6.QtWidgets import QLabel
        state = node_mode.ParentState(CHILD)
        events = []
        panel = node_shell_qt.ManagementWindow(self.path, PARENT, state,
                send=lambda peer, message: events.append((peer, message)) or True)
        self.addCleanup(panel.close)
        words = [label.text() for label in panel.findChildren(QLabel)] + \
                [button.text() for button in panel.findChildren(QPushButton)]
        self.assertFalse([text for text in words if 'as parent' in text or 'parent.' in text], words)
        self.assertFalse(hasattr(panel, 'enrol_button'))
        self.assertEqual(node_mode.preflight(self.path)['role'], 'full')
        remote = {'schema': 1, 'role': 'node', 'parent_id': CHILD, 'generation': 3,
                  'revision': 4, 'consent': True, 'paused': False, 'policy': {'capabilities': []}}
        state.receive(PARENT, {node_mode.STATE: remote})
        panel.refresh()
        panel.input_check.setChecked(True)
        panel.apply_button.click()
        self.assertEqual(events[0][0], PARENT)
        self.assertEqual(events[0][1]['data'][node_mode.MESSAGE]['revision'], 5)
        self.assertEqual(events[0][1]['data'][node_mode.MESSAGE]['policy'], {'capabilities': ['input']})

    def test_management_has_zero_idle_callbacks_and_status_event_updates_controls(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtTest import QTest
        state = node_mode.ParentState(CHILD)
        panel = node_shell_qt.ManagementWindow(self.path, PARENT, state,
            send=lambda *_: False)
        self.addCleanup(panel.close)
        calls = []
        original = panel.refresh
        def refresh():
            calls.append('refresh')
            original()
        panel.refresh = refresh
        self.assertEqual([], panel.findChildren(QTimer))
        panel.show()
        self.app.processEvents()
        QTest.qWait(1100)
        self.assertEqual([], calls)
        remote = {'schema': 1, 'role': 'node', 'parent_id': CHILD, 'generation': 3,
                  'revision': 7, 'consent': True, 'paused': False, 'policy': {'capabilities': ['input']}}
        import kvm_bridge_win
        owner = SimpleNamespace(_config=SimpleNamespace(**node_mode.LOCAL_DEFAULTS), book=SimpleNamespace(peers=lambda: []),
                                _node_parent_state=state, _node_management_window=panel,
                                _share_node_preferences=lambda *_: None)
        kvm_bridge_win.WindowsApplication._on_settings(owner, PARENT, {node_mode.STATE: remote})
        self.assertTrue(panel.apply_button.isEnabled())
        self.assertIn('policy 7', panel.status.text())
        panel.hide()
        QTest.qWait(1100)
        self.assertEqual(['refresh'], calls)

    def test_saved_node_startup_never_constructs_full_services_or_window(self):
        import kvm_bridge_win
        import app_beam_capture
        runtime = node_mode.NodeRuntime(self.path, platform='windows', app_version='test')
        runtime.enrol(PARENT, consent=True)
        args = SimpleNamespace(config=self.path, hidden=True, node_relaunch=False, node_qualify=None,
                               relaunched=False, identify_x11=None)
        before = self.path.read_bytes()
        with patch.object(kvm_bridge_win, 'parse_args', return_value=args), \
                patch.object(app_beam_capture, 'dispatch_native_worker', return_value=False), \
                patch.object(kvm_bridge_win.portable_runtime, 'initialise', side_effect=AssertionError('Full portable startup')), \
                patch.object(kvm_bridge_win, '_claim_instance', return_value=lambda: None), \
                patch.object(kvm_bridge_win, '_claim_input_controller', return_value=lambda: None), \
                patch.object(kvm_bridge_win, 'WindowsApplication', side_effect=AssertionError('Full window constructed')), \
                patch.object(node_shell_qt, 'run', return_value='node-runtime') as run:
            self.assertEqual(kvm_bridge_win.main(), 'node-runtime')
        self.assertEqual(run.call_args.args[0], self.path.resolve())
        self.assertTrue(run.call_args.kwargs['hidden'])
        self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_role_opens_recovery_without_migration_or_full_window(self):
        import kvm_bridge_win
        import app_beam_capture
        self.path.write_text('{')
        args = SimpleNamespace(config=self.path, hidden=True, node_relaunch=False, node_qualify=None,
                               relaunched=False, identify_x11=None, task_start=False)
        run = Mock()
        with patch.object(kvm_bridge_win, 'parse_args', return_value=args), \
                patch.object(app_beam_capture, 'dispatch_native_worker', return_value=False), \
                patch.object(kvm_bridge_win.portable_runtime, 'initialise'), \
                patch.object(kvm_bridge_win.portable_runtime, 'close'), \
                patch.object(kvm_bridge_win, '_claim_instance', return_value=lambda: None), \
                patch.object(kvm_bridge_win, '_claim_input_controller', side_effect=AssertionError('Input controller')), \
                patch.object(kvm_bridge_win, 'prepare_windows_startup', side_effect=AssertionError('Full migration')), \
                patch.object(kvm_bridge_win, 'WindowsApplication', side_effect=AssertionError('Full window constructed')), \
                patch.object(kvm_bridge_win, 'configure_logging', return_value=None), \
                patch.object(kvm_bridge_win, 'QApplication'), \
                patch.object(kvm_bridge_win, 'theme'), \
                patch.object(kvm_bridge_win.runtime_leftovers, 'start'), \
                patch('core.thread_cpu_log.start'), \
                patch.dict(sys.modules, {'node_window': SimpleNamespace(run=run)}):
            kvm_bridge_win.main()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0].view()['role'], 'recovery')
        self.assertEqual(self.path.read_text(), '{')

    def test_computer_row_has_no_node_entry(self):
        from machines_win import PeerRow
        from peers_view import PeerState
        row = PeerRow('synthetic-pairing-key', *([lambda *_: None] * 5))
        self.addCleanup(row.close)
        row.refresh(dict(id=PARENT, port=24821, send=True, allow_drive=True), 'Parent',
                    PeerState('signal', 'Connected', ''), 'macOS')
        self.assertFalse(any('Node' in button.text() for button in row.findChildren(QPushButton)))

    def test_return_to_full_waits_for_the_old_node_instance_to_exit(self):
        import kvm_bridge_win
        import app_beam_capture
        args = SimpleNamespace(config=self.path, hidden=True, node_relaunch=True, node_qualify=None,
                               relaunched=False, identify_x11=None)
        with patch.object(kvm_bridge_win, 'parse_args', return_value=args), \
                patch.object(app_beam_capture, 'dispatch_native_worker', return_value=False), \
                patch.object(kvm_bridge_win.portable_runtime, 'initialise'), \
                patch.object(kvm_bridge_win, 'prepare_windows_startup'), \
                patch.object(kvm_bridge_win, '_claim_instance', return_value=None), \
                patch.object(kvm_bridge_win, '_claim_instance_waiting', return_value=None) as waiting, \
                patch.object(kvm_bridge_win, 'activate_existing_instance'):
            kvm_bridge_win.main()
        waiting.assert_called_once()

    def test_portable_role_validation_refuses_node_or_corrupt_membership(self):
        import kvm_bridge_win
        runtime = node_mode.NodeRuntime(self.path, platform='windows', app_version='test')
        runtime.enrol(PARENT, consent=True)
        document = json.loads(self.path.read_text())
        check = getattr(kvm_bridge_win, '_require_full_portable', lambda store: None)
        for value in (document, {'node_mode': {}}):
            with self.subTest(role=value.get('node_mode', {}).get('role', 'invalid')):
                with self.assertRaises(SystemExit):
                    check(SimpleNamespace(read=lambda: value))


if __name__ == '__main__':
    unittest.main()
