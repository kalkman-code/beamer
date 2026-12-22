"""The Qt periodic clock services diagnostics; explicit events still request full UI work."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core import crossing_gate
from core.tests.app_methods import load_methods
from core.tests.test_ui_refresh_scheduling import Timer


class IdleDiagnosticClockTests(unittest.TestCase):
    def window(self, interval=1000):
        cls = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
            ['_refresh_window_tick', '_refresh_window', '_hide_addresses', '_refresh_crossing_exclusion_status'],
            dict(theme=SimpleNamespace(state_tone=lambda _state: 'signal'), LOGGER=Mock(),
                 crossing_gate=crossing_gate))
        window = cls()
        window._closing = False
        window._settings_window_active = lambda **_kwargs: True
        window._status_lock = threading.RLock()
        window._status = SimpleNamespace(value='connected')
        window._status_detail = 'Linked'
        window._clock_state = (window._status, window._status_detail)
        window._page = 'features'
        window._pairing_open = False
        window.refresh_timer = Timer()
        window.refresh_timer.start(interval)
        window.files = SimpleNamespace(snapshot=lambda: [])
        window._refresh_response_time = Mock()
        window._sync_refresh_timer = Mock()
        window.clipboard_privacy = SimpleNamespace(refresh=Mock())
        window.files_page = SimpleNamespace(refresh=Mock())
        window._file_peer_caps = lambda **_kwargs: {}
        window._peer_entries = []
        window._refresh_peer_states = Mock()
        window._refresh_pairing = Mock()
        window._show_same = Mock(side_effect=RuntimeError('full page refresh reached'))
        window._config = SimpleNamespace(hide_addresses=False)
        return window

    def test_idle_periodic_tick_updates_response_without_entering_page_work(self):
        window = self.window()
        window._refresh_window_tick()
        window._refresh_response_time.assert_called_once_with(window._status, 'signal', 'Linked')
        window._show_same.assert_not_called()
        window._sync_refresh_timer.assert_called_once()

    def test_explicit_event_and_changed_status_still_enter_full_page_work(self):
        for event, changed in ((True, False), (False, True)):
            with self.subTest(event=event, changed=changed):
                window = self.window(0 if event else 1000)
                if changed:
                    window._status_detail = 'Changed by the receiver'
                window._refresh_window_tick()
                window._show_same.assert_called_once()
                window._sync_refresh_timer.assert_called_once()

    def test_pairing_transfers_and_runtime_pages_keep_their_periodic_work(self):
        for reason in ('pairing', 'transfer', 'audio', 'mobile', 'app-beam', 'crossing', 'transfers'):
            with self.subTest(reason=reason):
                window = self.window()
                if reason == 'pairing':
                    window._pairing_open = True
                elif reason == 'transfer':
                    window.files.snapshot = lambda: [{'state': 'preparing'}]
                else:
                    window._page = reason
                window._refresh_window_tick()
                window._show_same.assert_called_once()

    def test_periodic_metrics_and_terminal_transfer_status_are_not_frozen(self):
        window = self.window()
        window.files.snapshot = lambda: [{'state': 'complete'}]
        window._refresh_window_tick()
        window._refresh_peer_states.assert_called_once()
        window.files_page.refresh.assert_called_once()
        window.clipboard_privacy.refresh.assert_called_once()

    def test_failed_event_refresh_is_retried_by_the_periodic_clock(self):
        window = self.window(0)
        window._refresh_window_tick()
        window._show_same.assert_called_once()
        window._show_same.reset_mock()
        window.refresh_timer.start(1000)
        window._refresh_window_tick()
        window._show_same.assert_called_once()
