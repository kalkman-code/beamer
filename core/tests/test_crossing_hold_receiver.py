"""Authenticated hold controls against the real receiver and synthetic desktop."""

import copy
import threading
import time
import unittest
from unittest.mock import Mock

from core import protocol
from core.owner import Owner, Send
from core.tests import made_up_time
from core.tests.responder_harness import B, C, CAPS, HERE, Machine, Initiator, entry, wait_for


@made_up_time.each_test
class Wire(unittest.TestCase):
    def test_capability_extension_preserves_the_legacy_offer(self):
        caps = ["clipboard", "clipboard_image", "gestures", "media_keys", "text", "settings",
                "design_sync", "layout", "profiles", "desk_zone_registers_v1", "displays",
                "display_peer_v1", "ping_rtt", "phone_layout_v1", "files_v1", "files_v2",
                "clipboard_v2", "desktop_context_v1", "desktop_actions_v1", "identify_screens", "motion_path"]
        for platform in ("macos", "windows", "linux"):
            with self.subTest(platform=platform):
                before = protocol.caps_for_peer(caps, platform)
                added = caps + ["crossing_hold_v1"]
                self.assertEqual(protocol.caps_for_peer(added, platform), before)
                offer = protocol.caps_for_peer(added, platform, extended=True)
                self.assertEqual(offer[:len(before)], before)
                self.assertIn("crossing_hold_v1", offer)

    def test_controls_require_strict_identifiers_and_booleans(self):
        for result in (False, True):
            message = {"type": "crossing_hold_result" if result else "crossing_hold",
                       "data": {"request_id": 1, "route": 2, "visit_route": 1, "held": True}}
            if result:
                message["data"].update(accepted=True, local_held=False)
            self.assertEqual(protocol.read_crossing_hold(message, result=result), message["data"])
            for key in message["data"]:
                for value in (None, "1", -1, 0.5, {}, []):
                    bad = copy.deepcopy(message)
                    bad["data"][key] = value
                    self.assertIsNone(protocol.read_crossing_hold(bad, result=result), (key, value))
            for key in ("request_id", "route", "visit_route"):
                bad = copy.deepcopy(message)
                bad["data"][key] = True
                self.assertIsNone(protocol.read_crossing_hold(bad, result=result))
            bad = copy.deepcopy(message)
            bad["data"]["unexpected"] = 1
            self.assertIsNone(protocol.read_crossing_hold(bad, result=result))


@made_up_time.each_test
class Receiver(unittest.TestCase):
    def setUp(self):
        self.caps = list(dict.fromkeys([*CAPS, "crossing_hold_v1"]))
        self.machine = Machine([entry(B, "Bee"), entry(C, "Sea")], caps=self.caps).start()
        self.addCleanup(self.machine.stop)
        self.link = Initiator(self.machine)
        self.addCleanup(self.link.close)
        self.link.handshake(self.link.hello(caps=self.caps))
        self.link.take(reach=[B, C])
        self.link.expect("accept")
        self.server = self.machine.responder

    def hold(self, request=1, route=1, visit=1, held=True):
        self.link.send({"type": "crossing_hold", "data": {
            "request_id": request, "route": route, "visit_route": visit, "held": held}})
        return self.link.expect("crossing_hold_result")

    def test_hold_keeps_lease_and_input_while_blocking_local_motion(self):
        self.link.key("keydown", "a")
        self.link.acked(self.link.seq)
        owner = self.server._owner
        held = dict(owner.held)
        motion = Mock(return_value=(True, False))
        self.server.local_motion = motion
        self.assertTrue(self.hold()["accepted"])
        self.assertEqual(owner.held, held)
        self.link.move(8, 3)
        self.link.acked(self.link.seq)
        motion.assert_not_called()
        self.assertIn(("move", 8, 3), self.machine.injected())
        self.assertIs(self.server._owner, owner)
        self.assertTrue(self.hold(request=2, held=False)["accepted"])
        self.link.key("keyup", "a")
        self.link.acked(self.link.seq)
        self.assertEqual(self.machine.injected().count(("key", "a", False)), 1)

    def test_stay_preserves_hold_stale_visit_and_old_request_cannot_change_it(self):
        self.assertTrue(self.hold()["accepted"])
        self.link.take(route=2, reach=[B, C], stay=True)
        self.link.expect("accept")
        with self.server._lock:
            self.assertTrue(self.server._crossings_held_locked(self.server._owner))
        self.assertFalse(self.hold(request=2, route=2, visit=2, held=False)["accepted"])
        self.assertTrue(self.hold(request=3, route=2, held=False)["accepted"])
        self.assertFalse(self.hold(request=1, route=2)["accepted"])
        self.link.let_go()
        self.assertTrue(wait_for(lambda: self.server._owner is None))
        self.link.take(route=4, reach=[B, C])
        self.link.expect("accept")
        self.assertFalse(self.hold(request=4, route=4, held=True)["accepted"])
        with self.server._lock:
            self.assertFalse(self.server._crossings_held_locked(self.server._owner))

    def test_receiver_local_pause_survives_remote_unhold(self):
        self.server.edges_held = lambda: True
        self.assertTrue(self.hold()["local_held"])
        result = self.hold(request=2, held=False)
        self.assertTrue(result["accepted"])
        self.assertTrue(result["local_held"])
        self.server.edges_held = lambda: False
        self.server.crossing_hold_changed()
        self.assertFalse(self.link.expect("crossing_hold_result")["local_held"])

    def test_edges_and_batched_motion_stay_put_then_rebuild_pressure_after_unhold(self):
        self.machine.settings.data["peers"][0]["side"] = "left"
        self.machine.settings.data["zones"] = [{"peer": protocol.id_text(B), "kind": "edge"}]
        self.server.rearm()
        self.machine.desktop.cursor = (0, 500)
        self.assertTrue(self.hold()["accepted"])
        seq = self.link.input({"type": "mousemove", "data": {
            "dx": -300, "dy": 0, "samples": [[-100, 0], [-100, 0], [-100, 0]]}})
        self.link.acked(seq)
        self.assertTrue(self.server._zones_live)
        self.assertIsNotNone(self.server._owner)
        self.assertEqual(self.machine.pressures, [])
        self.assertTrue(self.hold(request=2, held=False)["accepted"])
        self.link.move(-1, 0)
        self.link.acked(self.link.seq)
        self.assertTrue(self.server._zones_live)
        self.link.move(-500, 0)
        self.link.acked(self.link.seq)
        self.assertIsNotNone(self.link.expect("switch"))

    def test_unpausing_during_a_visit_made_by_shortcut_gives_the_edge_home_back(self):
        self.link.let_go()
        self.assertTrue(wait_for(lambda: self.server._owner is None))
        self.machine.settings.data["peers"][0]["side"] = "left"
        self.machine.settings.data["zones"] = [{"peer": protocol.id_text(B), "kind": "edge"}]
        here = protocol.id_text(HERE)
        owner = Owner(protocol.id_text(B), time.monotonic)
        owner.route = 10

        def carry_out(actions):
            for action in actions:
                if isinstance(action, Send):
                    self.link.send(action.message)

        def push_home():
            self.machine.desktop.cursor = (500, 500)
            self.link.move(200, 0)
            self.link.acked(self.link.seq)
            self.machine.desktop.cursor = (0, 500)
            for _ in range(2):
                self.link.move(-500, 0)
            self.link.acked(self.link.seq)
            switch = self.link.expect("switch")
            carry_out(owner.switch(here, switch))

        owner.link_up(here, True)
        owner.toggle_crossing_hold(True)
        carry_out(owner.go(here))
        carry_out(owner.accept(here, self.link.expect("accept")))
        owner.crossing_hold_result(here, self.link.expect("crossing_hold_result"))
        push_home()
        self.assertEqual(owner.on, here)
        carry_out(owner.toggle_crossing_hold(True))
        self.assertTrue(wait_for(lambda: self.server._zones_live))
        push_home()
        self.assertIsNone(owner.on)

    def test_independent_keyboard_source_cannot_hold_the_pointer_lease(self):
        with self.server._lock:
            self.server._independent_mode = True
            self.server._category_owners = {"mouse": None, "keyboard": self.server._owner}
        self.assertFalse(self.hold()["accepted"])

    def test_local_pause_is_reported_on_accept_before_any_hold_request(self):
        self.server.local_crossing_paused = lambda: True
        self.link.take(route=2, reach=[B, C], stay=True)
        self.assertTrue(self.link.expect("accept")["crossing_local_held"])

    def test_hold_updates_native_guards_and_cancels_queued_local_action_before_ack(self):
        cancel = Mock()
        self.server.local_motion_cancel = cancel
        self.assertFalse(self.server.crossing_held)
        self.assertTrue(self.hold()["accepted"])
        self.assertTrue(self.server.crossing_held)
        cancel.assert_called_once()
        self.assertTrue(self.hold(request=2, held=False)["accepted"])
        self.assertFalse(self.server.crossing_held)
        self.assertEqual(cancel.call_count, 2)

    def test_native_hold_read_does_not_wait_on_the_receiver_input_lock(self):
        self.assertTrue(self.hold()["accepted"])
        read = threading.Event()
        observed = []
        def native_read():
            observed.append(self.server.crossing_held)
            read.set()
        with self.server._lock:
            thread = threading.Thread(target=native_read, daemon=True)
            self.addCleanup(thread.join, 1)
            thread.start()
            self.assertTrue(read.wait(0.2), "native backend must not invert receiver/runtime locks")
        self.assertEqual(observed, [True])

    def test_unsupported_and_keyboard_only_links_cannot_hold_pointer(self):
        owner = self.server._owner
        with self.server._lock:
            owner.own_caps = frozenset(cap for cap in CAPS if cap != "crossing_hold_v1")
        self.link.send({"type": "crossing_hold", "data": {
            "request_id": 1, "route": 1, "visit_route": 1, "held": True}})
        self.link.key("keydown", "b")
        self.link.acked(self.link.seq)
        self.assertFalse(getattr(owner, "crossing_hold", False))
        with self.server._lock:
            owner.own_caps = frozenset(self.caps)
            self.server._input_mode = "keyboard"
        self.assertFalse(self.hold()["accepted"])


if __name__ == "__main__":
    unittest.main()
