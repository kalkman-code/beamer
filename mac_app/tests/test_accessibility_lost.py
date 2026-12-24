from types import SimpleNamespace
from unittest import mock

from mac_app.tests.test_machines_panel import Base
from mac_app.tests.test_window_geometry import kvm_bridge_app

from core.receiver import ServerState
import windows_input as inbound


class AccessibilityLostTests(Base):
    def setUp(self):
        super().setUp()
        self.access = True
        self.reads = []
        self.enterContext(mock.patch.object(kvm_bridge_app, "accessibility_granted",
                                            side_effect=lambda: self.reads.append(1) or self.access))
        self.enterContext(mock.patch.object(kvm_bridge_app, "input_monitoring_granted", return_value=True))
        self.now = 1000.0
        self.enterContext(mock.patch.object(kvm_bridge_app.time, "monotonic", side_effect=lambda: self.now))
        self.enterContext(mock.patch.object(kvm_bridge_app.AppHelper, "callAfter",
                                            side_effect=lambda function, *args: function(*args)))
        self.server = mock.Mock(listening_port=24820)
        self.server.links.return_value = set()
        self.server.owner = None
        self.window.windows_input = SimpleNamespace(server=self.server, listen_fault="", state=ServerState.WAITING,
                                                    peer_settings=None)
        self.controller = self.window.controller
        self.controller.event_tap = object()
        self.controller.input_error = None
        self.controller._force_local = mock.Mock()
        self.controller.quartz = mock.Mock()
        self.window._capture_grants = (True, True)
        self.window._grants_read_at = self.now
        self.window._remote_grant = True
        self.window._remote_grant_read_at = self.now

    def test_the_quiet_check_notices_within_thirty_seconds_and_reads_no_more_often(self):
        self.assertTrue(self.controller.input_ready)
        self.access = False
        self.window.retry_capture()
        self.assertEqual(self.reads, [])
        self.now += kvm_bridge_app.GRANT_CHECK_SECONDS
        self.window.retry_capture()
        self.assertEqual(self.window._capture_grants, (False, True))
        self.controller._force_local.assert_called_once()
        self.server.input_permission_changed.assert_called_once_with()
        self.assertFalse(self.window.receives_input())

    def test_another_computers_input_finds_it_within_two_seconds(self):
        self.access = False
        self.assertTrue(self.window.receives_input())
        self.now += kvm_bridge_app.REMOTE_GRANT_CHECK_SECONDS
        self.assertFalse(self.window.receives_input())
        self.assertEqual(self.window._capture_grants, (False, True))
        self.server.input_permission_changed.assert_called_once_with()
        reads = len(self.reads)
        for _ in range(50):
            self.assertFalse(self.window.receives_input())
        self.assertEqual(len(self.reads), reads)

    def test_switched_on_again_it_accepts_input_and_wakes_a_disabled_tap(self):
        self.access = False
        self.now += 30
        self.window.retry_capture()
        self.access = True
        self.now += 2
        tap = self.controller.quartz
        tap.CGEventTapIsEnabled.return_value = False
        tap.CGEventTapEnable.side_effect = lambda *_: setattr(tap.CGEventTapIsEnabled, "return_value", True)
        self.assertTrue(self.window.receives_input())
        self.assertEqual(self.window._capture_grants, (True, True))
        self.controller.quartz.CGEventTapEnable.assert_called_with(self.controller.event_tap, True)

    def test_a_port_in_use_is_shown_on_readiness_and_clears(self):
        self.window._select_page("readiness")
        sentence = "Another app is using port 24820. Close that app. Beamer will try again."
        self.window.windows_input.listen_fault = sentence
        self.window.refresh()
        self.assertEqual((self.window.state_word.text, self.window.state_detail.text), ("Not listening", sentence))
        self.assertFalse(self.window.state_detail.view.isHiddenOrHasHiddenAncestor())
        self.window.windows_input.listen_fault = ""
        self.window.refresh()
        self.assertNotEqual(self.window.state_detail.text, sentence)

    def test_only_a_listener_that_is_not_up_counts_as_a_port_fault(self):
        for state, port, expected in ((ServerState.ERROR, None, "busy"), (ServerState.ERROR, 24820, ""),
                                      (ServerState.WAITING, None, "")):
            wire = SimpleNamespace(state=state, detail="busy", server=SimpleNamespace(listening_port=port))
            self.assertEqual(inbound.WindowsInput.listen_fault.fget(wire), expected)
