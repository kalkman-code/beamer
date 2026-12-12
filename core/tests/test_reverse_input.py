"""Executable R7/R8 safety examples; no native platform imports."""

import unittest

from core.reverse_input import ReverseSession, CAPABILITY


class ReverseInputTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.session = ReverseSession("connection-1", lambda: self.now)

    def ready(self, **changes):
        args = dict(peer_platform="macos", local_platform="android", api=33,
                    local_caps=[CAPABILITY], peer_caps=[CAPABILITY],
                    authenticated=True, service=True, unlocked=True, interactive=True,
                    local_authorised=True, sender_active=False,
                    permissions={"pointer"}, geometry=1, epoch="a" * 32)
        args.update(changes)
        return self.session.ready(**args)

    def start(self):
        self.assertTrue(self.ready())
        self.assertTrue(self.session.focus("a" * 32, 1, 1))

    def event(self, seq=1, kind="tap", payload=None, **changes):
        values = dict(epoch="a" * 32, route=1, geometry=1, seq=seq,
                      kind=kind, payload={"x": .5, "y": .5} if payload is None else payload)
        values.update(changes)
        return self.session.enqueue(**values)

    def test_old_peers_ios_and_not_ready_never_gain_control(self):
        for field, value in (("peer_caps", []), ("local_caps", []),
                             ("local_platform", "ios"), ("peer_platform", "android"),
                             ("api", 32), ("authenticated", False), ("service", False),
                             ("unlocked", False), ("interactive", False),
                             ("local_authorised", False), ("sender_active", True)):
            with self.subTest(field=field):
                self.assertFalse(self.ready(**{field: value}))
                self.assertFalse(self.session.focus("a" * 32, 1, 1))

    def test_only_current_ready_geometry_can_be_accepted(self):
        self.assertTrue(self.ready())
        self.assertFalse(self.session.focus("a" * 32, 1, 2))
        self.assertFalse(self.event())
        self.assertTrue(self.session.focus("a" * 32, 1, 1))
        self.assertFalse(self.session.focus("a" * 32, 2, 1))

    def test_completion_not_admission_generates_ack_and_serialises(self):
        self.start()
        self.assertTrue(self.event())
        self.assertTrue(self.event(seq=2, kind="long_press"))
        first = self.session.next_command()
        self.assertIsNone(self.session.next_command())
        self.assertEqual(self.session.complete(first, "completed"),
                         {"epoch": "a" * 32, "route": 1, "seq": 1, "status": "completed"})
        self.assertEqual(self.session.next_command().seq, 2)

    def test_foreign_epoch_and_route_cannot_stop_new_owner(self):
        self.start()
        self.assertFalse(self.event(epoch="b" * 32))
        self.assertFalse(self.session.remote_stop("b" * 32, 1))
        self.assertFalse(self.session.remote_stop("a" * 32, 2))
        self.assertTrue(self.event())

    def test_replay_gap_boolean_and_stale_geometry_stop(self):
        for changes in ({"seq": 2}, {"seq": True}, {"geometry": 2}):
            self.setUp()
            self.start()
            self.assertFalse(self.event(**changes))
            self.assertFalse(self.session.active)
        self.setUp()
        self.start()
        self.assertTrue(self.event())
        self.assertFalse(self.event())
        self.assertFalse(self.session.active)

    def test_permissions_and_exact_payload_bounds(self):
        invalid = [
            ("tap", {"x": 10 ** 400, "y": .5}),
            ("tap", {"x": float("nan"), "y": .5}),
            ("tap", {"x": True, "y": .5}),
            ("tap", {"x": -1, "y": .5}),
            ("tap", {"x": .5, "y": .5, "action": "unlock"}),
            ("scroll", {"x": .5, "y": .5, "dx": 0, "dy": 0}),
            ("text", {"text": "hello", "editor": 1}),
            ("navigate", {"action": "home"}),
        ]
        for kind, payload in invalid:
            self.setUp()
            self.start()
            self.assertFalse(self.event(kind=kind, payload=payload))
        self.setUp()
        self.assertTrue(self.ready(permissions={"text"}))
        self.assertTrue(self.session.focus("a" * 32, 1, 1))
        self.session.editor = 1
        self.assertTrue(self.event(kind="text", payload={"text": "£" * 2048, "editor": 1}))
        self.session.editor = 2
        self.assertIsNone(self.session.next_command())

    def test_stop_requires_new_local_authorisation_epoch_and_route(self):
        self.start()
        self.assertTrue(self.event())
        old = self.session.next_command()
        self.session.stop("locked")
        self.assertIsNone(self.session.complete(old, "completed"))
        self.assertFalse(self.session.focus("a" * 32, 2, 1))
        self.assertFalse(self.ready())
        self.assertTrue(self.ready(epoch="b" * 32))
        self.assertFalse(self.session.focus("b" * 32, 1, 1))
        self.assertTrue(self.session.focus("b" * 32, 2, 1))

    def test_queue_age_callback_and_link_watchdogs(self):
        self.start()
        self.assertTrue(self.event())
        self.now = .501
        self.assertIsNone(self.session.next_command())
        self.assertFalse(self.session.active)
        self.assertEqual(self.session.reason, "timeout")
        self.setUp()
        self.start()
        self.event()
        self.session.next_command()
        self.now = 1.0
        self.session.tick()
        self.assertFalse(self.session.active)
        self.setUp()
        self.start()
        self.now = 2.0
        self.assertFalse(self.session.ping("a" * 32, 1))
        self.assertFalse(self.session.active)

    def test_overflow_cancel_and_dispatch_time_revocation_drop_queue(self):
        self.start()
        for seq in range(1, 9):
            self.assertTrue(self.event(seq=seq))
        self.assertFalse(self.event(seq=9))
        self.assertFalse(self.session.active)
        self.setUp()
        self.start()
        self.event()
        first = self.session.next_command()
        self.event(seq=2)
        self.assertEqual(self.session.complete(first, "cancelled")["status"], "cancelled")
        self.assertIsNone(self.session.next_command())
        self.setUp()
        self.start()
        self.event()
        self.session.permissions.clear()
        self.assertIsNone(self.session.next_command())

    def test_reconnect_requires_new_state_and_no_old_callbacks(self):
        self.start()
        self.event()
        old = self.session.next_command()
        other = ReverseSession("connection-2", lambda: self.now)
        self.assertIsNone(other.complete(old, "completed"))
        self.assertFalse(other.focus("a" * 32, 1, 1))

    def test_obsolete_callback_cannot_run_new_routes_watchdog(self):
        self.start()
        self.event()
        old = self.session.next_command()
        self.session.stop("user")
        self.assertTrue(self.ready(epoch="b" * 32))
        self.assertTrue(self.session.focus("b" * 32, 2, 1))
        self.now = 3.0
        self.assertIsNone(self.session.complete(old, "completed"))
        self.assertTrue(self.session.active)
        self.session.tick()
        self.assertFalse(self.session.active)


if __name__ == "__main__":
    unittest.main()
