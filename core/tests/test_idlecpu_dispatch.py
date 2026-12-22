"""Exercise timer dispatch from production source without loading AppKit."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import crossing_gate, readiness
from core.tests.test_idle_work_budget import load_functions


class IdleCpuDispatchTests(unittest.TestCase):
    def test_visible_tick_refreshes_only_the_selected_settings_page(self):
        # 9af622f8a split refresh() into a wrapper that holds one refresh's privacy-grant reads and
        # _refresh(), which does the page work, so both run here along with the grant reader.
        methods = load_functions('mac_app/kvm_bridge_app.py', {'refresh', '_refresh', '_grant'}, dict(
            link_state=SimpleNamespace(describe=lambda _controller: 'connected'),
            crossing_gate=crossing_gate,
            readiness=readiness, mobile_onboarding=mock.Mock(), accessibility_granted=lambda: True,
            post_event_granted=lambda: True, input_monitoring_granted=lambda: True), 'ControlWindow')
        refresh = methods['refresh']
        for page in ('crossing', 'features', 'design', 'app'):
            with self.subTest(page=page):
                window = mock.Mock(page=page, _refresh_key='unchanged', _refresh_grants=None)
                window._refresh = lambda timed=False, window=window: methods['_refresh'](window, timed=timed)
                window._grant = lambda name, window=window: methods['_grant'](window, name)
                window.controller.redirecting = False
                window.controller.excluded_crossing_app = None
                window.controller.input_capture_state.return_value = (True, '')
                window._refresh_inputs.return_value = 'unchanged'
                # Pages build lazily; only the page on show exists, so Transfers polling stays off.
                window.pages = {page: mock.Mock()}
                window.capability_ledgers = {key: mock.Mock() for key in ('crossing', 'features', 'app')}
                refresh(window)
                for key, ledger in window.capability_ledgers.items():
                    self.assertEqual(ledger.refresh.call_count, int(key == page))
                window.retry_capture.assert_called_once()

    def test_selecting_a_page_refreshes_states_before_the_next_timer(self):
        methods = load_functions('mac_app/kvm_bridge_app.py', {'_select_page', '_collapse_page_disclosures'}, dict(
            pages=SimpleNamespace(footer=lambda _key: 'footer'), tr=lambda text: text,
            AppKit=SimpleNamespace(NSApp=lambda: SimpleNamespace(setActivationPolicy_=lambda _policy: None),
                                   NSLayoutConstraint=SimpleNamespace(deactivateConstraints_=mock.Mock()),
                                   NSView=type("NSView", (), {}))),
            'ControlWindow')
        select = methods['_select_page']
        select.__globals__['pages'].page_for_destination = lambda key: key
        window = mock.Mock(page='app', wide=True)
        # The page's grouped details rows close inside the shared collapse helper, so the real one runs.
        window._collapse_page_disclosures = lambda key, previous=None: methods['_collapse_page_disclosures'](
            window, key, previous)
        window.page_disclosures = {}
        window.panel.directions_open = None
        disclosure = mock.Mock()
        window.grouped_disclosures = {'features': (disclosure,)}
        window.pages = {key: mock.Mock() for key in ('app', 'features')}
        window._page_text = {key: key for key in ('app', 'features')}
        window._visited_pages = {'app'}
        # The page host is an NSStackView: only the page on show is arranged.
        window.page_host.arrangedSubviews.return_value = [window.pages['app']]
        window.window.firstResponder.return_value = None
        window.design_stage_host.superview.return_value = None
        window.crossing_stage_host.superview.return_value = None
        window.crossing_ledger.rows = {}
        ledger = mock.Mock(selected='input-mode', capabilities=[('input-mode', 'Input mode')])
        window.capability_ledgers = {'features': ledger}
        select(window, 'features')
        window.window.recalculateKeyViewLoop.assert_called_once_with()
        ledger.refresh.assert_called_once_with()
        disclosure.set_open.assert_called_once_with(False)
        self.assertEqual(window.page, 'features')

    def test_all_portal_poll_paths_skip_hidden_settings_and_keep_file_service(self):
        methods = load_functions('mac_app/kvm_bridge_app.py',
            {'_tick_pinned_portal', '_refresh_files', '_refresh_pinned_portal_settings'},
            dict(Path=Path, tr=lambda text: text, N_=lambda text: text), 'ControlWindow')
        native = SimpleNamespace(PinnedPortalTarget=mock.Mock())
        for caller in ('_tick_pinned_portal', '_refresh_files'):
            for visible, minimised, hidden, expected in (
                    (False, False, False, 0), (True, True, False, 0),
                    (True, False, True, 0), (True, False, False, 1)):
                with self.subTest(caller=caller, visible=visible, minimised=minimised, hidden=hidden):
                    window = mock.Mock()
                    window._refresh_pinned_portal_settings = methods[
                        '_refresh_pinned_portal_settings'].__get__(window)
                    window._pinned_portal_config.return_value = {'enabled': False, 'receive_enabled': False}
                    window.window.isVisible.return_value = visible
                    window.window.isMiniaturized.return_value = minimised
                    window._settings_window_active.return_value = visible and not minimised
                    window.pinned_portal_settings.view.isHiddenOrHasHiddenAncestor.return_value = hidden
                    window.settings_store.current.return_value = {}
                    window.controller.file_peers.return_value = ()
                    window._files_peer_choices = window._files_structure = ()
                    window.files_send_buttons = []
                    window.controller.file_transfers.snapshot.return_value = []
                    with mock.patch.dict(sys.modules, {'pinned_portal_mac': native}):
                        methods[caller](window)
                    if caller == '_tick_pinned_portal':
                        window.controller.pinned_portal_target.refresh.assert_called_once_with()
                        window.controller.pinned_portal_target.received.assert_called_once_with([])
                    self.assertEqual(window.pinned_portal_settings.refresh.call_count, expected)


if __name__ == '__main__':
    unittest.main()
