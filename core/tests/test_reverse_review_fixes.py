"""The 1.6 final review's reverse-control findings, in core: the serialised ready callback (F3),
the writer's tick only while a phone offers or is driven (F4), the back/home keys and the apps'
delivery filter (F1, F5), and the Mobile row's change callback for an open page."""

import collections
import threading
import time
import unittest

from core import protocol, receiver, reverse_desktop
from core.tests.test_reverse_desktop import EPOCH, ReverseDesktopTests, ready
from core.tests.responder_harness import B, wait_for
from core.tests import made_up_time, waiting


class _FakeLink:
    def __init__(self):
        self.peer_id, self.name, self.caps, self.own_caps = B, "Phone", (), ()
        self.closed = threading.Event()
        self.posted = []

    def post(self, message):
        self.posted.append(message)
        return True

    def close(self):
        self.closed.set()


@made_up_time.each_test
class NotifyIsSerialisedTests(unittest.TestCase):
    def test_a_stop_during_a_ready_computation_is_delivered_after_it(self):
        changes = []
        link = reverse_desktop.ReverseLink(_FakeLink(), {"token": "t", "name": "Phone"}, allowed=lambda: True,
                                           changed=lambda _link, ready: changes.append(ready),
                                           message=lambda *_: None, platform="macos")
        truth = {"target": {"width": 1}}
        inside, release = threading.Event(), threading.Event()
        first = [True]

        def target():
            if first[0] and threading.current_thread().name == "tick":
                first[0] = False
                inside.set()
                release.wait(5)
                return {"width": 1}
            return truth["target"]

        link.target = target
        link._events.append(True)
        tick = threading.Thread(target=link._notify, name="tick")
        tick.start()
        self.assertTrue(waiting.happened(inside))

        def stop():
            truth["target"] = None
            link._events.append(False)
            link._notify()

        ui = threading.Thread(target=stop, name="ui")
        ui.start()
        time.sleep(0.1)
        self.assertEqual(changes, [])        # the Stop waits for the tick's compare-and-set
        release.set()
        tick.join(5)
        ui.join(5)
        self.assertEqual(changes, [True, False])
        self.assertFalse(link._was_ready)


@made_up_time.each_test
class WriterWaitTests(unittest.TestCase):
    def test_writer_caps_its_wait_only_while_the_phone_offers_or_is_driven(self):
        reverse = collections.namedtuple("Reverse", "adapter")
        adapter = collections.namedtuple("Adapter", "state")
        for state in ("ready", "focusing", "active"):
            ticking = receiver.reverse_ticking(reverse(adapter(state)))
            self.assertTrue(ticking, state)
            self.assertEqual(receiver.writer_wait(10.0, 5.0, ticking), 0.1)
        for state in ("idle", "disconnected", "stopped"):
            ticking = receiver.reverse_ticking(reverse(adapter(state)))
            self.assertFalse(ticking, state)
            self.assertEqual(receiver.writer_wait(10.0, 5.0, ticking), 5.0)
        self.assertFalse(receiver.reverse_ticking(None))
        self.assertEqual(receiver.writer_wait(5.05, 5.0, True), 5.05 - 5.0)


@made_up_time.each_test
class DeliveryFilterTests(unittest.TestCase):
    def test_let_go_focus_is_sent_other_sends_drop_when_not_driving(self):
        own = b"\x01" * 16
        let_go = protocol.focus_v6(2, own)
        take = protocol.focus_v6(3, B)
        for peer in (B, protocol.id_text(B)):
            self.assertEqual(reverse_desktop.deliverable(let_go, peer, False), "send")
            self.assertEqual(reverse_desktop.deliverable(take, peer, False), "drop")
            self.assertEqual(reverse_desktop.deliverable(protocol.mousemove_msg(1, 1), peer, False), "drop")
            self.assertEqual(reverse_desktop.deliverable(dict(type="keyup", data=dict(key="esc")), peer, False), "skip")

    def test_driving_sends_pointer_and_back_home_keys_only(self):
        for message in (protocol.mousemove_msg(1, 1), protocol.focus_v6(2, B), protocol.scroll_msg(1),
                        dict(type="mousedown", data=dict(button="left")),
                        dict(type="keydown", data=dict(key="esc")), dict(type="keyup", data=dict(key="home"))):
            self.assertEqual(reverse_desktop.deliverable(message, B, True), "send", message)
        for message in (dict(type="keydown", data=dict(key="a")), dict(type="text", data=dict(text="x"))):
            self.assertEqual(reverse_desktop.deliverable(message, B, True), "skip", message)


@made_up_time.each_test
class NavigationAndRowTests(ReverseDesktopTests):
    def test_escape_and_home_navigate_only_with_the_permission(self):
        self.connect()
        self.phone.send(ready(permissions=("pointer", "navigation")))
        self.assertTrue(wait_for(lambda: self.pc.responder.reverse_offers()
                                 and self.pc.responder.reverse_offers()[0]["state"] == "offered"))
        link = self.pc.responder.reverse_link(B)
        self.assertFalse(link.navigates())
        self.assertTrue(self.pc.responder.accept_reverse(B))
        self.focus(link)
        self.assertTrue(link.navigates())
        self.assertTrue(link.send_input(dict(type="keydown", data=dict(key="esc"))))
        sent = self.phone.expect("reverse_input")
        self.assertEqual((sent["kind"], sent["payload"]), ("navigate", {"action": "back"}))
        self.ack(1)
        self.assertTrue(link.send_input(dict(type="keyup", data=dict(key="esc"))))
        self.assertTrue(link.send_input(dict(type="keydown", data=dict(key="home"))))
        sent = self.phone.expect("reverse_input")
        self.assertEqual((sent["kind"], sent["payload"]), ("navigate", {"action": "home"}))

    def test_pointer_only_phone_does_not_navigate(self):
        self.connect()
        link = self.accepted()
        self.focus(link)
        self.assertFalse(link.navigates())

    def test_an_offer_tells_the_page_its_row_changed(self):
        rows = []
        self.connect()
        self.pc.responder._reverse_status = lambda reverse: rows.append(reverse.status_key())
        self.offered()
        self.assertTrue(wait_for(lambda: "offered" in rows))
        self.pc.responder.accept_reverse(B)
        self.assertTrue(wait_for(lambda: rows[-1] == "accepted"))
        self.pc.responder.stop_reverse(B)
        self.assertTrue(wait_for(lambda: rows[-1] == "stopped"))


del ReverseDesktopTests


def load_tests(loader, tests, pattern):
    """The inherited harness tests run in their own module, not again here."""
    suite = unittest.TestSuite()
    for case in (NotifyIsSerialisedTests, WriterWaitTests, DeliveryFilterTests, NavigationAndRowTests):
        suite.addTests(case(name) for name in sorted(vars(case)) if name.startswith("test_"))
    return suite

if __name__ == "__main__":
    unittest.main()
