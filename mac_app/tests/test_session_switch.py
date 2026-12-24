import unittest
from types import SimpleNamespace
from unittest import mock

import bridge
from bridge_fakes import FakeClipboard, FakeQuartz, PAIRED_TOKEN, make_config, quiet_logger, stop_controller
from fake_link import FakeLink, bring_up
from mac_app.tests import test_windows_input_lifecycle as lifecycle

import kvm_bridge_app as app
from core.session_front import SessionFront


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.controller = bridge.KVMController(make_config(PAIRED_TOKEN), logger=quiet_logger(), link_factory=FakeLink,
                                               quartz=FakeQuartz, clipboard=FakeClipboard())
        self.addCleanup(stop_controller, self.controller)
        self.controller.started = True

    def test_input_comes_home_before_the_links_go_and_nothing_dials_until_the_return(self):
        peer = bring_up(self.controller)
        with mock.patch.object(self.controller, "_return_local", wraps=self.controller._return_local) as home:
            order = mock.Mock()
            order.attach_mock(home, "home")
            with mock.patch.object(peer, "stop", side_effect=peer.stop) as stop:
                order.attach_mock(stop, "stop")
                self.controller.session_changed(False)
        names = [call[0] for call in order.mock_calls]
        self.assertLess(names.index("home"), names.index("stop"))
        self.assertTrue(peer.stopped)
        self.assertEqual(self.controller.links, {})
        self.controller._sync_links()
        self.controller.peers_changed()
        self.assertEqual(self.controller.links, {})
        self.controller.session_changed(True)
        self.assertEqual(len(self.controller.links), 1)
        self.assertTrue(all(link.running for link in self.controller.links.values()))


class ListenerTests(lifecycle.ReceiverLifecycleTests):
    def test_the_listener_stops_stays_stopped_and_returns(self):
        cfg = self.controller.cfg
        self.wire.sync(cfg)
        with mock.patch.object(lifecycle.inbound.input_injector_mac, "release_all") as release:
            self.wire.session_changed(False, cfg)
        self.server.session_left.assert_called_once_with()
        release.assert_called_once_with()
        self.wire.sync(cfg)
        self.server.start.assert_called_once_with(24820)
        self.wire.session_changed(True, cfg)
        self.assertEqual(self.server.start.call_count, 2)


for name in [name for name in dir(lifecycle.ReceiverLifecycleTests) if name.startswith("test_")]:
    setattr(ListenerTests, name, None)


class TrayTests(unittest.TestCase):
    def setUp(self):
        self.now, self.console, self.queued = 0.0, True, []
        self.enterContext(mock.patch.object(app.AppHelper, "callAfter",
                                            side_effect=lambda function, *args: self.queued.append((function, args))))
        self.tray = SimpleNamespace(_quitting=False, _session_in_front=True, controller=mock.Mock(),
                                    windows_input=mock.Mock(), pairing=mock.Mock(), logger=mock.Mock(),
                                    control_window=mock.Mock(), _retry_deferred_audio_approval=mock.Mock(),
                                    _local_action_session=mock.Mock())
        self.tray._follow_session = lambda: app.TrayApp._follow_session(self.tray)
        self.tray.session_front = SessionFront(
            lambda: self.console, changed=lambda _front: app.AppHelper.callAfter(self.tray._follow_session),
            clock=lambda: self.now)

    def run_loop(self):
        while self.queued:
            function, args = self.queued.pop(0)
            function(*args)

    def notice(self, name, suspended):
        app.TrayApp._workspace_session_event(self.tray, name, suspended)
        self.run_loop()

    def test_the_system_notice_stops_everything_once_and_the_return_starts_it(self):
        cfg = self.tray.controller.cfg
        self.notice(app.AppKit.NSWorkspaceSessionDidResignActiveNotification, True)
        self.notice(app.AppKit.NSWorkspaceSessionDidResignActiveNotification, True)
        self.tray.controller.session_changed.assert_called_once_with(False)
        self.tray.windows_input.session_changed.assert_called_once_with(False, cfg)
        self.tray.pairing.stop.assert_called_once_with()
        self.notice(app.AppKit.NSWorkspaceSessionDidBecomeActiveNotification, False)
        self.tray.controller.session_changed.assert_called_with(True)
        self.tray.pairing.start.assert_called_once_with()

    def test_sleep_and_a_locked_screen_are_not_a_switch(self):
        self.notice(app.AppKit.NSWorkspaceScreensDidSleepNotification, True)
        self.notice(app.AppKit.NSWorkspaceScreensDidWakeNotification, False)
        self.tray.controller.session_changed.assert_not_called()

    def test_the_quiet_check_finds_a_missed_notice_and_one_failure_does_not_stop_the_rest(self):
        self.console = False
        self.tray.controller.session_changed.side_effect = OSError
        app.TrayApp._quiet_checks(self.tray, None)
        self.tray.windows_input.session_changed.assert_called_once()
        self.tray.pairing.stop.assert_called_once_with()
