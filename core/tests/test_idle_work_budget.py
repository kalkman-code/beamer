"""Synthetic work budgets for real adapter methods, without importing GUI frameworks.

The AST loader follows test_virtual_desktops_mac: only the selected Python functions
execute. Native callback registration and installed widgets need separate qualification.
"""
import ast
import copy
import json
import logging
import queue
import threading
import time
import tracemalloc
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core.receiver import PeerBook
from core.return_edge import Rect
from core.file_transfer import FileTransfers
from core.tests.test_ui_refresh_scheduling import Timer
from tools import measure_idle_resources as probe

ROOT = Path(__file__).resolve().parents[2]


def load_functions(path, names, namespace, owner=None):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    body = tree.body if owner is None else next(
        node.body for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner)
    selected = [node for node in body if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    for node in selected:
        node.decorator_list = []
    from core import feature_flags
    namespace.setdefault('feature_flags', feature_flags)
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(ROOT / path), 'exec'), namespace)
    return namespace


class IdleWorkBudget(unittest.TestCase):
    def test_mac_probe_uses_current_status_callbacks_and_logical_visibility(self):
        pending = []
        methods = load_functions('mac_app/kvm_bridge_app.py',
            {'refresh_status', '_sync_status_timer', '_sync_mobile_services',
             'request_status_refresh', '_deliver_status_refresh'}, dict(
                mobile_access=SimpleNamespace(paired=lambda settings: False),
                AppHelper=SimpleNamespace(callAfter=pending.append)), 'TrayApp')
        for name in ('set_menu_bar_symbol', '_refresh_tray_state', '_sync_background_timer'):
            methods[name] = lambda *args: None
        app = SimpleNamespace(TrayApp=SimpleNamespace(**methods))
        for mode in ('hidden', 'shown'):
            with self.subTest(mode=mode):
                refreshed = []
                window = SimpleNamespace(refresh=lambda: refreshed.append(True),
                    settle_presence=lambda: None, note_connection=lambda: None,
                    _tick_pinned_portal=lambda: None,
                    retry_capture=lambda: None, _header_response_time=lambda: ('Peer', 17, True))
                controller = SimpleNamespace(cfg=SimpleNamespace(hide_addresses=False),
                    refresh_display_peers=lambda **kwargs: None, audio_settings_changed=lambda: None,
                    crossing=SimpleNamespace(armed=False), redirecting=False, receiving=False,
                    crossing_paused=False, peer_label=None, input_ready=True)
                tray = probe.mac_tray_fixture(app, window, controller,
                    SimpleNamespace(current=lambda: {}), SimpleNamespace(sync=lambda cfg: None),
                    logging.getLogger('idle-probe-test'), lambda _: SimpleNamespace(refresh=mock.Mock()), mode)
                tray.status_timer = Timer()
                tray.status_timer.start()
                for _ in range(100):
                    tray.request_status_refresh()
                self.assertEqual(len(pending), 1)
                pending.pop()()
                self.assertEqual(len(refreshed), int(mode == 'shown'))
                tray.tray_menu.refresh.assert_called_once_with()
                self.assertEqual(tray.status_timer.is_alive(), mode == 'shown')
                self.assertFalse(tray._status_refresh_pending)
                if mode == 'hidden':
                    self.assertFalse(window._settings_window_active())
                else:
                    self.assertTrue(window._settings_window_active())

    def test_resource_budget_rejects_nonfinite_or_missing_measurements(self):
        row = dict(mode='hidden', duration_seconds=600, cpu_one_core_percent=.1,
                   rss_start_bytes=100, rss_end_bytes=101, rss_max_bytes=102,
                   counts={'window_refreshes': 0}, settings_active=False,
                   visibility_samples=[False], visibility_events=[])
        report = dict(platform='darwin', backend='mac', results=[row])
        limits = {'darwin/mac': dict(min_seconds=599, cpu_one_core_percent=.5,
                                    rss_max_bytes=512, rss_growth_bytes=8, window_refreshes=0)}
        self.assertEqual(probe.budget_failures(report, limits), [])
        for field in ('duration_seconds', 'cpu_one_core_percent', 'rss_max_bytes', 'rss_end_bytes'):
            for value in (float('nan'), float('-inf'), None, True):
                with self.subTest(field=field, value=value):
                    changed = {**row, field: value}
                    self.assertTrue(probe.budget_failures({**report, 'results': [changed]}, limits))
        for counts in ({}, {'window_refreshes': float('nan')}, {'window_refreshes': -1}):
            with self.subTest(counts=counts):
                self.assertTrue(probe.budget_failures(
                    {**report, 'results': [{**row, 'counts': counts}]}, limits))

    def test_transfer_worker_has_no_idle_wakeup_but_keeps_active_deadlines(self):
        for state, timeout in ((None, None), ('complete', None), ('awaiting_accept', 1)):
            worker = FileTransfers.__new__(FileTransfers)
            worker._lock, worker._closed = threading.RLock(), False
            worker._local, worker._queue = {}, queue.Queue()
            worker._states = {} if state is None else {'one': dict(
                id='one', state=state, event=threading.Event(), last_sent=time.monotonic(),
                direction='receive', accepted=False, offered_at=time.monotonic())}
            worker._cleanup = lambda _: None
            waits = []
            def wait(timeout=None):
                waits.append(timeout)
                worker._closed = True
            worker._wake = SimpleNamespace(clear=lambda: None, wait=wait)
            worker._run()
            self.assertEqual(waits, [timeout])

    def test_mac_background_deadlines_survive_a_hidden_window(self):
        tick = load_functions('mac_app/kvm_bridge_app.py', {'_background_tick'}, {}, 'TrayApp')['_background_tick']
        portal_ticks = []
        tray = SimpleNamespace(control_window=SimpleNamespace(retry_capture=mock.Mock(),
                                                            _tick_pinned_portal=lambda: portal_ticks.append(True)),
            controller=SimpleNamespace(input_ready=True, full_screen_app=None), display_watch=object(),
            measure_notch=mock.Mock(), request_status_refresh=mock.Mock(), check_full_screen=mock.Mock(),
            _sync_mobile_services=mock.Mock(), _sync_background_timer=mock.Mock())
        tick(tray, None)
        self.assertEqual(portal_ticks, [True])
        tray.check_full_screen.assert_called_once_with(None)
        tray.measure_notch.assert_not_called()
        tray.control_window.retry_capture.assert_not_called()
        tray.request_status_refresh.assert_not_called()

    def test_mac_hidden_ticks_do_not_refresh_the_window_or_measure_screens(self):
        methods = load_functions('mac_app/kvm_bridge_app.py', {'refresh_status', '_sync_status_timer'},
                                 {}, 'TrayApp')
        noop = lambda *args: None
        for visible, minimised in ((False, False), (True, True)):
            window = SimpleNamespace(window=SimpleNamespace(isVisible=lambda: visible, isMiniaturized=lambda: minimised),
                _settings_window_active=lambda: visible and not minimised,
                settle_presence=noop, note_connection=noop, retry_capture=mock.Mock(), refresh=mock.Mock(),
                _tick_pinned_portal=noop)
            tray = SimpleNamespace(controller=SimpleNamespace(cfg=SimpleNamespace(hide_addresses=False),
                crossing=SimpleNamespace(armed=False), redirecting=False, receiving=False,
                peer_label=None, crossing_paused=False, audio_settings_changed=noop,
                refresh_display_peers=mock.Mock()), windows_input=SimpleNamespace(sync=noop),
                control_window=window, display_watch=object(), measure_notch=mock.Mock(),
                gesture_overlay=SimpleNamespace(sync=noop), home_pill=SimpleNamespace(sync=noop),
                set_menu_bar_symbol=noop, tray_menu=SimpleNamespace(refresh=noop), _refresh_tray_state=noop,
                _sync_mobile_services=mock.Mock(), _sync_background_timer=mock.Mock())
            tray._quitting = False
            tray.status_timer = Timer()
            tray.status_timer.start()
            tray._sync_status_timer = methods['_sync_status_timer'].__get__(tray)
            for _ in range(150):
                methods['refresh_status'](tray, None)
            self.assertEqual(window.refresh.call_count, 0)
            self.assertEqual(tray.measure_notch.call_count, 0)
            self.assertEqual(window.retry_capture.call_count, 150)
            self.assertEqual(tray.controller.refresh_display_peers.call_count, 150)
            tray.controller.refresh_display_peers.assert_called_with(observe=True)
            self.assertFalse(tray.status_timer.is_alive())
            self.assertEqual(tray.status_timer.starts, 1)

    def test_hidden_and_minimised_qt_ticks_do_no_work(self):
        refresh = load_functions('win_app/kvm_bridge_win.py', {'_refresh_window'}, {}, 'WindowsApplication')['_refresh_window']
        for visible, minimised in ((False, False), (True, True)):
            window = SimpleNamespace(_closing=False, isVisible=lambda: visible, isMinimized=lambda: minimised,
                _settings_window_active=lambda **_: visible and not minimised,
                mobile=SimpleNamespace(update_devices=lambda: self.fail('hidden UI tick touched mobile state')))
            for _ in range(240):  # Windows and Linux: 60 seconds at the old 250 ms cadence.
                refresh(window)

    def test_mac_refresh_snapshot_has_no_deepcopies_and_notices_mutation(self):
        key = load_functions('mac_app/kvm_bridge_app.py', {'_refresh_inputs'},
            dict(json=json, Quartz=SimpleNamespace(CGPreflightScreenCaptureAccess=lambda: True)), 'ControlWindow')['_refresh_inputs']
        settings = dict(peers=[dict(name='one')], zones=[])
        controller = SimpleNamespace(cfg=SimpleNamespace(crossing={'methods': ['edge']}),
            input_ready=True, input_error=None, redirecting=False, waking=False, can_wake=False,
            windows_locked=False, round_trip_ms=None, notch_range=None, desk_last_heard={}, desk_link_times={},
            crossing_capable=lambda: {'one'}, crossing_display_map=lambda: {'0': Rect(0, 0, 100, 100)})
        pages = {'overview': object()}
        window = SimpleNamespace(controller=controller, settings_store=SimpleNamespace(current=lambda: settings),
            pages=pages, granted_at_launch=True, _crossing_state_args=lambda: (True, False), chosen_peer='one', viewed_machine='self',
            wide=True, _design_peer_caps=lambda: {'one': ['settings']}, _design_states={},
            _peer_too_old=lambda: False, panel=SimpleNamespace(shortcut_destination=lambda: 'last'),
            # 9af622f8a reads the Screen Recording grant through ControlWindow._grant, once per refresh.
            _grant=lambda name: name == 'screen_recording',
            _listen_fault=lambda: None,
            _audio_permissions_available=lambda: False,
            _audio_permission_state=lambda _name: 'ready')
        args = (window, 'idle', (), ('one', None, False), True, True, True, ('Ready', 'ready', False), True)
        before = key(*args)
        with mock.patch.object(copy, 'deepcopy', wraps=copy.deepcopy) as copies:
            for _ in range(150):
                self.assertEqual(key(*args), before)
        self.assertEqual(copies.call_count, 0)
        settings['peers'][0]['name'] = 'two'
        self.assertNotEqual(key(*args), before)
        before = key(*args)
        controller.cfg.crossing['methods'].append('notch')
        self.assertNotEqual(key(*args), before)
        before = key(*args)
        pages['crossing'] = object()  # A lazily built page needs the live state on its first tick.
        self.assertNotEqual(key(*args), before)

    def test_screen_queries_are_event_driven_and_release_the_callback(self):
        namespace = load_functions('mac_app/desktop_mac.py', {'_DisplayWatch', '_read_display_ids'}, dict(
            threading=threading, Rect=Rect, MAX_DISPLAYS=16, logging=logging))
        self.assertTrue('_DisplayWatch' in namespace, 'screen queries need a registered invalidation source')
        width = [100]
        callbacks, removed, changes = [], [], []
        quartz = SimpleNamespace(kCGDisplayBeginConfigurationFlag=1,
            CGDisplayRegisterReconfigurationCallback=lambda cb, context: callbacks.append(cb) or 0,
            CGDisplayRemoveReconfigurationCallback=lambda cb, context: removed.append(cb) or 0,
            CGGetActiveDisplayList=mock.Mock(return_value=(0, [7], 1)),
            CGGetOnlineDisplayList=mock.Mock(return_value=(0, [7], 1)),
            CGDisplayBounds=mock.Mock(side_effect=lambda _: SimpleNamespace(
                origin=SimpleNamespace(x=0, y=0), size=SimpleNamespace(width=width[0], height=80))))
        watch = namespace['_DisplayWatch'](quartz, lambda: changes.append(True))
        for _ in range(150):
            self.assertEqual(watch.monitors(), [Rect(0, 0, 100, 80)])
        self.assertEqual(quartz.CGGetActiveDisplayList.call_count, 1)
        self.assertEqual(quartz.CGDisplayBounds.call_count, 1)
        callbacks[0](7, 1, None)
        self.assertEqual(changes, [])
        width[0] = 200
        callbacks[0](7, 2, None)
        self.assertEqual(watch.monitors(), [Rect(0, 0, 200, 80)])
        self.assertEqual(changes, [True])
        self.assertEqual(quartz.CGDisplayBounds.call_count, 2)
        watch.stop()
        watch.stop()
        self.assertEqual(len(removed), 1)

    def test_listener_key_has_zero_deepcopies_and_detects_in_place_zone_changes(self):
        held = load_functions('mac_app/windows_input.py', {'_held'}, dict(json=json), 'WindowsInput')['_held']
        data = dict(peers=[dict(id='peer', token='synthetic', side='left', allow_drive=True)],
                    zones=[dict(peer='peer', edge='left', span=[0, 1])])
        listener = SimpleNamespace(_controller=SimpleNamespace(book=PeerBook(lambda: data, lambda _: None)))
        before = held(listener)
        with mock.patch.object(copy, 'deepcopy', wraps=copy.deepcopy) as copies:
            tracemalloc.start()
            try:
                for _ in range(150):  # 60 idle seconds at the Mac's 400 ms cadence.
                    self.assertEqual(held(listener), before)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
        self.assertEqual(copies.call_count, 0)
        self.assertLess(peak, 128 * 1024)
        print(f'idle budget: 60 simulated seconds, 150 listener keys, deepcopies=0, peak_bytes={peak}')
        data['zones'][0]['span'][1] = .5
        self.assertNotEqual(held(listener), before)
        changed = held(listener)
        data['peers'][0]['allow_drive'] = False
        self.assertNotEqual(held(listener), changed)

    def test_clipboard_preferences_copy_only_the_mutable_exclusions(self):
        method = load_functions('mac_app/settings_store.py', {'clipboard_settings'}, dict(
            copy=copy, CLIPBOARD_DEFAULTS=dict(clipboard_send_enabled=True,
                clipboard_receive_enabled=True, clipboard_excluded_apps=[])), 'SettingsStore')['clipboard_settings']
        data = dict(clipboard_send_enabled=True, clipboard_receive_enabled=False, clipboard_excluded_apps=['one'])
        store = SimpleNamespace(lock=threading.RLock(), current=lambda: data)
        with mock.patch.object(copy, 'deepcopy', wraps=copy.deepcopy) as copies:
            for _ in range(150):
                prefs = method(store)
        self.assertEqual(copies.call_count, 0)
        prefs['excluded_apps'].append('two')
        self.assertEqual(data['clipboard_excluded_apps'], ['one'])


if __name__ == '__main__':
    unittest.main()
