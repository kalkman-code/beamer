"""Windows/Linux reverse control after the 1.6 final review: coming home keeps the Accept (F1),
refresh re-ups only real targets (F2), a late ready is re-checked (F3), Escape/Home reach a phone
that granted navigation (F5), and the Mobile page follows an offer while it is open."""

import threading
import unittest
from unittest import mock

from core import feature_flags, owner as owner_module, protocol
from core.tests.responder_harness import B, wait_for
from core.tests.test_reverse_desktop import ReverseDesktopTests, ready
import sender


class _Owner:
    def __init__(self, on):
        self.on = on
        self.away = on is not None
        self.input_mode = "mouse"
        self._visit_route = 1

    def sends(self, category):
        return self.input_mode in ("both", category)


class WinReverseTests(ReverseDesktopTests):
    def setUp(self):
        super().setUp()  # turns phone features on, which a phone's link needs
        patcher = mock.patch.object(feature_flags, "ANDROID_REVERSE_ENABLED", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, link, on):
        app = object.__new__(sender.LinkSender)
        app._reverse_peers = {B}
        app._owner = _Owner(on)
        app._lock = threading.RLock()
        app._clip_lock = threading.Lock()
        app._clip_wait = {}
        app._clock = lambda: 0.0
        app._tick_event = threading.Event()
        app.reverse_responder = self.pc.responder
        app.links = mock.Mock()
        app.links._link.return_value = link
        app.sent = []

        def send(peer, message):
            app.sent.append(message)
            (link.post if message["type"] not in protocol.INPUT_TYPES else link.send_input)(message)
        app._send = send
        return app

    def test_coming_home_through_deliver_keeps_the_accept(self):
        self.connect()
        link = self.accepted()
        self.focus(link)
        app = self.make(link, None)      # Owner._come_home has already set on = None
        app._deliver(owner_module.Send(B, protocol.focus_v6(2, self.pc.own)))
        self.assertEqual(self.phone.expect("reverse_stop")["reason"], "user")
        self.assertTrue(link.accepted)
        self.phone.send(ready("b" * 32))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_offers()[0]["state"] == "accepted"))

    def test_other_sends_while_not_driving_still_drop(self):
        self.connect()
        link = self.accepted()
        app = self.make(link, None)
        app._deliver(owner_module.Send(B, protocol.mousemove_msg(1, 1)))
        app.links._link.assert_called_with(B)
        self.assertEqual(app.sent, [])

    def test_late_back_key_after_coming_home_is_skipped_not_dropped(self):
        self.connect()
        link = self.accepted()
        app = self.make(link, None)
        app._deliver(owner_module.Send(B, dict(type="keyup", data=dict(key="esc"))))
        app.links._link.assert_not_called()
        self.assertTrue(link.accepted)

    def test_escape_goes_to_a_phone_that_granted_navigation(self):
        self.connect()
        self.phone.send(ready(permissions=("pointer", "navigation")))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_offers()
                                 and self.pc.responder.reverse_offers()[0]["state"] == "offered"))
        link = self.pc.responder.reverse_link(B)
        self.pc.responder.accept_reverse(B)
        self.focus(link)
        app = self.make(link, B)
        queued = []
        app._queue = lambda actions: queued.extend(actions)
        self.assertTrue(app._reverse_navigate(app._owner, {"key": "esc"}, True))
        self.assertTrue(app._reverse_navigate(app._owner, {"key": "esc"}, False))
        self.assertFalse(app._reverse_navigate(app._owner, {"key": "a"}, True))
        self.assertEqual([action.message["type"] for action in queued], ["keydown", "keyup"])
        app._deliver(queued[0])
        sent = self.phone.expect("reverse_input")
        self.assertEqual((sent["kind"], sent["payload"]), ("navigate", {"action": "back"}))

    def test_held_escape_autorepeat_is_one_back_not_a_stream(self):
        self.connect()
        self.phone.send(ready(permissions=("pointer", "navigation")))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_offers()
                                 and self.pc.responder.reverse_offers()[0]["state"] == "offered"))
        link = self.pc.responder.reverse_link(B)
        self.pc.responder.accept_reverse(B)
        self.focus(link)
        app = self.make(link, B)
        queued = []
        app._queue = lambda actions: queued.extend(actions)
        self.assertTrue(app._reverse_navigate(app._owner, {"key": "esc"}, True, True))
        for _ in range(5):
            self.assertTrue(app._reverse_navigate(app._owner, {"key": "esc"}, True, False))
        self.assertTrue(app._reverse_navigate(app._owner, {"key": "esc"}, False, False))
        self.assertEqual([action.message["type"] for action in queued], ["keydown", "keyup"])

    def test_a_stale_held_escape_does_not_swallow_a_later_local_release(self):
        self.connect()
        link = self.accepted()
        app = self.make(link, B)
        app._queue = mock.Mock()
        app._reverse_nav_keys = {"esc"}
        app._reverse_peers = set()
        self.assertFalse(app._reverse_navigate(app._owner, {"key": "esc"}, True, True))
        self.assertFalse(app._reverse_navigate(app._owner, {"key": "esc"}, False, False))
        self.assertEqual(app._reverse_nav_keys, set())
        app._queue.assert_not_called()

    def test_escape_stays_local_without_the_permission(self):
        self.connect()
        link = self.accepted()
        self.focus(link)
        app = self.make(link, B)
        app._queue = mock.Mock()
        self.assertFalse(app._reverse_navigate(app._owner, {"key": "esc"}, True))
        self.assertFalse(app._reverse_navigate(app._owner, {"key": "esc"}, False))
        app._queue.assert_not_called()

    def test_refresh_does_not_re_up_a_stopped_phone(self):
        self.connect()
        link = self.accepted()
        self.pc.responder.stop_reverse(B)
        self.assertIsNotNone(self.pc.responder.reverse_link(B))   # still live, no longer a target
        app = self.make(link, None)
        app._accepts = {}
        app.on_link = mock.Mock()
        app._headless_emergency = mock.Mock()
        app._book = mock.Mock(peers=mock.Mock(return_value=[]))
        app._zones = lambda: []
        app._arm_locked = lambda: None
        app.refresh()
        app.on_link.assert_not_called()
        app._headless_emergency.assert_not_called()

    def test_refresh_re_ups_an_accepted_phone(self):
        self.connect()
        link = self.accepted()
        app = self.make(link, None)
        app._accepts = {}
        app.on_link = mock.Mock()
        app._book = mock.Mock(peers=mock.Mock(return_value=[]))
        app._zones = lambda: []
        app._arm_locked = lambda: None
        app.refresh()
        app.on_link.assert_called_once_with(B, True, accepts=True)

    def test_a_late_ready_after_stop_is_acted_on_as_not_ready(self):
        self.connect()
        link = self.accepted()
        self.pc.responder.stop_reverse(B)
        app = self.make(link, None)
        app._accepts = {}
        app.on_link = mock.Mock()
        app.reverse_changed(link, True)
        app.on_link.assert_called_once_with(B, False, accepts=False)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    suite.addTests(WinReverseTests(name) for name in sorted(vars(WinReverseTests)) if name.startswith("test_"))
    return suite


if __name__ == "__main__":
    unittest.main()
