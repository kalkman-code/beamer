"""D1 authority actions against the unchanged encrypted desktop v6 responder."""

import time
import unittest
from unittest import mock

from core import feature_flags, protocol
from core.mobile_source import MobileSource, Transmit
from core.tests import made_up_time
from core.tests.responder_harness import B, HERE, Initiator, Machine, entry, wait_for


@made_up_time.each_test
class MobileSourceWireTests(unittest.TestCase):
    def setUp(self):
        gate = mock.patch.object(feature_flags, "PHONE_FEATURES", True)
        gate.start()
        self.addCleanup(gate.stop)

    def fixture(self, platform):
        machine = Machine([entry(B, "Mobile", platform=platform, port=0, host="", send=False)]).start()
        self.addCleanup(machine.stop)
        link = Initiator(machine)
        self.addCleanup(link.close)
        welcome = link.handshake(link.hello(platform=platform, port=0, caps=[]))
        self.assertTrue(welcome["accepts"])
        source = MobileSource(protocol.id_text(B), time.monotonic)
        actions = source.arm(protocol.id_text(HERE), "synthetic-link-1", eligible=True, neutral=True)
        visit = source.visit
        self.deliver(link, actions)
        self.assertEqual(link.answer(1), ("accept", {"route": 1}))
        source.accept(visit, 1)
        source.capture(visit, True)
        return machine, link, source, visit

    @staticmethod
    def deliver(link, actions):
        for action in actions:
            if isinstance(action, Transmit):
                if action.message["type"] == "focus":
                    link.send(action.message)
                else:
                    link.input(action.message)

    def press(self, link, source, visit):
        for message in (
                {"type": "keydown", "data": {"key": "ctrl"}},
                {"type": "keydown", "data": {"key": "a", "us": "a"}},
                {"type": "mousedown", "data": {"button": "left"}},
                {"type": "mousedown", "data": {"button": "right"}},
                {"type": "mousemove", "data": {"dx": 3, "dy": -2}},
                {"type": "scroll", "data": {"dy": 1.5, "dx": -0.5, "mode": "line"}}):
            self.deliver(link, source.input(visit, message))
        self.assertIsNotNone(link.acked(6))

    def test_both_phone_platforms_inject_and_return_with_all_holds_released(self):
        for platform in ("ios", "android"):
            with self.subTest(platform=platform):
                machine, link, source, visit = self.fixture(platform)
                self.press(link, source, visit)
                self.assertEqual(machine.injected(), [
                    ("key", "ctrl", True), ("key", "a", True),
                    ("button", "left", True), ("button", "right", True),
                    ("move", 3, -2), ("scroll", 1.5, -0.5, "line")])
                self.deliver(link, source.stop("touch_return"))
                self.assertTrue(wait_for(lambda: machine.responder.owner is None))
                self.assertEqual(machine.injected()[6:], [
                    ("button", "right", False), ("button", "left", False),
                    ("key", "a", False), ("key", "ctrl", False)])
                self.assertEqual(machine.injector.keys_us, [None, "a", "a", None])
                self.assertEqual(source.input(visit, {"type": "keyup", "data": {"key": "a"}}), [])

    def test_disconnect_backstop_releases_when_phone_cannot_send_cleanup(self):
        machine, link, source, visit = self.fixture("android")
        self.press(link, source, visit)
        # Real shutdown wakes the reader; close alone can leave its concurrent recv open.
        link.sock.shutdown(2)
        link.close()
        source.disconnected(visit)
        self.assertTrue(wait_for(lambda: machine.responder.owner is None))
        for release in (("key", "ctrl", False), ("key", "a", False),
                        ("button", "left", False), ("button", "right", False)):
            self.assertIn(release, machine.injected())

    def test_same_phone_reconnect_releases_old_holds_without_restoring_authority(self):
        for platform in ("ios", "android"):
            with self.subTest(platform=platform):
                machine, old_link, source, old_visit = self.fixture(platform)
                self.press(old_link, source, old_visit)
                replacement = Initiator(machine)
                self.addCleanup(replacement.close)
                replacement.handshake(replacement.hello(platform=platform, port=0, caps=[]))
                self.assertTrue(wait_for(lambda: old_link.closed.is_set()))
                source.disconnected(old_visit)
                self.assertEqual(source.state, "Local")
                self.assertTrue(wait_for(lambda: machine.responder.owner is None))
                for release in (("key", "ctrl", False), ("key", "a", False),
                                ("button", "left", False), ("button", "right", False)):
                    self.assertIn(release, machine.injected())

                before = machine.injected()
                self.assertIsNotNone(replacement.acked(replacement.key("keydown", "b")))
                self.assertEqual(machine.injected(), before)
                actions = source.arm(protocol.id_text(HERE), "synthetic-link-2",
                                     eligible=True, neutral=True)
                visit = source.visit
                self.deliver(replacement, actions)
                self.assertEqual(replacement.answer(visit.route), ("accept", {"route": visit.route}))
                self.assertEqual(source.accept(old_visit, old_visit.route), [])
                source.capture(old_visit, True)
                self.assertEqual(source.state, "Ready")
                self.assertEqual(source.input(old_visit, {"type": "keyup", "data": {"key": "a"}}), [])
                source.accept(visit, visit.route)
                source.capture(visit, True)
                self.deliver(replacement, source.input(visit, {"type": "keydown", "data": {"key": "c"}}))
                self.assertIsNotNone(replacement.acked(replacement.seq))
                self.assertEqual(machine.injected()[len(before):], [("key", "c", True)])
                self.deliver(replacement, source.stop("touch_return"))
                self.assertTrue(wait_for(lambda: machine.responder.owner is None))
                self.assertEqual(machine.injected()[-1], ("key", "c", False))

    def test_revoked_permission_cleans_desktop_then_invalidates_phone_capture(self):
        machine, link, source, visit = self.fixture("ios")
        self.press(link, source, visit)
        machine.settings.data["peers"][0]["allow_drive"] = False
        machine.responder.peers_changed()
        self.assertEqual(link.expect("refuse"), {"route": 1, "why": "not_allowed"})
        self.deliver(link, source.refuse(visit, 1))
        self.assertEqual(source.state, "Local")
        self.assertTrue(wait_for(lambda: machine.responder.owner is None))
        self.assertIn(("key", "a", False), machine.injected())
        self.assertIn(("button", "right", False), machine.injected())
