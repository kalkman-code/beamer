import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from types import SimpleNamespace

import kvm_bridge_app as app
import settings_store
from mac_app.tests.test_window_geometry import offscreen_control_window
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


class IdleRefreshTests(unittest.TestCase):
    def setUp(self):
        # Grant before the window exists: it caches the grants it was built with, and a host
        # without them (a headless Mac) would otherwise see a grant change on the first refresh.
        for name in ('accessibility_granted', 'input_monitoring_granted'):
            patch = mock.patch.object(app, name, return_value=True)
            patch.start()
            self.addCleanup(patch.stop)
        self.window = offscreen_control_window(cleanup=self.addCleanup)
        self.addCleanup(self.window.window.setContentView_, None)
        self.addCleanup(self.window.window.close)
        self.addCleanup(self.window.previews.stop)
        self.addCleanup(self.window.appearance_watch.stop)

    def test_unchanged_tick_reads_no_settings_and_rebuilds_no_window(self):
        self.window.refresh()
        with mock.patch.object(self.window.settings_store, 'load_settings') as read, \
                mock.patch.object(self.window, '_show_same') as same, \
                mock.patch.object(self.window, '_show_arrangement') as arrangement, \
                mock.patch.object(self.window.panel, '_build_rows') as rows:
            self.window.refresh()
        read.assert_not_called()
        same.assert_not_called()
        arrangement.assert_not_called()
        rows.assert_not_called()

    def test_mutated_settings_and_live_status_are_seen_next_tick(self):
        self.window.refresh()
        with mock.patch.object(self.window, '_show_arrangement', wraps=self.window._show_arrangement) as arrangement:
            self.window.settings_store.current()['name'] = 'Changed remotely'
            self.window.refresh()
            arrangement.assert_called_once()
        self.window.controller.input_error = 'Synthetic capture error'
        self.window.refresh()
        self.assertIn('Synthetic capture error', self.window.capture_status.text)

    def test_unchanged_map_inputs_do_not_redraw_even_when_status_changes(self):
        self.window.refresh()
        with mock.patch.object(self.window.atlas_canvas, '_draw') as draw:
            self.window.controller.input_error = 'Capture state changed'
            self.window.refresh()
        draw.assert_not_called()

    def test_readiness_follows_capture_failure_and_recovery(self):
        window = self.window
        controller = window.controller
        window._select_page('readiness')
        controller.event_tap = object()
        window.refresh()
        self.assertEqual((window.capture_status.text, window.capture_status.ink),
                         ('Ready to share input.', 'ink_2'))

        controller.event_tap = None
        controller.input_error = 'Synthetic capture failure'
        window.refresh()
        self.assertEqual((window.capture_status.text, window.capture_status.ink),
                         ('Retrying input capture… Synthetic capture failure', 'ink_2'))

        controller.event_tap = object()
        controller.input_error = None
        window.refresh()
        self.assertEqual((window.capture_status.text, window.capture_status.ink),
                         ('Ready to share input.', 'ink_2'))

    def test_readiness_discards_a_retry_when_a_grant_changes(self):
        window = self.window
        controller = window.controller
        window._select_page('readiness')
        controller.input_error = 'Earlier capture failure'
        window.refresh()
        self.assertIn('Earlier capture failure', window.capture_status.text)

        with mock.patch.object(app, 'input_monitoring_granted', return_value=False):
            window.refresh()
            self.assertEqual(window.input_status.text, 'Required')
            self.assertIn('Grant the remaining permission', window.capture_status.text)
            self.assertEqual(window.capture_status.ink, 'ink_2')

        window.refresh()
        self.assertEqual(window.input_status.text, 'Granted')
        self.assertIn('Relaunch Beamer to use the keyboard', window.capture_status.text)

    def test_accessibility_given_back_starts_capture_afresh_with_the_window_closed(self):
        window = self.window
        controller = window.controller
        controller.event_tap, controller.tap_run_loop = object(), object()

        def stopped(loop):
            self.assertIs(loop, controller.tap_run_loop)
            controller.event_tap = controller.tap_run_loop = None

        with mock.patch.object(controller, 'quartz', SimpleNamespace(CFRunLoopStop=stopped)), \
                mock.patch.object(controller, 'start_input_capture') as start, \
                mock.patch.object(app.AppHelper, 'callLater', lambda _delay, call: call()):
            window.accessibilityChanged_(None)
            self.assertTrue(controller.input_ready)
            with mock.patch.object(app, 'accessibility_granted', return_value=False):
                window.accessibilityChanged_(None)
            self.assertFalse(controller.input_ready)
            start.assert_not_called()
            window.accessibilityChanged_(None)
            start.assert_called_once_with()

    def test_locking_sleeping_or_changing_user_brings_input_home(self):
        controller = self.window.controller
        tray = SimpleNamespace(controller=controller, _local_action_session=mock.Mock(),
                               _retry_deferred_audio_approval=mock.Mock(), session_front=mock.Mock())
        workspace = app.AppKit
        with mock.patch.object(controller, 'session_left') as left, mock.patch.object(app.AppHelper, 'callAfter'):
            self.window.settingsScreenLocked_(None)
            left.assert_called_once_with()
            for name, comes_home in ((workspace.NSWorkspaceWillSleepNotification, True),
                                     (workspace.NSWorkspaceSessionDidResignActiveNotification, True),
                                     (workspace.NSWorkspaceScreensDidSleepNotification, False)):
                with self.subTest(name=name):
                    left.reset_mock()
                    app.TrayApp._workspace_session_event(tray, name, True)
                    self.assertEqual(left.called, comes_home)
        tray.session_front.note.assert_called_once_with(False)

    def test_readiness_reports_missing_grant_even_if_a_tap_is_still_installed(self):
        window = self.window
        window._select_page('readiness')
        window.controller.event_tap = object()
        with mock.patch.object(app, 'accessibility_granted', return_value=False):
            window.refresh()
        self.assertEqual(window.access_status.text, 'Required')
        self.assertIn('Grant the remaining permission', window.capture_status.text)
        self.assertEqual(window.capture_status.ink, 'ink_2')

    def test_hidden_desktop_action_controls_do_not_poll_native_state(self):
        self.window._select_page('crossing')
        editor = self.window.local_actions_editor
        self.assertTrue(editor.status.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(editor.action_status.view.isHiddenOrHasHiddenAncestor())
        editor.shell_checked_at = 0
        with mock.patch.object(editor, 'refresh_shell_choices') as shells, \
                mock.patch.object(self.window.controller.local_actions_backend, 'state',
                                  return_value={'permission': True}) as state:
            editor.refresh_status()
        shells.assert_not_called()
        state.assert_not_called()

    def test_opening_desktop_action_controls_refreshes_status_without_a_timer(self):
        self.window._select_page('crossing')
        editor = self.window.local_actions_editor
        editor.status.set('Stale status')
        editor.action_status.set('Stale status')
        with mock.patch.object(editor, 'refresh_shell_choices'), \
                mock.patch.object(self.window.controller.local_actions_backend, 'state',
                                  return_value={'permission': False}):
            self.window.crossing_page.show_extras(True)
        expected = app.tr('Needs permission: use Beamer’s existing Accessibility controls.')
        self.assertIn(expected, editor.status.text)
        self.assertIn(expected, editor.action_status.text)

    def test_hidden_tray_tick_skips_window_and_keeps_capture_retry(self):
        tray = SimpleNamespace(controller=self.window.controller, control_window=self.window,
                               windows_input=mock.Mock(), gesture_overlay=mock.Mock(),
                               home_pill=mock.Mock(),
                               measure_notch=mock.Mock(), set_menu_bar_symbol=mock.Mock(),
                               tray_menu=mock.Mock(),
                               _refresh_tray_state=mock.Mock(), _sync_status_timer=mock.Mock(),
                               _sync_background_timer=mock.Mock(),
                               _sync_mobile_services=mock.Mock())
        with mock.patch.object(self.window.window, 'isVisible', return_value=False), \
                mock.patch.object(self.window, 'refresh') as refresh, \
                mock.patch.object(self.window, 'retry_capture') as retry, \
                mock.patch.object(self.window.settings_store, 'load_settings') as read:
            app.TrayApp.refresh_status(tray, None)
        refresh.assert_not_called()
        read.assert_not_called()
        retry.assert_called_once_with()

    def test_unchanged_menu_glyph_is_not_rebuilt(self):
        tray = SimpleNamespace(_symbol='local', _nsapp=None)
        with mock.patch.object(app, 'menu_bar_glyph') as glyph:
            app.TrayApp.set_menu_bar_symbol(tray, 'local')
            glyph.assert_not_called()
            app.TrayApp.set_menu_bar_symbol(tray, 'held')
            app.TrayApp.set_menu_bar_symbol(tray, 'held')
            glyph.assert_called_once_with('held')

    def test_minimise_and_restore_notify_refresh_activity(self):
        handler = self.window.refresh_activity_handler = mock.Mock()
        self.window.windowDidMiniaturize_(None)
        handler.assert_called_once_with(visible=False)
        handler.reset_mock()
        with mock.patch.object(self.window.window, 'isVisible', return_value=True), \
                mock.patch.object(self.window.window, 'isMiniaturized', return_value=False), \
                mock.patch.object(self.window.window, 'occlusionState', return_value=app.AppKit.NSWindowOcclusionStateVisible), \
                mock.patch.object(app.Quartz, 'CGSessionCopyCurrentDictionary',
                                  return_value={'kCGSSessionOnConsoleKey': True}):
            self.window.windowDidDeminiaturize_(None)
        handler.assert_called_with(visible=True)

    def test_a_tick_only_reads_the_peers_and_never_copies_them(self):
        self.window.refresh()
        with mock.patch.object(type(self.window.controller.book), 'peers', side_effect=AssertionError('peers() deep-copies')):
            self.window.refresh()
            self.window.note_connection()
            self.window.controller.driver_label
            self.window.controller._shortcut_peer()

    def test_read_is_a_new_list_over_the_same_entries(self):
        book = self.window.controller.book
        first, second = book.read(), book.read()
        self.assertIsNot(first, second)
        self.assertEqual(first, book.peers())
        self.assertIs(first[0], second[0])
        self.assertIsNot(first[0], book.peers()[0])


class CachedSettingsTests(unittest.TestCase):
    def test_unchanged_load_does_not_read_but_atomic_replacement_does(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'idle-data.json'
            store = settings_store.SettingsStore(path)
            store.save_settings(store._complete(store._fresh()))
            store.load()
            with mock.patch.object(store, '_read', wraps=store._read) as read:
                store.load()
                read.assert_not_called()
                changed = copy.deepcopy(store.current())
                changed['name'] = 'New remote name'
                replacement = path.with_suffix('.replacement')
                replacement.write_text(json.dumps(changed))
                replacement.replace(path)
                self.assertEqual(store.load_settings()['name'], 'New remote name')
                read.assert_called_once()
