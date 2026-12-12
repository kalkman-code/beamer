"""Mac reverse control after the 1.6 final review: coming home keeps the Accept (F1), a late ready
is re-checked (F3), Escape/Home reach a phone that granted navigation (F5), and an accepted phone
does not count against Same on all machines (F6)."""

from pathlib import Path
from types import SimpleNamespace
import sys
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mac_app"))

from core import feature_flags, owner as owner_module, protocol
from core.tests.responder_harness import B, wait_for
from core.tests.test_reverse_desktop import ReverseDesktopTests, ready
import bridge

P = protocol.id_text(B)


class _Owner:
    def __init__(self, on):
        self.on, self.away, self.input_mode = on, on is not None, "mouse"

    def sends(self, category):
        return self.input_mode in ("both", category)


class MacReverseTests(ReverseDesktopTests):
    def setUp(self):
        super().setUp()  # turns phone features on, which a phone's link needs
        patcher = mock.patch.object(feature_flags, "ANDROID_REVERSE_ENABLED", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, link, on):
        app = object.__new__(bridge.KVMController)
        app._reverse_peers = {P}
        app.owner = _Owner(on)
        app._peers_up = {P: link}
        app._up_names, app._accepts = {}, {}
        app._clip_lock = threading.Lock()
        app._clip_wait = {}
        app.responder = self.pc.responder
        app.sent = []

        def send(action):
            app.sent.append(action.message)
            message = action.message
            (link.post if message["type"] not in protocol.INPUT_TYPES else link.send_input)(message)
        app._send = send
        app._step = lambda call: [app._deliver(action) for action in call(app.owner)]
        return app

    def test_coming_home_through_deliver_keeps_the_accept(self):
        self.connect()
        link = self.accepted()
        self.focus(link)
        app = self.make(link, None)
        app._deliver(owner_module.Send(P, protocol.focus_v6(2, self.pc.own)))
        self.assertEqual(self.phone.expect("reverse_stop")["reason"], "user")
        self.assertTrue(link.accepted)
        self.phone.send(ready("b" * 32))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_offers()[0]["state"] == "accepted"))

    def test_other_sends_while_not_driving_still_drop(self):
        self.connect()
        link = self.accepted()
        app = self.make(link, None)
        app._deliver(owner_module.Send(P, protocol.mousemove_msg(1, 1)))
        self.assertFalse(link.accepted)
        self.assertEqual(app.sent, [])

    def test_escape_goes_to_a_phone_that_granted_navigation(self):
        self.connect()
        self.phone.send(ready(permissions=("pointer", "navigation")))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_offers()
                                 and self.pc.responder.reverse_offers()[0]["state"] == "offered"))
        link = self.pc.responder.reverse_link(B)
        self.pc.responder.accept_reverse(B)
        self.focus(link)
        app = self.make(link, P)
        self.assertTrue(app._reverse_navigate([dict(type="keydown", data=dict(key="esc"))], True))
        sent = self.phone.expect("reverse_input")
        self.assertEqual((sent["kind"], sent["payload"]), ("navigate", {"action": "back"}))
        self.assertTrue(app._reverse_navigate([dict(type="keyup", data=dict(key="esc"))], False))
        self.assertFalse(app._reverse_navigate([dict(type="keydown", data=dict(key="a"))], True))
        self.assertTrue(link.accepted)

    def test_held_escape_autorepeat_is_one_back_not_a_stream(self):
        self.connect()
        self.phone.send(ready(permissions=("pointer", "navigation")))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_offers()
                                 and self.pc.responder.reverse_offers()[0]["state"] == "offered"))
        link = self.pc.responder.reverse_link(B)
        self.pc.responder.accept_reverse(B)
        self.focus(link)
        app = self.make(link, P)
        down = [dict(type="keydown", data=dict(key="esc"))]
        self.assertTrue(app._reverse_navigate(down, True))
        for _ in range(5):
            self.assertTrue(app._reverse_navigate(down, True, repeat=True))
        self.assertTrue(app._reverse_navigate([dict(type="keyup", data=dict(key="esc"))], False))
        self.assertEqual([m["type"] for m in app.sent], ["keydown", "keyup"])

    def test_a_stale_held_escape_does_not_swallow_a_later_local_release(self):
        self.connect()
        link = self.accepted()
        app = self.make(link, P)
        app._reverse_nav_keys = {"esc"}  # its release went home with the pointer
        app._reverse_peers = set()  # now driving a computer, keys staying on this Mac
        self.assertFalse(app._reverse_navigate([dict(type="keydown", data=dict(key="esc"))], True))
        self.assertFalse(app._reverse_navigate([dict(type="keyup", data=dict(key="esc"))], False))
        self.assertEqual(app._reverse_nav_keys, set())
        self.assertEqual(app.sent, [])

    def test_escape_stays_local_without_the_permission(self):
        self.connect()
        link = self.accepted()
        self.focus(link)
        app = self.make(link, P)
        self.assertFalse(app._reverse_navigate([dict(type="keydown", data=dict(key="esc"))], True))
        self.assertFalse(app._reverse_navigate([dict(type="keyup", data=dict(key="esc"))], False))
        self.assertEqual(app.sent, [])

    def test_a_late_ready_after_stop_is_acted_on_as_not_ready(self):
        self.connect()
        link = self.accepted()
        self.pc.responder.stop_reverse(B)
        app = self.make(link, None)
        app._accepts = {P: True}
        app._forget_held = mock.Mock()
        app.zones_changed = mock.Mock()
        app.on_status_change = None
        steps = []
        app._step = steps.append
        app.reverse_changed(link, True)
        self.assertNotIn(P, app._peers_up)
        self.assertNotIn(P, app._accepts)
        self.assertEqual(len(steps), 1)

    def test_accepted_phone_does_not_leave_a_machine_out_of_same_settings(self):
        self.connect()
        link = self.accepted()
        app = self.make(link, None)
        app._peers_up["mac"] = SimpleNamespace(caps=frozenset({"settings"}), live=lambda: True)
        self.assertTrue(app.peer_settings)
        del app._peers_up["mac"]
        self.assertIsNone(app.peer_settings)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    suite.addTests(MacReverseTests(name) for name in sorted(vars(MacReverseTests)) if name.startswith("test_"))
    return suite


if __name__ == "__main__":
    unittest.main()
