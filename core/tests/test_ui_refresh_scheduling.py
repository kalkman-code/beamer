"""Exercise the desktop scheduling decisions without loading native GUI frameworks."""
import unittest
import threading
from pathlib import Path
from typing import Optional
from types import SimpleNamespace
from unittest.mock import Mock

from core.tests.app_methods import load_methods
from mac_app import crossing


class Timer:
    def __init__(self):
        self.active = False
        self.delay = None
        self.starts = 0

    def isActive(self):
        return self.active

    def is_alive(self):
        return self.active

    def interval(self):
        return self.delay

    def start(self, delay=None):
        self.active = True
        self.delay = delay
        self.starts += 1

    def stop(self):
        self.active = False


class QtRefreshSchedulingTests(unittest.TestCase):
    def setUp(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
                           ['_request_window_refresh', '_sync_refresh_timer'], {})
        self.window = cls()
        self.window._closing = False
        self.window.isVisible = lambda: True
        self.window.isMinimized = lambda: False
        self.window._settings_window_active = lambda: self.window.isVisible() and not self.window.isMinimized()
        self.window.refresh_timer = Timer()
        self.window._pairing_open = False
        self.window._header_response_time = lambda: ('Peer', None, False)
        self.window.files = SimpleNamespace(snapshot=lambda: [])

    def test_healthy_idle_has_no_periodic_refresh(self):
        self.window._sync_refresh_timer()
        self.assertFalse(self.window.refresh_timer.isActive())

    def test_live_diagnostics_and_pairing_keep_bounded_updates(self):
        for connected, pairing in ((True, False), (False, True)):
            self.window._header_response_time = lambda: ('Peer', 2, connected)
            self.window._pairing_open = pairing
            self.window._sync_refresh_timer()
            self.assertEqual(self.window.refresh_timer.delay, 1000)

    def test_event_bursts_coalesce_and_preempt_a_live_deadline(self):
        self.window.refresh_timer.start(1000)
        self.window._request_window_refresh()
        self.window._request_window_refresh()
        self.assertEqual(self.window.refresh_timer.delay, 0)
        self.assertEqual(self.window.refresh_timer.starts, 2)

    def test_hidden_minimised_and_closing_never_schedule_ui_work(self):
        for attribute in ('isVisible', 'isMinimized', '_closing'):
            with self.subTest(attribute=attribute):
                self.setUp()
                setattr(self.window, attribute, False if attribute == '_closing' else
                        (lambda: attribute != 'isVisible'))
                if attribute == '_closing':
                    self.window._closing = True
                self.window._pairing_open = True
                self.window.refresh_timer.start(1000)
                self.window._sync_refresh_timer()
                self.window._request_window_refresh()
                self.assertFalse(self.window.refresh_timer.isActive())

    def test_preparing_transfer_keeps_updates_after_link_loss(self):
        self.window.files.snapshot = lambda: [{'state': 'preparing'}]
        self.window._sync_refresh_timer()
        self.assertEqual(self.window.refresh_timer.delay, 1000)

    def test_fullscreen_changes_invalidate_ui_without_unchanged_poll_refreshes(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication', ['_check_full_screen'],
                           {'_NATIVE_PLATFORM': 'win32',
                            'desktop_win': SimpleNamespace(full_screen_app=lambda: 'Movie'),
                            'platform_parts': SimpleNamespace(WAYLAND=False), 'LOGGER': Mock()})
        window = cls()
        window._config = SimpleNamespace(hold_full_screen=True, own_screens_hold_full_screen=False)
        window.sender = SimpleNamespace(full_screen_app=None, set_local_full_screen=Mock(),
                                        check_display_peer_viewers=Mock())
        window._refresh_crossing_exclusion_status = Mock()
        window._refresh_tray_state = Mock()
        window._find_late_tray = Mock()
        window._follow_session = Mock()
        window._tick_pinned_portal = Mock()
        window._sync_window_activity = Mock()
        window._sync_mobile_services = Mock()
        window.config_path = Path('/synthetic/settings.json')
        window.settings_watcher = SimpleNamespace(files=lambda: [], directories=lambda: [str(window.config_path.parent)])
        window._settings_window_active = lambda: False
        window._request_window_refresh = Mock()
        window._check_full_screen()
        window._request_window_refresh.assert_called_once_with()
        window._check_full_screen()
        window._request_window_refresh.assert_called_once_with()
        window._config.hold_full_screen = False
        window._check_full_screen()
        self.assertIsNone(window.sender.full_screen_app)
        self.assertEqual(window._request_window_refresh.call_count, 2)
        self.assertEqual(window._tick_pinned_portal.call_count, 3)
        window._sync_mobile_services.assert_not_called()

    def test_mobile_services_start_once_after_backends_are_ready(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication', ['start'], {})
        window = cls()
        calls = []
        window.update_checker = SimpleNamespace(start=lambda: calls.append('updates'))
        window._listen = lambda: calls.append('listen')
        window._sync_mobile_services = lambda: calls.append('mobile')
        window._schedule_theme_prewarm = lambda: calls.append('prewarm')
        window.start()
        self.assertTrue(window._theme_prewarm_armed)
        self.assertEqual(calls, ['prewarm', 'updates', 'listen', 'mobile'])

    def test_invalid_settings_notification_revokes_mobile_services(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
                           ['_refresh_settings_from_disk'],
                           {'app_config': SimpleNamespace(settings_changed=Mock()), 'ConfigError': ValueError})
        window = cls()
        window._closing = False
        window._watch_settings_file = Mock()
        window._window_settings = Mock(side_effect=ValueError('invalid synthetic settings'))
        window._sync_mobile_services = Mock()
        window._refresh_settings_from_disk()
        window._sync_mobile_services.assert_called_once_with()

    def test_missing_settings_watches_keep_mobile_revocation_fallback(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication', ['_check_full_screen'],
                           {'_NATIVE_PLATFORM': 'win32',
                            'platform_parts': SimpleNamespace(WAYLAND=False), 'LOGGER': Mock()})
        window = cls()
        window.config_path = Path('/synthetic/settings.json')
        window.settings_watcher = SimpleNamespace(files=lambda: [], directories=lambda: [])
        window._sync_mobile_services = Mock()
        window._sync_window_activity = window._tick_pinned_portal = Mock()
        window._settings_window_active = lambda: False
        window.sender = SimpleNamespace(full_screen_app=None, set_local_full_screen=Mock(),
                                        check_display_peer_viewers=Mock())
        window._refresh_crossing_exclusion_status = Mock()
        window._refresh_tray_state = Mock()
        window._find_late_tray = Mock()
        window._follow_session = Mock()
        window._config = None
        window._check_full_screen()
        window._sync_mobile_services.assert_called_once_with()

    def test_mobile_service_sync_rechecks_settings_after_a_transient_failure(self):
        load = Mock(side_effect=[OSError('temporary read failure'), {'peers': []}])
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
                           ['_sync_mobile_services', '_check_full_screen'],
                           {'app_config': SimpleNamespace(SETTINGS_LOCK=threading.RLock(), load_settings=load),
                            'mobile_access': SimpleNamespace(paired=lambda saved: False), 'ConfigError': ValueError,
                            '_NATIVE_PLATFORM': 'win32',
                            'platform_parts': SimpleNamespace(WAYLAND=False), 'LOGGER': Mock()})
        window = cls()
        window.config_path = Path('/synthetic/settings.json')
        window.settings_watcher = SimpleNamespace(files=lambda: [], directories=lambda: [str(window.config_path.parent)])
        window.desktop_context, window.phone_zone, window.file_drag = None, None, None
        window._sync_window_activity = window._tick_pinned_portal = Mock()
        window._settings_window_active = lambda: False
        window.sender = SimpleNamespace(full_screen_app=None, set_local_full_screen=Mock(),
                                        check_display_peer_viewers=Mock())
        window._refresh_crossing_exclusion_status = Mock()
        window._refresh_tray_state = Mock()
        window._find_late_tray = Mock()
        window._follow_session = Mock()
        window._config = None
        window._sync_mobile_services()
        self.assertEqual(load.call_count, 1)
        window._check_full_screen()
        self.assertEqual(load.call_count, 2)


class MacRefreshSchedulingTests(unittest.TestCase):
    def setUp(self):
        self.pending = []
        cls = load_methods('mac_app/kvm_bridge_app.py', 'TrayApp',
                           ['_sync_status_timer', 'request_status_refresh', '_deliver_status_refresh'],
                           {'AppHelper': SimpleNamespace(callAfter=lambda fn: self.pending.append(fn)),
                            'ServerState': SimpleNamespace(CONNECTED='connected')})
        self.tray = cls()
        self.tray._quitting = False
        self.tray._status_refresh_pending = False
        self.tray.status_timer = Timer()
        self.tray.controller = SimpleNamespace(connected=False, input_ready=True,
                                              file_transfers=SimpleNamespace(snapshot=lambda: []))
        self.tray.windows_input = SimpleNamespace(state='waiting')
        self.tray.control_window = SimpleNamespace(
            _header_response_time=lambda: ('Peer', None, self.tray.controller.connected
                or self.tray.windows_input.state == 'connected'),
            _settings_window_active=lambda: True,
            window=SimpleNamespace(isVisible=lambda: True, isMiniaturized=lambda: False),
            panel=SimpleNamespace(open=False, service=None),
            # The tray asks the window about pairing because Mobile is built lazily (399ebd0d0).
            _phone_pairing_live=Mock(return_value=False))
        self.tray.refresh_status = Mock()

    def test_live_fallback_peer_keeps_response_and_expiry_updates_running(self):
        self.tray.control_window._header_response_time = lambda: ('Fallback peer', 17, True)
        self.tray._sync_status_timer()
        self.assertTrue(self.tray.status_timer.is_alive())
        self.tray.control_window._header_response_time = lambda: ('Fallback peer', None, True)
        self.tray._sync_status_timer()
        self.assertTrue(self.tray.status_timer.is_alive())

    def test_healthy_idle_and_hidden_connected_stop_status_clock(self):
        self.tray._sync_status_timer()
        self.assertFalse(self.tray.status_timer.is_alive())
        self.tray.controller.connected = True
        self.tray._sync_status_timer()
        self.assertTrue(self.tray.status_timer.is_alive())
        self.tray._sync_status_timer(visible=False)
        self.assertFalse(self.tray.status_timer.is_alive())

    def test_inbound_pairing_and_permission_progress_keep_visible_updates(self):
        for source in ('inbound', 'pairing', 'phone pairing', 'permission'):
            self.setUp()
            if source == 'inbound':
                self.tray.windows_input.state = 'connected'
            elif source == 'pairing':
                self.tray.control_window.panel.open = True
            elif source == 'phone pairing':
                self.tray.control_window._phone_pairing_live.return_value = True
            else:
                self.tray.controller.input_ready = False
            self.tray._sync_status_timer()
            self.assertTrue(self.tray.status_timer.is_alive(), source)

    def test_burst_is_one_main_thread_refresh_and_shutdown_discards_it(self):
        for _ in range(50):
            self.tray.request_status_refresh()
        self.assertEqual(len(self.pending), 1)
        self.pending.pop()()
        self.tray.refresh_status.assert_called_once_with(None)
        self.tray.request_status_refresh()
        self.tray._quitting = True
        self.pending.pop()()
        self.tray.refresh_status.assert_called_once_with(None)

    def test_waking_controller_keeps_base_status_notifications(self):
        base = load_methods('mac_app/bridge.py', 'KVMController', ['connection_status'], {})
        waking = load_methods('mac_app/wake.py', 'WakingController', ['connection_status'],
                             {'KVMController': SimpleNamespace(connection_status=SimpleNamespace(
                                 fset=base.connection_status))})
        controller = waking()
        controller._connection_status = 'Waiting'
        controller.on_status_change = Mock()
        controller.connection_status('Connected')
        controller.connection_status('Connected')
        controller.on_status_change.assert_called_once_with()

    def test_hidden_outbound_peer_move_notifies_without_redirecting_toggle(self):
        cls = load_methods('mac_app/bridge.py', 'KVMController', ['_on_moved'],
                           {'threading': threading, 'crossing': crossing})
        controller = cls()
        controller._display_peer_visit = None
        controller.beam_capture = SimpleNamespace(context=None)
        controller.logger = Mock()
        controller._name_of = str
        controller.clock = lambda: 10
        controller._repair_lock = threading.Lock()
        controller.redirecting = True
        controller.on_status_change = Mock()
        controller._on_moved(SimpleNamespace(to='peer-b', left='peer-a', why='switch', edge=None, display=None, side=None))
        controller.on_status_change.assert_called_once_with()

    def test_hidden_inbound_driver_move_notifies_even_when_receiving_stays_true(self):
        cls = load_methods('mac_app/windows_input.py', 'WindowsInput', ['_on_owner'],
                           {'protocol': SimpleNamespace(id_text=lambda peer: peer)})
        receiver = cls()
        receiver._receive_awake = SimpleNamespace(update=Mock())
        receiver._controller = SimpleNamespace(driver='peer-a', set_receiving=Mock(),
                                               on_status_change=Mock())
        receiver._on_owner('peer-b')
        receiver._on_owner('peer-b')
        receiver._controller.on_status_change.assert_called_once_with()

    def test_redirecting_transition_notifies_after_pointer_cleanup(self):
        cls = load_methods('mac_app/bridge.py', 'KVMController', ['redirecting'],
                           {'threading': threading})
        controller = cls()
        controller._redirecting = True
        controller.logger = Mock()
        controller.shake = Mock()
        controller.pointer = Mock()
        controller._wake_outbound = Mock()
        controller.on_status_change = Mock()
        controller.redirecting(False)
        controller.on_status_change.assert_called_once_with()

    def test_secondary_link_status_notifies_after_drop(self):
        from core import owner
        cls = load_methods('mac_app/bridge.py', 'KVMController', ['_link_state'], {'owner_module': owner})
        controller = cls()
        controller._primary_token = 'primary'
        controller.logger = Mock()
        events = []
        controller._drop_up = lambda link, resume=False: events.append(('dropped', resume))
        controller.on_status_change = lambda: events.append('changed')
        controller._link_state(SimpleNamespace(token='secondary', peer_name='Other'), False, 'Offline')
        self.assertEqual(events, [('dropped', False), 'changed'])

    def test_secondary_link_up_notifies_after_registration(self):
        cls = load_methods('mac_app/bridge.py', 'KVMController', ['_link_up', '_clear_stopped_retry'],
                           {'protocol': SimpleNamespace(id_text=lambda peer: peer)})
        controller = cls()
        link = SimpleNamespace(token='secondary')
        controller.links = {'secondary': link}
        controller._links_lock = threading.Lock()
        timer = Mock()
        controller._stopped_retry = {'primary': {}, 'secondary': {'timer': timer}}
        controller._primary_token = 'primary'
        controller._up_names, controller._accepts, controller._peers_up = {}, {}, {}
        controller.clipboard_channel = Mock()
        controller.clipboard = SimpleNamespace()
        for name in ('_step', 'zones_changed', '_announce_to', '_peer_up', '_refresh_file_peer'):
            setattr(controller, name, Mock())
        controller.logger = Mock()
        seen = []
        controller.on_status_change = lambda: seen.append(controller._peers_up.copy())
        controller._link_up(link, {'id': 'peer-b', 'name': 'Other', 'accepts': True})
        timer.cancel.assert_called_once_with()
        self.assertEqual(controller._stopped_retry, {'primary': {}})
        self.assertEqual(seen, [{'peer-b': link}])

    def test_forgetting_secondary_link_notifies_after_removal(self):
        cls = load_methods('mac_app/bridge.py', 'KVMController', ['_drop_up'],
                           {'protocol': SimpleNamespace(read_id=lambda peer: peer)})
        controller = cls()
        controller._headless_emergency = Mock()
        controller._display_peer_lock = threading.RLock()
        controller._display_peer_settings = lambda: {"display_peers": {"assignments": {}}}
        controller.deactivate_display_peer = Mock()
        link = SimpleNamespace(peer_id='peer-b')
        controller._peers_up = {'peer-b': link}
        controller.beam_capture = SimpleNamespace(context=None)
        controller.book = SimpleNamespace()
        for name in ('reset_desk_peer', '_refresh_file_peer', '_forget_held', '_step'):
            setattr(controller, name, Mock())
        seen = []
        controller.on_status_change = lambda: seen.append(controller._peers_up.copy())
        controller._drop_up(link)
        self.assertEqual(seen, [{}])
        controller._headless_emergency.assert_called_once_with("link_lost", peer="peer-b")
        controller.deactivate_display_peer.assert_not_called()

    def test_wake_start_and_every_completion_notify_both_platforms(self):
        for platform in ('mac', 'qt'):
            for outcome in ('success', 'error', 'timeout'):
                with self.subTest(platform=platform, outcome=outcome):
                    namespace = {'threading': SimpleNamespace(Thread=Mock()), 'Optional': Optional,
                                 'LOGGER': Mock(), 'wol': SimpleNamespace(WAKE_WINDOW_SECONDS=30),
                                 'WAKE_WINDOW_SECONDS': 30, 'WAKE_POLL_SECONDS': .1,
                                 'WAKING_STATUS': 'Waking {name}', 'NOT_WOKEN_STATUS': '{name} did not wake',
                                 'not_woken_status': lambda name: 'Did not wake'}
                    cls = load_methods('mac_app/wake.py' if platform == 'mac' else 'win_app/sender.py',
                                       'WakingController' if platform == 'mac' else 'LinkSender',
                                       ['wake', '_wake_worker'], namespace)
                    controller = cls()
                    controller._wake_lock = threading.Lock()
                    controller.logger = Mock()
                    controller._alert = Mock()
                    controller._waking = False if platform == 'mac' else set()
                    controller._memory = True
                    controller._awake = lambda peer: False
                    controller._wake_name = controller._name = lambda peer: 'Peer'
                    controller._wake_address = lambda peer: ('synthetic-address', '192.0.2.2')
                    controller._peers = {'peer': {'port': 24820, 'hw': 'synthetic-address'}}
                    controller.links = SimpleNamespace(up=lambda peer: False, refused=lambda peer: False)
                    states = []
                    notify = lambda: states.append(bool(controller._waking))
                    controller.on_status_change = controller._report_status = notify
                    self.assertTrue(controller.wake('peer'))
                    self.assertEqual(states, [True])
                    controller._wake_sender = controller.wake_sender = Mock(
                        side_effect=OSError('synthetic error') if outcome == 'error' else None)
                    controller.clock = controller._clock = Mock(side_effect=[0, 31])
                    controller.stop_event = controller._stop_event = SimpleNamespace(
                        wait=lambda delay: False, is_set=lambda: False)
                    controller.WAKE_POLL_SECONDS = .1
                    controller._awake = controller.links.up = lambda peer: outcome == 'success'
                    if platform == 'mac':
                        controller._wake_worker('peer')
                    else:
                        controller._wake_worker('peer', 'synthetic-address', {})
                    self.assertEqual(states, [True, False])


if __name__ == '__main__':
    unittest.main()
