"""Run real scheduling methods without importing AppKit, Qt or user settings."""

import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from core import settings_sync
from core.tests.app_methods import load_methods
from core.tests.test_ui_refresh_scheduling import Timer


class SettingsWindowActivityTests(unittest.TestCase):
    def resistance_app(self, active):
        namespace = dict(time=SimpleNamespace(monotonic=lambda: 100),
                         AppKit=Mock())
        cls = load_methods('mac_app/kvm_bridge_app.py', 'TrayApp',
                           ['_update_resistance_strip', 'refreshResistancePressure_',
                            '_stop_resistance_pressure', '_resistance_strip_active', '_sync_status_timer'], namespace)
        app = cls()
        app._resistance_pressure_timer = None
        app.control_window = SimpleNamespace(
            _settings_window_active=lambda: active, page='crossing', push_strip=Mock(value=50))
        app.control_window.push_strip.isHiddenOrHasHiddenAncestor.return_value = False
        app.controller = SimpleNamespace(crossing=SimpleNamespace(pressure_at=Mock(return_value=.5)),
                                         cfg=SimpleNamespace(crossing={'edge': 'right'}))
        return app, namespace['AppKit']

    def test_hidden_resistance_event_does_not_start_a_timer_or_draw(self):
        app, kit = self.resistance_app(False)
        app._update_resistance_strip('push', SimpleNamespace(mac_edge='right', pressure=.5))
        kit.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_.assert_not_called()
        app.control_window.push_strip.set_pressure.assert_not_called()

    def test_resistance_tick_stops_when_hidden_or_on_another_page(self):
        for active, page, hidden in ((False, 'crossing', False), (True, 'app', False), (True, 'crossing', True)):
            with self.subTest(active=active, page=page, hidden=hidden):
                app, _ = self.resistance_app(active)
                app.control_window.page = page
                app.control_window.push_strip.isHiddenOrHasHiddenAncestor.return_value = hidden
                timer = app._resistance_pressure_timer = Mock()
                app.refreshResistancePressure_(timer)
                timer.invalidate.assert_called_once()
                self.assertIsNone(app._resistance_pressure_timer)
                app.control_window.push_strip.set_pressure.assert_called_once_with(0)
                app.controller.crossing.pressure_at.assert_not_called()

    def test_close_stops_pressure_even_without_a_status_timer(self):
        app, _ = self.resistance_app(True)
        timer = app._resistance_pressure_timer = Mock()
        app._sync_status_timer(visible=False)
        timer.invalidate.assert_called_once()
        self.assertIsNone(app._resistance_pressure_timer)
        app.control_window.push_strip.set_pressure.assert_called_once_with(0)

    def test_visible_resistance_still_tracks_and_clears_on_crossing(self):
        app, kit = self.resistance_app(True)
        timer = kit.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_.return_value
        app._update_resistance_strip('push', SimpleNamespace(mac_edge='left', pressure=.5))
        self.assertIs(app._resistance_pressure_timer, timer)
        app.control_window.push_strip.set_pressure.assert_called_once_with(25, 'left')
        app._update_resistance_strip('cross', SimpleNamespace(mac_edge='left', pressure=0))
        timer.invalidate.assert_called_once()
        app.control_window.push_strip.set_pressure.assert_called_with(50, 'left', crossed=True)

    def test_mac_hidden_policy_cannot_be_overridden_by_show_hint(self):
        cls = load_methods('mac_app/kvm_bridge_app.py', 'TrayApp',
                           ['_sync_status_timer', '_stop_resistance_pressure', '_resistance_strip_active'],
                           {'ServerState': SimpleNamespace(CONNECTED='connected')})
        app = cls()
        app._quitting = False
        app.status_timer = Timer()
        app.controller = SimpleNamespace(connected=True)
        app.control_window = SimpleNamespace(
            _header_response_time=lambda: ('Peer', 17, True),
            _settings_window_active=lambda: False,
            window=SimpleNamespace(isVisible=lambda: True, isMiniaturized=lambda: False))
        app.status_timer.start()
        app._sync_status_timer(visible=True)
        self.assertFalse(app.status_timer.active, 'Lock/occlusion must win over a show hint')
        app.control_window._settings_window_active = lambda: True
        app._sync_status_timer()
        self.assertTrue(app.status_timer.active)

    def test_qt_unexposed_window_stops_and_cannot_queue_refresh(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
                           ['_sync_refresh_timer', '_request_window_refresh'], {})
        app = cls()
        app._closing = False
        app.isVisible = lambda: True
        app.isMinimized = lambda: False
        app._settings_window_active = lambda: False
        app._pairing_open = True
        app.refresh_timer = Timer()
        app.refresh_timer.start(1000)
        app._sync_refresh_timer()
        app._request_window_refresh()
        self.assertFalse(app.refresh_timer.active)

    def test_queued_qt_tick_cannot_enter_hidden_widgets(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication', ['_refresh_window'], {})
        app = cls()
        app._closing = False
        app.isVisible = lambda: True
        app.isMinimized = lambda: False
        app._settings_window_active = lambda **kwargs: False
        app._config = None
        app.clipboard_privacy = SimpleNamespace(refresh=Mock(side_effect=AssertionError('hidden widget work')))
        app._refresh_window()
        app.clipboard_privacy.refresh.assert_not_called()

    def test_mac_event_refresh_keeps_tray_and_link_work_while_locked(self):
        cls = load_methods('mac_app/kvm_bridge_app.py', 'TrayApp', ['refresh_status'], {})
        app = cls()
        app.controller = SimpleNamespace(
            refresh_display_peers=Mock(), cfg=SimpleNamespace(hide_addresses=False),
            audio_settings_changed=Mock(), crossing=SimpleNamespace(armed=False),
            redirecting=False, receiving=False, peer_label='', crossing_paused=False)
        app.control_window = SimpleNamespace(
            _settings_window_active=lambda: False,
            window=SimpleNamespace(isVisible=lambda: True, isMiniaturized=lambda: False),
            settle_presence=Mock(), note_connection=Mock(), retry_capture=Mock(),
            _tick_pinned_portal=Mock(),
            refresh=Mock(side_effect=AssertionError('locked settings refresh')))
        app.windows_input = SimpleNamespace(sync=Mock())
        app.display_watch = object()
        app.gesture_overlay = SimpleNamespace(sync=Mock())
        app.home_pill = SimpleNamespace(sync=Mock())
        app._sync_mobile_services = Mock()
        for name in ('set_menu_bar_symbol', '_refresh_tray_state', '_sync_status_timer', '_sync_background_timer'):
            setattr(app, name, Mock())
        app.tray_menu = SimpleNamespace(refresh=Mock())
        for _ in range(120):
            app.refresh_status(None)
        app.control_window.refresh.assert_not_called()
        self.assertEqual(app.windows_input.sync.call_count, 120)
        self.assertEqual(app.gesture_overlay.sync.call_count, 120)
        self.assertEqual(app.tray_menu.refresh.call_count, 120)
        self.assertEqual(app._refresh_tray_state.call_count, 120)
        self.assertEqual(app.control_window.retry_capture.call_count, 120)


class MacWindowAdapterTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(visible=True, minimised=False, occlusion=2)
        self.session = dict(kCGSSessionOnConsoleKey=1, kCGSessionLoginDoneKey=True)
        self.read_session = Mock(side_effect=lambda: self.session)
        cls = load_methods('mac_app/kvm_bridge_app.py', 'ControlWindow',
                           ['_settings_window_active', '_sync_window_activity', '_run_previews',
                            'settingsScreenLocked_', 'settingsScreenUnlocked_',
                            'windowDidChangeOcclusionState_'],
                           {'AppKit': SimpleNamespace(NSWindowOcclusionStateVisible=2),
                            'Quartz': SimpleNamespace(CGSessionCopyCurrentDictionary=self.read_session)})
        self.window = cls()
        self.window.controller = Mock()
        self.window.window = SimpleNamespace(
            isVisible=lambda: self.state['visible'], isMiniaturized=lambda: self.state['minimised'],
            occlusionState=lambda: self.state['occlusion'])
        self.window._settings_session_suspended = False
        self.window._settings_screen_locked = False
        self.window.refresh = Mock()
        self.window.refresh_activity_handler = Mock()
        self.window.page = 'design'
        # The preview widgets belong to the already built Design page (399ebd0d0).
        self.window.pages = {'design': Mock()}
        self.window.previews = Mock()
        self.window.tile_hover = Mock()
        self.window.glow_style_select = Mock()
        self.window.switch_style_select = Mock()

    def test_only_exposed_unlocked_console_window_can_run(self):
        self.assertTrue(self.window._settings_window_active())
        for key, value in (('visible', False), ('minimised', True), ('occlusion', 0)):
            with self.subTest(key=key):
                previous = self.state[key]
                self.state[key] = value
                self.assertFalse(self.window._settings_window_active())
                self.state[key] = previous
        for key, value in (('CGSSessionScreenIsLocked', True), ('kCGSSessionOnConsoleKey', False),
                           ('kCGSessionLoginDoneKey', False)):
            with self.subTest(key=key):
                previous = self.session.copy()
                self.session[key] = value
                self.assertFalse(self.window._settings_window_active())
                self.session = previous
        self.window._settings_session_suspended = True
        self.assertFalse(self.window._settings_window_active())

    def test_already_locked_start_and_failed_session_read_fail_closed(self):
        self.session['CGSSessionScreenIsLocked'] = True
        self.assertFalse(self.window._settings_window_active())
        self.session = None
        self.assertFalse(self.window._settings_window_active())
        self.read_session.side_effect = OSError('session unavailable')
        self.assertFalse(self.window._settings_window_active())

    def test_occlusion_stops_previews_and_reveal_refreshes_once(self):
        self.state['occlusion'] = 0
        self.window.windowDidChangeOcclusionState_(None)
        self.window.refresh.assert_not_called()
        self.window.previews.start.assert_not_called()
        self.window.previews.stop.assert_called_once()
        self.window.tile_hover.stop.assert_called_once()
        self.window.glow_style_select.set_active.assert_called_once_with(False)
        self.window.refresh_activity_handler.assert_called_once_with(visible=False)
        self.state['occlusion'] = 2
        self.window.windowDidChangeOcclusionState_(None)
        self.window.windowDidChangeOcclusionState_(None)
        self.window.refresh.assert_called_once()
        self.window.refresh_activity_handler.assert_called_with(visible=True)
        self.window.previews.start.assert_called()

    def test_lock_notification_wins_over_a_stale_unlocked_query(self):
        self.window.settingsScreenLocked_(None)
        self.window.refresh.assert_not_called()
        self.window.previews.start.assert_not_called()
        self.window.refresh_activity_handler.assert_called_with(visible=False)
        self.window.settingsScreenUnlocked_(None)
        self.window.refresh.assert_called_once()
        self.window.refresh_activity_handler.assert_called_with(visible=True)


class QtWindowHandle:
    def __init__(self, is_exposed):
        self.isExposed = is_exposed
        self.installEventFilter = Mock()


class QtWindowAdapterTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(visible=True, minimised=False, exposed=True, desktop='Default')
        self.native = SimpleNamespace(input_desktop_name=Mock(side_effect=lambda: self.state['desktop']))
        method_names = ['_settings_window_active', '_sync_window_activity',
                        '_sync_same_undo_timer', '_run_previews']
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
                           method_names,
                           {'QWindow': QtWindowHandle, '_NATIVE_PLATFORM': 'win32', 'secure_desktop_win': self.native,
                            'math': math})
        self.window = cls()
        self.window._closing = False
        self.window.isVisible = lambda: self.state['visible']
        self.window.isMinimized = lambda: self.state['minimised']
        handle = QtWindowHandle(lambda: self.state['exposed'])
        self.window.windowHandle = lambda: handle
        self.window.refresh_timer = Timer()
        self.window.same_undo = settings_sync.UndoSlot(clock=lambda: 100)
        self.window.same_undo_timer = Timer()
        self.window._refresh_settings_from_disk = Mock()
        self.window._refresh_window = Mock()
        self.window.tile_hover = Mock()
        self.window.preview_loop = Mock()
        self.window.glow_style_choice = Mock()
        self.window.switch_style_choice = Mock()
        self.window._inspector_source = self.window._page = 'design'

    def test_exposure_and_secure_desktop_are_both_required(self):
        self.assertTrue(self.window._settings_window_active())
        for key, value in (('visible', False), ('minimised', True), ('exposed', False),
                           ('desktop', 'Winlogon'), ('desktop', None)):
            with self.subTest(key=key, value=value):
                previous = self.state[key]
                self.state[key] = value
                self.assertFalse(self.window._settings_window_active())
                self.state[key] = previous
        self.window.windowHandle = lambda: None
        self.assertFalse(self.window._settings_window_active())
        self.window.windowHandle = lambda: object()
        self.assertFalse(self.window._settings_window_active(require_exposed=False))

    def test_secure_desktop_query_failure_does_no_ui_work(self):
        self.native.input_desktop_name.side_effect = OSError('not available')
        self.window._sync_window_activity()
        self.window._refresh_window.assert_not_called()

    def test_lock_before_first_activity_callback_stops_existing_preview(self):
        self.window.refresh_timer.start(1000)
        self.state['desktop'] = 'Winlogon'
        self.window._sync_window_activity()
        self.assertFalse(self.window.refresh_timer.active)
        self.window.preview_loop.run.assert_called_once_with(False)

    def test_reopen_resets_observation_before_starting_visible_previews(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication', ['showEvent'],
                           {'QWindow': QtWindowHandle,
                            'super': lambda: SimpleNamespace(showEvent=lambda event: None)})
        app = self.window
        app._settings_was_active = False
        app._refresh_mobile_page_if_visible = Mock()
        app._select_page = Mock()
        app._collapse_page_sections = Mock()
        cls.showEvent(app, SimpleNamespace(spontaneous=lambda: False))
        app._select_page.assert_called_once_with(app._page)
        app._collapse_page_sections.assert_called_once_with()
        self.assertIsNone(app._settings_was_active)
        app.windowHandle().installEventFilter.assert_called_once_with(app)
        self.state['desktop'] = 'Winlogon'
        app.refresh_timer.start(1000)
        app._sync_window_activity()
        self.assertFalse(app.refresh_timer.active)
        app.preview_loop.run.assert_called_with(False)

    def test_lock_stops_timer_and_previews_unlock_refreshes_once(self):
        self.window.same_undo.offer('crossing', {})
        self.window._sync_window_activity()
        self.assertTrue(self.window.same_undo_timer.isActive())
        self.window._refresh_window.reset_mock()
        self.window.refresh_timer.start(1000)
        self.state['desktop'] = 'Winlogon'
        self.window._sync_window_activity()
        self.assertFalse(self.window.refresh_timer.active)
        self.assertFalse(self.window.same_undo_timer.isActive())
        self.window.preview_loop.run.assert_called_with(False)
        self.window.tile_hover.stop.assert_called_once()
        self.window.glow_style_choice.stop_showcase.assert_called_once()
        self.state['desktop'] = 'Default'
        self.window._sync_window_activity()
        self.window._sync_window_activity()
        self.window._refresh_window.assert_called_once()
        self.window.preview_loop.run.assert_called_with(True)
        self.assertTrue(self.window.same_undo_timer.isActive())

    def test_linux_uses_qt_exposure_without_windows_calls(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
                           ['_settings_window_active'], {'QWindow': QtWindowHandle, '_NATIVE_PLATFORM': 'linux'})
        self.assertTrue(cls._settings_window_active(self.window))
        self.state['exposed'] = False
        self.assertFalse(cls._settings_window_active(self.window))
        self.native.input_desktop_name.assert_not_called()

    def test_locked_qt_background_tick_keeps_crossing_and_tray(self):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication', ['_check_full_screen'],
                           {'_NATIVE_PLATFORM': 'win32'})
        self.state['desktop'] = 'Winlogon'
        app = self.window
        app._config = SimpleNamespace(hold_full_screen=False, own_screens_hold_full_screen=False)
        app.sender = SimpleNamespace(full_screen_app=None, set_local_full_screen=Mock(),
                                     check_display_peer_viewers=Mock())
        app._tick_pinned_portal = Mock()
        app._sync_mobile_services = Mock()
        app._refresh_crossing_exclusion_status = Mock()
        app._refresh_tray_state = Mock()
        app._find_late_tray = Mock()
        app._follow_session = Mock()
        app._request_window_refresh = Mock()
        app.config_path = Path('/synthetic/settings.json')
        app.settings_watcher = SimpleNamespace(files=lambda: [], directories=lambda: [str(app.config_path.parent)])
        cls._check_full_screen(app)
        app._tick_pinned_portal.assert_called_once()
        app.sender.set_local_full_screen.assert_called_once_with(False)
        app._refresh_tray_state.assert_called_once()
        app._refresh_window.assert_not_called()
        app._sync_mobile_services.assert_not_called()
