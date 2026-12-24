"""Overview and detailed diagnostics use fresh pings even with input local."""

import sys
import logging
import time
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import kvm_bridge_app as app
from core.response_time import ResponseTime
from core.tests.phone_features import phone_features
from core.tests import waiting
from mac_app.tests.test_window_geometry import offscreen_control_window


class ConnectionResponseTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(phone_features())
        self.window = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(self.window.window.setContentView_, None)
        self.addCleanup(self.window.window.close)
        self.addCleanup(self.window.previews.stop)
        self.addCleanup(self.window.appearance_watch.stop)
        for name in ('accessibility_granted', 'input_monitoring_granted'):
            self.enterContext(mock.patch.object(app, name, return_value=True))
        self.now = 10.0
        self.samples = ResponseTime(clock=lambda: self.now)
        self.enterContext(mock.patch.object(self.window, '_header_response_time',
            side_effect=lambda: ('Windows PC', self.samples.response_time_ms, True)))

    def echo(self, milliseconds):
        probe = self.samples.new_probe()
        self.samples.sent(probe)
        self.now += milliseconds / 1000
        self.assertTrue(self.samples.echoed(probe))

    def tray(self):
        return SimpleNamespace(control_window=self.window, controller=self.window.controller,
            logger=mock.Mock(), windows_input=mock.Mock(), gesture_overlay=mock.Mock(), home_pill=mock.Mock(),
            display_watch=object(), set_menu_bar_symbol=mock.Mock(),
            _sync_mobile_services=mock.Mock(), _sync_status_timer=mock.Mock(),
            _sync_background_timer=mock.Mock(), tray_menu=mock.Mock(), _refresh_tray_state=mock.Mock())

    def test_clock_updates_response_and_expiry_without_refreshing_unchanged_settings(self):
        self.window._select_page('features')
        self.echo(17)
        self.window.refresh()
        ledger = self.window.capability_ledgers['features']
        tray = self.tray()
        with mock.patch.object(self.window, '_settings_window_active', return_value=True), \
                mock.patch.object(ledger, 'refresh') as refresh:
            self.echo(29)
            app.TrayApp.refresh_status(tray, object())
            self.assertEqual(self.window.round_trip.value.text, '29')
            self.now += 3.001
            app.TrayApp.refresh_status(tray, object())
            self.assertEqual(self.window.round_trip.value.text, '—')
            self.assertFalse(self.window.spark.live)
        refresh.assert_not_called()

    def test_clock_still_reconciles_settings_changes_and_active_transfers(self):
        self.window._select_page('features')
        self.window.refresh()
        ledger = self.window.capability_ledgers['features']
        tray = self.tray()
        with mock.patch.object(self.window, '_settings_window_active', return_value=True), \
                mock.patch.object(ledger, 'refresh') as refresh:
            self.window.settings_store.current()['name'] = 'Changed since the last event'
            app.TrayApp.refresh_status(tray, object())
            refresh.assert_called_once()
            refresh.reset_mock()
            with mock.patch.object(self.window.controller.file_transfers, 'snapshot',
                                   return_value=[{'state': 'preparing'}]), \
                    mock.patch.object(self.window, '_refresh_files'):
                app.TrayApp.refresh_status(tray, object())
            refresh.assert_called_once()
            refresh.reset_mock()
            with mock.patch.object(self.window.mobile_workbench, 'pairing', SimpleNamespace(live=True)):
                app.TrayApp.refresh_status(tray, object())
            refresh.assert_called_once()

    def test_failed_event_refresh_invalidates_the_snapshot_before_the_next_tick(self):
        self.window._select_page('features')
        self.window.refresh()
        self.assertIsNotNone(self.window._refresh_key)
        tray = self.tray()
        with mock.patch.object(self.window, '_settings_window_active', return_value=True), \
                mock.patch.object(self.window, '_refresh_clipboard', side_effect=RuntimeError('synthetic page')):
            app.TrayApp.refresh_status(tray, None)
        self.assertTrue(self.window._refresh_key is None, "A failed refresh must retire its cached input snapshot")

    def test_clock_keeps_clipboard_terminal_files_and_key_route_grants_current(self):
        self.window._select_page('features')
        self.window.refresh()
        tray = self.tray()
        with mock.patch.object(self.window, '_settings_window_active', return_value=True), \
                mock.patch.object(self.window.controller.file_transfers, 'snapshot',
                                  return_value=[{'state': 'complete'}]), \
                mock.patch.object(self.window, '_refresh_clipboard') as clipboard, \
                mock.patch.object(self.window, '_refresh_files') as files, \
                mock.patch.object(self.window, '_refresh_key_route_status') as grants:
            app.TrayApp.refresh_status(tray, object())
        clipboard.assert_called_once()
        files.assert_called_once()
        grants.assert_called_once()

    def test_idle_ping_updates_both_readouts_and_expiry_clears_the_graph(self):
        self.window._select_page('overview')
        self.assertFalse(self.window.controller.redirecting)
        for milliseconds in (17, 29):
            self.echo(milliseconds)
            self.window.refresh()
            self.assertEqual(self.window.overview_page.timing.text, f'{milliseconds} ms')
            self.assertTrue(self.window.sidebar.response_time.view.isHidden())
            self.assertEqual(self.window.round_trip.value.text, str(milliseconds))
            self.assertEqual(self.window.spark.samples[-1], milliseconds)
        self.now += 3.001
        self.window.refresh()
        self.assertEqual(self.window.overview_page.timing.text, 'Not measured')
        self.assertEqual(self.window.round_trip.value.text, '—')
        self.assertEqual(self.window.spark.samples, [])
        self.assertFalse(self.window.spark.live)

    def test_response_expiry_survives_a_failure_in_another_page_refresh(self):
        self.echo(17)
        self.window.refresh()
        self.now += 3.001
        with mock.patch.object(self.window, '_refresh_clipboard', side_effect=RuntimeError('synthetic page failure')):
            with self.assertRaisesRegex(RuntimeError, 'synthetic page failure'):
                self.window.refresh()
        self.assertTrue(self.window.sidebar.response_time.view.isHidden())
        self.assertEqual(self.window.round_trip.value.text, '—')
        self.assertEqual(self.window.spark.samples, [])

    def test_unchanged_sample_keeps_the_idle_graph_live(self):
        self.echo(17)
        self.window.refresh()
        self.window.refresh()
        self.assertEqual(self.window.spark.samples, [17, 17])

    def test_response_changes_and_expiry_do_not_rebuild_unchanged_settings(self):
        self.echo(17)
        self.window.refresh()
        with mock.patch.object(self.window, '_show_same') as same, \
                mock.patch.object(self.window, '_show_arrangement') as arrangement:
            self.echo(29)
            self.window.refresh()
            self.assertTrue(self.window.sidebar.response_time.view.isHidden())
            self.assertEqual(self.window.round_trip.value.text, '29')
            self.assertEqual(self.window.spark.samples[-1], 29)
            self.now += 3.001
            self.window.refresh()
            self.assertEqual(self.window.round_trip.value.text, '—')
            self.assertFalse(self.window.spark.live)
        same.assert_not_called()
        arrangement.assert_not_called()

    def test_response_peer_and_connection_changes_still_refresh_settings(self):
        self.echo(17)
        self.window.refresh()
        with mock.patch.object(self.window, '_header_response_time',
                               return_value=('Another PC', 17, True)), \
                mock.patch.object(self.window, '_show_same') as same:
            self.window.refresh()
        same.assert_called_once_with()
        with mock.patch.object(self.window, '_header_response_time',
                               return_value=('Another PC', None, False)), \
                mock.patch.object(self.window, '_show_same') as same:
            self.window.refresh()
        same.assert_called_once_with()

    def test_real_console_gate_keeps_native_timer_and_cocoa_readouts_updating(self):
        # Quartz's real on-console key has two Ss; the former fixture hid this fault.
        session = {'kCGSSessionOnConsoleKey': 1, 'kCGSessionLoginDoneKey': 1}
        timer = app.AppTimer(lambda tick: app.TrayApp.refresh_status(tray, tick), .01)
        self.addCleanup(timer.stop)
        tray = SimpleNamespace(control_window=self.window, controller=self.window.controller,
            status_timer=timer, _quitting=False, logger=logging.getLogger('test-response-gate'),
            windows_input=mock.Mock(), gesture_overlay=mock.Mock(), home_pill=mock.Mock(),
            display_watch=object(), set_menu_bar_symbol=mock.Mock(),
            _sync_mobile_services=mock.Mock(), _sync_background_timer=mock.Mock(),
            tray_menu=mock.Mock(), _refresh_tray_state=mock.Mock())
        tray._sync_status_timer = lambda: app.TrayApp._sync_status_timer(tray)
        with mock.patch.object(app.Quartz, 'CGSessionCopyCurrentDictionary', return_value=session), \
                mock.patch.object(self.window.window, 'isVisible', return_value=True), \
                mock.patch.object(self.window.window, 'isMiniaturized', return_value=False), \
                mock.patch.object(self.window.window, 'occlusionState',
                                  return_value=app.AppKit.NSWindowOcclusionStateVisible):
            app.TrayApp._sync_status_timer(tray)
            self.assertTrue(timer.is_alive())
            for milliseconds in (17, 29):
                self.echo(milliseconds)
                self.assertTrue(self.window._settings_window_active())
                before = getattr(self.window, '_response_write_count', 0)
                deadline = time.monotonic() + waiting.HANG_SECONDS
                while getattr(self.window, '_response_write_count', 0) == before and time.monotonic() < deadline:
                    app.AppKit.NSRunLoop.currentRunLoop().runUntilDate_(
                        app.AppKit.NSDate.dateWithTimeIntervalSinceNow_(.05))
                self.assertGreater(self.window._response_write_count, before)
                self.assertTrue(self.window.sidebar.response_time.view.isHidden())
                self.assertEqual(self.window.round_trip.value.view.stringValue(), f'{milliseconds} ms')

    def test_tray_tick_expires_response_before_unrelated_service_work(self):
        self.echo(17)
        self.window.refresh()
        self.now += 3.001
        tray = SimpleNamespace(control_window=self.window, logger=logging.getLogger('test-connection-response'),
            _sync_mobile_services=mock.Mock(side_effect=RuntimeError('synthetic service failure')))
        with mock.patch.object(self.window, '_settings_window_active', return_value=True):
            with self.assertRaisesRegex(RuntimeError, 'synthetic service failure'):
                app.TrayApp.refresh_status(tray, None)
        self.assertTrue(self.window.sidebar.response_time.view.isHidden())
        self.assertEqual(self.window.round_trip.value.text, '—')


class ResponseDiagnosticLaunchTests(unittest.TestCase):
    def test_diagnostic_request_never_activates_an_existing_instance(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        config = Path(directory) / 'settings.json'
        config.write_text('{}')
        with mock.patch.object(app, 'acquire_instance_lock', return_value=None), \
                mock.patch.object(app, 'request_running_instance') as reopen:
            app.main(['--response-diagnostics', '--config', str(config)])
        reopen.assert_not_called()

    def test_diagnostic_startup_orders_without_key_or_activation(self):
        tray = SimpleNamespace(startup_timer=mock.Mock(), split_clicks=mock.Mock(),
                               response_diagnostics=True, control_window=mock.Mock(),
                               _sync_background_timer=mock.Mock())
        tray._show_on_startup = lambda timer: app.TrayApp._show_on_startup(tray, timer)
        with mock.patch.object(app.AppKit, 'NSApp', mock.Mock()) as native:
            app.TrayApp.show_on_startup(tray, None)
        tray.control_window.window.orderFrontRegardless.assert_called_once_with()
        tray.control_window.window.makeKeyAndOrderFront_.assert_not_called()
        tray.control_window.show.assert_not_called()
        native.activateIgnoringOtherApps_.assert_not_called()

    def test_startup_restores_activation_policy_when_status_item_setup_raises(self):
        error = RuntimeError('synthetic status item failure')
        tray = SimpleNamespace(startup_timer=mock.Mock(),
            split_clicks=mock.Mock(side_effect=error),
            apply_activation_policy=mock.Mock(), _sync_background_timer=mock.Mock())
        tray._show_on_startup = lambda timer: app.TrayApp._show_on_startup(tray, timer)

        with self.assertRaisesRegex(RuntimeError, 'synthetic status item failure'):
            app.TrayApp.show_on_startup(tray, None)

        tray.apply_activation_policy.assert_called_once_with(window_open=False)


if __name__ == '__main__':
    unittest.main()
