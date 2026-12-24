"""Separate incoming leases, exercised through authenticated encrypted links."""

import functools
import socket
import unittest
from unittest import mock

from core import protocol, receiver
from core.tests import made_up_time
from core.tests.responder_harness import B, C, D, HERE, Initiator, Machine, entry, wait_for


@made_up_time.each_test
class IndependentSources(unittest.TestCase):
    def setUp(self):
        self.enabled = True
        self.sources = {"keyboard": "", "mouse": ""}
        constructor = functools.partial(
            receiver.LinkResponder, independent_sources=lambda: self.enabled,
            input_sources=lambda: self.sources)
        with mock.patch.object(receiver, "LinkResponder", constructor):
            self.machine = Machine(
                [entry(B, "Keyboard", side="left"), entry(C, "Pointer", side="right"), entry(D, "Other")],
                [{"peer": protocol.id_text(C), "kind": "edge"}]).start()
        self.addCleanup(self.machine.stop)
        self.r = self.machine.responder

    def link(self, peer):
        link = Initiator(self.machine, peer)
        link.handshake()
        self.assertTrue(wait_for(lambda: peer in self.r.links()))
        self.addCleanup(link.close)
        return link

    def take(self, link, mode, expected="accept", **fields):
        route = link.route + 1
        message = protocol.focus_v6(route, HERE, **fields)
        if mode != "both":
            message["data"]["inputs"] = mode
        link.route = route
        link.send(message)
        answer = link.answer(route)
        self.assertIsNotNone(answer)
        self.assertEqual(answer[0], expected, answer)
        return answer[1]

    def input(self, link, message):
        self.assertIsNotNone(link.acked(link.input(message)))

    def key(self, link, kind, name, gesture=False):
        message = protocol.key_msg(kind, name)
        if gesture:
            message["data"]["pointer_gesture"] = True
        self.input(link, message)

    def disconnect(self, link):
        link.sock.shutdown(socket.SHUT_RDWR)
        link.close()
        self.assertTrue(wait_for(lambda: link.peer not in self.r.links()))

    def pair(self):
        b, c = self.link(B), self.link(C)
        self.take(b, "keyboard")
        self.take(c, "mouse")
        return b, c

    def test_concurrent_sources_inject_only_their_category(self):
        b, c = self.pair()
        self.key(b, "keydown", "a")
        self.input(c, protocol.mousemove_msg(3, 4))
        self.key(c, "keydown", "z")
        self.input(b, protocol.mousemove_msg(9, 9))
        self.assertEqual(self.machine.injected(), [("key", "a", True), ("move", 3, 4)])
        self.assertEqual((self.r.keyboard_owner, self.r.pointer_owner), (B, C))
        self.assertEqual(self.r.owner, C)
        self.assertEqual(self.r.input_mode, "both")
        self.assertTrue(self.r.split_inputs)
        self.assertTrue(self.r.driven)

    def test_combined_selected_source_keeps_local_crossing_from_ending_keyboard(self):
        link = self.link(B)
        self.take(link, "both")
        self.assertTrue(self.r.split_inputs)
        self.assertEqual(self.r.keyboard_owner, B)
        self.assertEqual(self.r.pointer_owner, B)

    def test_pointer_gesture_cannot_bypass_keyboard_source_selection(self):
        c = self.link(C)
        for source in ("local", protocol.id_text(B)):
            with self.subTest(source=source):
                self.sources = {"keyboard": source, "mouse": protocol.id_text(C)}
                self.take(c, "mouse")
                self.key(c, "keydown", "r", gesture=True)
                self.key(c, "keyup", "r", gesture=True)
                self.assertEqual(self.machine.injected(), [])

    def test_pointer_gesture_cannot_hold_modifiers(self):
        c = self.link(C)
        self.sources = {"keyboard": "local", "mouse": protocol.id_text(C)}
        self.take(c, "mouse")
        for name in ("ctrl", "alt", "cmd", "shift", "ctrl_r", "alt_r", "cmd_r", "shift_r"):
            with self.subTest(key=name):
                self.key(c, "keydown", name, gesture=True)
                self.assertFalse(any(call[0] == "key" for call in self.machine.injected()))
                self.input(c, protocol.mousemove_msg(0, 0))
                self.key(c, "keydown", "r", gesture=True)
                self.key(c, "keyup", name, gesture=True)
                self.assertFalse(any(call[0] == "key" for call in self.machine.injected()))

    def test_pointer_gesture_accepts_only_complete_shortcuts(self):
        c = self.link(C)
        self.sources = {"keyboard": "local", "mouse": protocol.id_text(C)}
        self.take(c, "mouse")
        for modifier, key in (("cmd", "="), ("cmd", "-"), ("cmd", "["), ("cmd", "]"),
                              ("alt", "left"), ("alt", "right")):
            with self.subTest(modifier=modifier, key=key):
                before = self.machine.injected()
                self.key(c, "keydown", modifier, gesture=True)
                for kind in ("keydown", "keyup"):
                    message = protocol.key_msg(kind, key, us=key if len(key) == 1 else None)
                    message["data"]["pointer_gesture"] = True
                    self.input(c, message)
                self.assertEqual(self.machine.injected(), before)
                self.key(c, "keyup", modifier, gesture=True)
                self.assertEqual(self.machine.injected(), before + [
                    ("key", modifier, True), ("key", key, True),
                    ("key", key, False), ("key", modifier, False)])
        for direction in (-1, 1):
            with self.subTest(scroll=direction):
                before = self.machine.injected()
                self.key(c, "keydown", "ctrl", gesture=True)
                self.input(c, protocol.scroll_msg(direction))
                self.assertEqual(self.machine.injected(), before)
                self.key(c, "keyup", "ctrl", gesture=True)
                self.assertEqual(self.machine.injected(), before + [
                    ("key", "ctrl", True), ("scroll", direction, 0.0, "line"),
                    ("key", "ctrl", False)])

    def test_pointer_gesture_rejects_character_override(self):
        c = self.link(C)
        self.take(c, "mouse")
        self.key(c, "keydown", "cmd", gesture=True)
        for kind in ("keydown", "keyup"):
            message = protocol.key_msg(kind, "[", us="r")
            message["data"]["pointer_gesture"] = True
            self.input(c, message)
        self.key(c, "keyup", "cmd", gesture=True)
        self.assertEqual(self.machine.injected(), [])

    def test_incomplete_pointer_gesture_cannot_modify_keyboard_source(self):
        b, c = self.pair()
        self.key(c, "keydown", "cmd", gesture=True)
        self.key(b, "keydown", "r")
        self.key(b, "keyup", "r")
        self.assertEqual(self.machine.injected(), [("key", "r", True), ("key", "r", False)])

    def test_default_policy_still_refuses_a_second_source(self):
        self.enabled = False
        b, c = self.link(B), self.link(C)
        self.take(b, "keyboard")
        answer = self.take(c, "mouse", expected="refuse")
        self.assertEqual(answer["why"], "owned")

    def test_only_pointer_source_arms_and_crosses_its_zones(self):
        b, c = self.link(B), self.link(C)
        self.take(c, "mouse")
        self.take(b, "keyboard")
        self.input(c, protocol.mousemove_msg(-200, 0))
        self.machine.desktop.cursor = (1919, 500)
        self.input(b, protocol.mousemove_msg(200, 0))
        self.assertIsNone(b.expect(protocol.MSG_SWITCH, timeout=0.05))
        self.input(c, protocol.mousemove_msg(200, 0))
        self.assertEqual(c.expect(protocol.MSG_SWITCH)["next"], protocol.id_text(C))
        self.assertEqual((self.r.keyboard_owner, self.r.pointer_owner), (B, C))

    def test_pointer_disconnect_releases_only_pointer_presses(self):
        b, c = self.pair()
        self.key(b, "keydown", "ctrl")
        self.input(c, {"type": "mousedown", "data": {"button": "left"}})
        self.disconnect(c)
        self.assertEqual(self.r.keyboard_owner, B)
        self.assertIsNone(self.r.pointer_owner)
        self.assertEqual(self.machine.injected(), [
            ("key", "ctrl", True), ("button", "left", True), ("button", "left", False)])
        self.assertNotIn(None, self.machine.owners)
        self.assertNotIn(("release_all",), self.machine.injector.seen())
        self.key(b, "keyup", "ctrl")
        self.assertEqual(self.machine.injected()[-1], ("key", "ctrl", False))
    def test_keyboard_disconnect_keeps_pointer_and_releases_held_key(self):
        b, c = self.pair()
        self.key(b, "keydown", "shift")
        self.disconnect(b)
        self.assertEqual((self.r.keyboard_owner, self.r.pointer_owner), (None, C))
        self.input(c, protocol.mousemove_msg(4, 5))
        self.assertEqual(self.machine.injected(), [
            ("key", "shift", True), ("key", "shift", False), ("move", 4, 5)])

    def test_gesture_modifier_release_does_not_release_keyboard_modifier(self):
        b, c = self.pair()
        self.key(b, "keydown", "ctrl")
        self.key(c, "keydown", "ctrl", gesture=True)
        self.key(c, "keyup", "ctrl", gesture=True)
        self.assertEqual(self.machine.injected(), [("key", "ctrl", True)])
        self.key(b, "keyup", "ctrl")
        self.assertEqual(self.machine.injected(), [("key", "ctrl", True), ("key", "ctrl", False)])

    def test_keyboard_release_follows_rejected_gesture_modifier(self):
        b, c = self.pair()
        self.key(c, "keydown", "shift", gesture=True)
        self.key(b, "keydown", "shift")
        self.disconnect(b)
        self.assertEqual(self.machine.injected(), [("key", "shift", True), ("key", "shift", False)])
        self.key(c, "keyup", "shift", gesture=True)
        self.assertEqual(self.machine.injected()[-1], ("key", "shift", False))

    def test_unmatched_release_cannot_lift_another_sources_press(self):
        b, c = self.pair()
        self.key(b, "keydown", "alt")
        self.key(c, "keyup", "alt", gesture=True)
        self.assertEqual(self.machine.injected(), [("key", "alt", True)])

    def test_pinned_and_local_categories_reject_incompatible_take_atomically(self):
        self.sources = {"keyboard": protocol.id_text(B), "mouse": "local"}
        b, c = self.link(B), self.link(C)
        refusal = self.take(c, "keyboard", expected="refuse")
        self.assertEqual(refusal["why"], "not_allowed")
        self.assertEqual(refusal["input_permission"], "input_sources")
        self.assertEqual(self.take(b, "both", expected="refuse")["why"], "not_allowed")
        self.assertIsNone(self.r.owner)
        self.take(b, "keyboard")
        self.key(b, "keydown", "a")
        self.assertEqual(self.machine.injected(), [("key", "a", True)])

    def test_source_selection_releases_old_source_before_new_press(self):
        b, c = self.pair()
        d = self.link(D)
        self.key(b, "keydown", "shift")
        self.sources["keyboard"] = protocol.id_text(D)
        self.r.input_sources_changed()
        self.assertIsNone(self.r.keyboard_owner)
        self.assertEqual(self.r.pointer_owner, C)
        self.take(d, "keyboard")
        self.key(d, "keydown", "x")
        self.assertEqual(self.machine.injected(), [
            ("key", "shift", True), ("key", "shift", False), ("key", "x", True)])

    def test_turning_independent_sources_off_releases_every_lease(self):
        b, c = self.pair()
        self.key(b, "keydown", "ctrl")
        self.input(c, {"type": "mousedown", "data": {"button": "left"}})
        self.enabled = False
        self.r.input_sources_changed()
        self.assertFalse(self.r.driven)
        self.assertIsNone(self.r.owner)
        self.assertIn(("key", "ctrl", False), self.machine.injected())
        self.assertIn(("button", "left", False), self.machine.injected())

    def test_unchanged_policy_preserves_both_leases_and_held_keys(self):
        b, c = self.pair()
        self.key(b, "keydown", "ctrl")
        owners = list(self.machine.owners)
        self.r.input_sources_changed()
        self.r.input_sources_changed()
        self.assertEqual((self.r.keyboard_owner, self.r.pointer_owner), (B, C))
        self.assertEqual(self.machine.injected(), [("key", "ctrl", True)])
        self.assertEqual(self.machine.owners, owners)

    def test_pointer_let_go_keeps_keyboard_and_its_held_modifier(self):
        b, c = self.pair()
        self.key(b, "keydown", "ctrl")
        self.key(c, "keydown", "ctrl", gesture=True)
        c.let_go()
        self.assertTrue(wait_for(lambda: self.r.pointer_owner is None))
        self.assertEqual(self.r.keyboard_owner, B)
        self.assertEqual(self.machine.injected(), [("key", "ctrl", True)])
        self.key(b, "keyup", "ctrl")
        self.assertEqual(self.machine.injected()[-1], ("key", "ctrl", False))

    def test_idle_keyboard_takeover_preserves_pointer_and_releases_before_press(self):
        b, c = self.pair()
        d = self.link(D)
        self.key(b, "keydown", "shift")
        with mock.patch.object(receiver, "IDLE_TAKEOVER_SECONDS", 0):
            self.take(d, "keyboard")
        self.assertEqual((self.r.keyboard_owner, self.r.pointer_owner), (D, C))
        self.key(d, "keydown", "x")
        self.assertEqual(self.machine.injected(), [
            ("key", "shift", True), ("key", "shift", False), ("key", "x", True)])

    def test_send_home_forces_both_unresponsive_sources_to_release(self):
        b, c = self.pair()
        self.key(b, "keydown", "ctrl")
        self.input(c, {"type": "mousedown", "data": {"button": "left"}})
        with mock.patch.object(receiver, "FORCED_END_SECONDS", 0.05):
            self.assertTrue(self.r.send_home())
            self.assertIsNotNone(b.expect(protocol.MSG_SWITCH))
            self.assertIsNotNone(c.expect(protocol.MSG_SWITCH))
            self.assertTrue(wait_for(lambda: not self.r.driven))
        self.assertIn(("key", "ctrl", False), self.machine.injected())
        self.assertIn(("button", "left", False), self.machine.injected())

    def test_text_brackets_keyboard_modifier_after_rejected_gesture_modifiers(self):
        b, c = self.pair()
        self.key(b, "keydown", "ctrl")
        self.key(c, "keydown", "ctrl", gesture=True)
        self.key(c, "keydown", "shift", gesture=True)
        self.input(b, protocol.text_msg("hello"))
        self.assertEqual(self.machine.injected(), [
            ("key", "ctrl", True), ("key", "ctrl", False), ("text", "hello"),
            ("key", "ctrl", True)])
        self.key(b, "keyup", "ctrl")
        self.assertEqual(self.machine.injected()[-1], ("key", "ctrl", False))
        self.key(c, "keyup", "ctrl", gesture=True)
        self.assertEqual(self.machine.injected()[-1], ("key", "ctrl", False))

    def test_shared_modifier_categories_on_one_link_keep_the_final_release(self):
        b = self.link(B)
        self.take(b, "both")
        self.key(b, "keydown", "ctrl")
        self.key(b, "keydown", "ctrl", gesture=True)
        self.input(b, protocol.scroll_msg(1))
        self.key(b, "keyup", "ctrl", gesture=True)
        self.assertEqual(self.machine.injected(), [("key", "ctrl", True), ("scroll", 1, 0.0, "line")])
        self.key(b, "keyup", "ctrl")
        self.assertEqual(self.machine.injected()[-1], ("key", "ctrl", False))
        self.key(b, "keyup", "ctrl", gesture=True)
        self.assertEqual(self.machine.injected()[-1], ("key", "ctrl", False))

    def test_last_source_let_go_returns_only_its_clipboard_visit(self):
        b, c = self.pair()
        b.send(protocol.clipboard_msg("not representative"))
        self.assertIsNotNone(b.acked(b.move(0, 0)))
        self.assertEqual(self.machine.clipboard.set_calls, [])
        c.let_go()
        self.assertTrue(wait_for(lambda: self.r.pointer_owner is None))
        self.machine.clipboard.copy("copied after pointer left")
        b.let_go()
        self.assertEqual(b.expect(protocol.MSG_CLIPBOARD), {"text": "copied after pointer left"})
        self.assertIsNone(c.expect(protocol.MSG_CLIPBOARD, timeout=0.05))

    def test_revoking_keyboard_permission_leaves_pointer_and_releases_keys(self):
        b, c = self.pair()
        self.key(b, "keydown", "alt")
        self.machine.settings.peer(protocol.id_text(B))["allow_drive"] = False
        self.r.peers_changed()
        self.assertEqual((self.r.keyboard_owner, self.r.pointer_owner), (None, C))
        self.assertEqual(self.machine.injected(), [("key", "alt", True), ("key", "alt", False)])

    def test_replaced_keyboard_link_releases_its_keys_without_ending_pointer(self):
        b, c = self.pair()
        self.key(b, "keydown", "shift")
        replacement = self.link(B)
        self.assertTrue(wait_for(lambda: self.r.keyboard_owner is None))
        self.assertEqual(self.r.pointer_owner, C)
        self.take(replacement, "keyboard")
        self.key(replacement, "keydown", "x")
        self.assertEqual(self.machine.injected(), [
            ("key", "shift", True), ("key", "shift", False), ("key", "x", True)])

    def test_stop_releases_all_sources(self):
        b, c = self.pair()
        self.key(b, "keydown", "shift")
        self.input(c, {"type": "mousedown", "data": {"button": "left"}})
        self.machine.stop()
        self.assertFalse(self.r.driven)
        self.assertEqual((self.r.keyboard_owner, self.r.pointer_owner), (None, None))
        self.assertIn(("key", "shift", False), self.machine.injected())
        self.assertIn(("button", "left", False), self.machine.injected())

    def test_final_keyup_failure_is_retried_on_source_disconnect(self):
        b, c = self.pair()
        self.key(b, "keydown", "ctrl")
        inject = self.machine.injector.inject_key
        failures = []

        def transient_failure(key, down, us=None):
            if not down and not failures:
                failures.append(key)
                raise RuntimeError("synthetic keyup failure")
            inject(key, down, us)

        self.machine.injector.inject_key = transient_failure
        with self.assertLogs(receiver.LOGGER, level="ERROR"):
            self.key(b, "keyup", "ctrl")
        self.disconnect(b)
        self.assertEqual(self.r.pointer_owner, C)
        self.assertEqual(self.machine.injected(), [("key", "ctrl", True), ("key", "ctrl", False)])

    def test_last_source_ends_with_injector_backstop_but_first_source_does_not(self):
        b, c = self.pair()
        self.disconnect(c)
        self.assertNotIn(("release_all",), self.machine.injector.seen())
        self.disconnect(b)
        self.assertEqual(self.machine.injector.seen(), [("release_all",)])

    def test_disconnect_retries_failed_key_release_after_rejected_pointer_modifier(self):
        b, c = self.pair()
        self.key(b, "keydown", "ctrl")
        self.key(c, "keydown", "shift", gesture=True)
        inject = self.machine.injector.inject_key
        attempts = []

        def transient_failure(key, down, us=None):
            if key == "ctrl" and not down:
                attempts.append(key)
                if len(attempts) == 1:
                    raise RuntimeError("synthetic disconnect release failure")
            inject(key, down, us)

        self.machine.injector.inject_key = transient_failure
        with self.assertLogs(receiver.LOGGER, level="ERROR"):
            self.disconnect(b)
        self.assertEqual(attempts, ["ctrl", "ctrl"])
        self.assertEqual(self.r.pointer_owner, C)
        self.assertEqual(self.machine.injected(), [
            ("key", "ctrl", True), ("key", "ctrl", False)])
        self.assertNotIn(("release_all",), self.machine.injector.seen())
        self.key(c, "keyup", "shift", gesture=True)
        self.assertEqual(self.machine.injected()[-1], ("key", "ctrl", False))

    def test_revocation_retries_failed_button_release_without_lifting_keyboard_modifier(self):
        b, c = self.pair()
        self.key(b, "keydown", "ctrl")
        self.input(c, {"type": "mousedown", "data": {"button": "left"}})
        inject = self.machine.injector.inject_mouse_button
        attempts = []

        def transient_failure(button, down):
            if not down:
                attempts.append(button)
                if len(attempts) == 1:
                    raise RuntimeError("synthetic revocation release failure")
            inject(button, down)

        self.machine.injector.inject_mouse_button = transient_failure
        self.machine.settings.peer(protocol.id_text(C))["allow_drive"] = False
        with self.assertLogs(receiver.LOGGER, level="ERROR"):
            self.r.peers_changed()
        self.assertEqual(attempts, ["left", "left"])
        self.assertEqual((self.r.keyboard_owner, self.r.pointer_owner), (B, None))
        self.assertEqual(self.machine.injected(), [
            ("key", "ctrl", True), ("button", "left", True), ("button", "left", False)])
        self.assertNotIn(("release_all",), self.machine.injector.seen())
        self.key(b, "keyup", "ctrl")
        self.assertEqual(self.machine.injected()[-1], ("key", "ctrl", False))
