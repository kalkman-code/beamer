"""Native-free checks of the visible Mobile pairing clock."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import feature_flags
from core.tests.app_methods import load_methods


class Timer:
    def __init__(self):
        self.active = False

    def is_alive(self):
        return self.active

    def start(self):
        self.active = True

    def stop(self):
        self.active = False


@patch.object(feature_flags, "PHONE_FEATURES", True)
class MobilePairingClockTests(unittest.TestCase):
    def test_live_mobile_pairing_keeps_visible_clock_running(self):
        cls = load_methods('mac_app/kvm_bridge_app.py', 'TrayApp', ['_sync_status_timer'], {
            'ServerState': SimpleNamespace(CONNECTED='connected')})
        window_type = load_methods('mac_app/kvm_bridge_app.py', 'ControlWindow',
                                   ['_phone_pairing_live'], {})
        tray = cls()
        tray._quitting = False
        tray.status_timer = Timer()
        tray.controller = SimpleNamespace(
            connected=False, input_ready=True,
            book=SimpleNamespace(read=lambda: [{'id': 'synthetic-offline-peer'}]),
            file_transfers=SimpleNamespace(snapshot=lambda: []))
        tray.windows_input = SimpleNamespace(state='waiting')
        window = tray.control_window = window_type()
        window._settings_window_active = lambda: True
        window._header_response_time = lambda: ('—', None, False)
        window.panel = SimpleNamespace(open=False, service=object())
        # The timer can run before the Mobile page has been built (399ebd0d0).
        window.pages = {}
        tray._sync_status_timer()
        self.assertFalse(tray.status_timer.active)

        window.pages['mobile'] = object()
        window.mobile_workbench = SimpleNamespace(pairing=SimpleNamespace(live=True, opened=True))
        tray._sync_status_timer()
        self.assertTrue(tray.status_timer.active)
        window.mobile_workbench.pairing.live = False
        tray._sync_status_timer()
        self.assertFalse(tray.status_timer.active)

    def test_opening_pairing_requests_a_status_refresh(self):
        cls = load_methods('mac_app/mobile_page.py', 'MobilePage', ['open_pairing'], {})
        page = cls()
        ledger = SimpleNamespace(select=Mock())
        refresh = Mock()
        page.app = SimpleNamespace(
            panel=SimpleNamespace(open=False, stop_showing=Mock()),
            capability_ledgers={'mobile': ledger},
            refresh_activity_handler=refresh)
        page.pairing = SimpleNamespace(open=Mock(), opened=False)
        page.pairing_service = object()
        page._refresh_pairing_cards = Mock()
        page.open_pairing()
        refresh.assert_called_once_with(visible=True)
        del page.app.refresh_activity_handler
        page.open_pairing()


if __name__ == '__main__':
    unittest.main()
