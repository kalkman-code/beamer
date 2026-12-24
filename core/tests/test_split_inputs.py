"""Independent local/remote devices, using the real owner and encrypted responder."""

import unittest
from types import SimpleNamespace
from unittest import mock

from core import owner, peerlist, protocol
from core.tests import made_up_time
from core.tests.responder_harness import B, HERE, Initiator, Machine, entry, wait_for
from core.tests.app_methods import load_methods


@made_up_time.each_test
class SplitOwner(unittest.TestCase):
    def setUp(self):
        self.o = owner.Owner("A", lambda: 1000.0)
        self.o.link_up("B", True)
        self.o.link_up("C", True)

    def take(self, mode):
        self.o.set_input_mode(mode)
        actions = self.o.go("B", "left", 0.5)
        self.o.accept("B", {"route": self.o.route, "inputs": mode})
        return next(a.message["data"] for a in actions if isinstance(a, owner.Send))

    def test_keyboard_only_keeps_pointer_local_and_omits_pointer_landing_and_onward_reach(self):
        focus = self.take("keyboard")
        self.assertEqual(focus, {"route": 1, "target": "B", "resistance_px": 120,
                                 "reach": [], "inputs": "keyboard"})
        for kind in ("mousemove", "mousedown", "mouseup", "scroll", "gesture"):
            self.assertEqual(self.o.input({"type": kind, "data": {"button": "left"}}), [owner.LOCAL])
        for kind in ("keydown", "keyup", "text"):
            message = {"type": kind, "data": {"key": "a"}}
            self.assertEqual(self.o.input(message), [owner.Send("B", message)])

    def test_mouse_only_keeps_keyboard_local_and_sends_pointer(self):
        self.take("mouse")
        for kind in ("keydown", "keyup", "text"):
            self.assertEqual(self.o.input({"type": kind, "data": {"key": "a"}}), [owner.LOCAL])
        message = {"type": "mousemove", "data": {"dx": 2, "dy": 3}}
        self.assertEqual(self.o.input(message), [owner.Send("B", message)])

    def test_local_key_repeat_stays_local_during_mouse_only_session(self):
        self.take("mouse")
        message = {"type": "keydown", "data": {"key": "a"}}
        self.assertEqual(self.o.input(message), [owner.LOCAL])
        self.assertEqual(self.o.input(message), [owner.LOCAL])

    def test_default_session_keeps_original_wire_and_both_categories(self):
        actions = self.o.go("B")
        focus = next(a.message for a in actions if isinstance(a, owner.Send))
        self.assertNotIn("inputs", focus["data"])
        self.o.accept("B", {"route": self.o.route})
        for kind in ("keydown", "mousemove"):
            message = {"type": kind, "data": {"key": "a"}}
            self.assertEqual(self.o.input(message), [owner.Send("B", message)])

    def test_change_mode_releases_remote_key_before_let_go_and_swallows_its_physical_release(self):
        self.take("keyboard")
        self.o.input({"type": "keydown", "data": {"key": "ctrl"}})
        actions = self.o.set_input_mode("mouse")
        sent = [a.message for a in actions if isinstance(a, owner.Send)]
        self.assertEqual(sent[0], {"type": "keyup", "data": {"key": "ctrl"}})
        self.assertEqual(sent[1]["data"]["target"], "A")
        self.assertIsNone(self.o.on)
        self.assertEqual(self.o.input({"type": "keyup", "data": {"key": "ctrl"}}), [])

    def test_legacy_accept_cannot_establish_split_session(self):
        self.o.set_input_mode("keyboard")
        self.o.go("B")
        actions = self.o.accept("B", {"route": self.o.route})
        self.assertIsNone(self.o.on)
        self.assertTrue(any(isinstance(a, owner.Moved) and a.why == "split_unsupported" for a in actions))

    def test_late_accept_for_an_old_peer_cannot_end_new_split_session(self):
        self.take("keyboard")
        self.o.go("C")
        self.o.accept("B", {"route": 1})
        self.assertEqual(self.o.on, "C")

    def test_disconnect_clears_session_and_does_not_resume_on_reconnect(self):
        self.take("keyboard")
        self.o.input({"type": "keydown", "data": {"key": "shift"}})
        self.o.link_down("B")
        self.o.link_up("B", True)
        self.assertIsNone(self.o.on)
        self.assertEqual(self.o.input({"type": "keyup", "data": {"key": "shift"}}), [])


@made_up_time.each_test
class SplitWire(unittest.TestCase):
    def test_unsupported_split_return_explains_peer_update(self):
        self.assertIsNotNone(peerlist.refusal_text("split_unsupported", "Peer", None))

    def test_split_focus_and_accept_preserve_selected_category(self):
        message = protocol.focus_v6(1, HERE)
        message["data"]["inputs"] = "keyboard"
        self.assertEqual(protocol.read_focus(message, HERE).get("inputs"), "keyboard")
        self.assertEqual(protocol.read_accept({"type": "accept", "data": {"route": 1, "inputs": "keyboard"}}),
                         {"route": 1, "inputs": "keyboard"})

    def test_invalid_categories_are_malformed(self):
        for value in (None, True, [], "", "both", "keybord"):
            message = protocol.focus_v6(1, HERE)
            message["data"]["inputs"] = value
            self.assertTrue(protocol.read_focus(message, HERE)["malformed"], repr(value))


@made_up_time.each_test
class SplitFileDrag(unittest.TestCase):
    def adapter(self, platform):
        injector = mock.Mock()
        cls = load_methods(f"{platform}_app/file_drag_{platform}.py", "NativeFileDrag",
                           ["capture", "_handoff"] + (["_may_carry"] if platform == "mac" else []), {"input_injector_mac": injector,
                            "input_injector": injector, "AppHelper": mock.Mock(), "QTimer": mock.Mock()})
        adapter = cls()
        mode = owner.Owner("A", lambda: 1000)
        mode.set_input_mode("keyboard")
        adapter.controller = SimpleNamespace(owner=mode)
        adapter.app = SimpleNamespace(sender=SimpleNamespace(input_mode="keyboard"))
        adapter.paths, adapter.targets = ["synthetic-file.txt"], []
        adapter.phone_zone = SimpleNamespace(owns_drag=False)
        adapter.handing_off = adapter._closed = False
        adapter._switch = mock.Mock()
        return adapter, injector

    def test_keyboard_only_never_captures_native_file_drag(self):
        for platform in ("mac", "win"):
            adapter, _ = self.adapter(platform)
            self.assertFalse(adapter.capture(), platform)

    def test_queued_handoff_does_not_cancel_local_drag_after_mode_changes(self):
        for platform in ("mac", "win"):
            adapter, injector = self.adapter(platform)
            adapter.handing_off = True
            args = (B, "left", 0.5, None, None, list(adapter.paths))
            if platform == "mac":
                adapter._handoff(B, {"reason": "edge", "edge": "left", "offset": 0.5,
                                     "display": None, "side": None}, list(adapter.paths))
            else:
                adapter._handoff(args)
            injector.inject_key.assert_not_called()
            self.assertFalse(adapter.handing_off)
            self.assertEqual(adapter.paths, ["synthetic-file.txt"])


@made_up_time.each_test
class SplitReceiver(unittest.TestCase):
    def setUp(self):
        self.machine = Machine([entry(B, "Keyboard source")]).start()
        self.addCleanup(self.machine.stop)
        self.link = Initiator(self.machine, B)
        self.addCleanup(self.link.close)
        self.link.handshake()

    def take(self, mode, route=1):
        message = protocol.focus_v6(route, HERE, edge="left", offset=0.25)
        message["data"]["inputs"] = mode
        self.link.send(message)
        expected = {"route": route, "inputs": mode}
        if mode == "mouse":
            expected["crossing_local_held"] = False
        self.assertEqual(self.link.answer(route), ("accept", expected))
        self.assertTrue(wait_for(lambda: self.machine.responder.owner == B))

    def test_keyboard_session_filters_mouse_without_moving_receiver_pointer(self):
        self.take("keyboard")
        self.assertTrue(self.machine.responder.split_inputs)
        self.assertIsNotNone(self.link.acked(self.link.move(50, 20)))
        self.assertIsNotNone(self.link.acked(self.link.key("keydown", "a")))
        self.assertEqual(self.machine.injected(), [("key", "a", True)])
        self.assertEqual(self.machine.desktop.placed, [])
        self.assertEqual(self.machine.responder._armed, [])

    def test_mouse_session_filters_keyboard_and_accepts_mouse(self):
        self.take("mouse")
        self.assertIsNotNone(self.link.acked(self.link.key("keydown", "a")))
        self.assertIsNotNone(self.link.acked(self.link.move(2, 3)))
        self.assertEqual(self.machine.injected(), [("move", 2, 3)])

    def test_mouse_gesture_chord_is_delivered_but_physical_keyboard_is_filtered(self):
        self.take("mouse")
        self.assertIsNotNone(self.link.acked(self.link.key("keydown", "a")))
        for message in (protocol.key_msg("keydown", "ctrl"), protocol.scroll_msg(1),
                        protocol.key_msg("keyup", "ctrl")):
            if message["type"] != "scroll":
                message["data"]["pointer_gesture"] = True
            self.assertIsNotNone(self.link.acked(self.link.input(message)))
        self.assertEqual(self.machine.injected(), [
            ("key", "ctrl", True), ("scroll", 1, 0.0, "line"), ("key", "ctrl", False)])

    def test_rearm_cannot_change_category_while_a_key_is_held(self):
        self.take("keyboard")
        self.assertIsNotNone(self.link.acked(self.link.key("keydown", "ctrl")))
        message = protocol.focus_v6(2, HERE, stay=True)
        message["data"]["inputs"] = "mouse"
        self.link.send(message)
        self.assertEqual(self.link.answer(2)[0], "refuse")
        self.assertIsNotNone(self.link.acked(self.link.key("keyup", "ctrl")))
        self.assertEqual(self.machine.injected(), [("key", "ctrl", True), ("key", "ctrl", False)])

    def test_disconnect_releases_remote_modifier_and_clears_split_guard(self):
        self.take("keyboard")
        self.assertIsNotNone(self.link.acked(self.link.key("keydown", "shift")))
        self.link.close()
        self.assertTrue(wait_for(lambda: self.machine.responder.owner is None))
        self.assertFalse(self.machine.responder.split_inputs)
        self.assertEqual(self.machine.injected(), [("key", "shift", True), ("key", "shift", False)])
