"""What the responder does with its owner's input: `ack` and `held_us` (WIRE.md section 9),
`text` (section 10), liveness, and the lock screen, over real sockets on loopback against
LinkResponder."""

import threading
import time
import unittest
from unittest import mock

from core import protocol, receiver, return_edge
from core.tests import pngs
from core.tests import made_up_time
from core.tests.responder_harness import B, C, TOKENS, Initiator, Machine, entry, wait_for


@made_up_time.each_test
class Case(unittest.TestCase):
    caps = None

    def setUp(self):
        kwargs = {} if self.caps is None else {"caps": self.caps}
        self.machine = Machine([entry(B, "Bee"), entry(C, "Sea")], **kwargs).start()
        self.addCleanup(self.machine.stop)

    def owner(self, peer=B):
        link = Initiator(self.machine, peer)
        self.addCleanup(link.close)
        link.handshake()
        route = link.take()
        self.assertEqual(link.answer(route)[0], protocol.MSG_ACCEPT)
        return link


class Acks(Case):
    def test_held_us_is_in_every_ack_and_zero_before_any_input(self):
        link = Initiator(self.machine, B)
        self.addCleanup(link.close)
        link.handshake()
        first = link.expect(protocol.MSG_ACK, timeout=1.0)
        self.assertEqual(first, {"seq": 0, "held_us": 0})

    def test_a_heartbeat_that_repeats_a_seq_carries_held_us_zero(self):
        link = self.owner()
        seq = link.key("keydown", "a")
        self.assertIsNotNone(link.acked(seq))
        repeat = link.expect(protocol.MSG_ACK, timeout=1.0)
        self.assertEqual(repeat, {"seq": seq, "held_us": 0})

    def test_a_lone_event_is_acknowledged_at_once(self):
        # The responder's own measure of how long it held the ack says "at once": a coalesced ack
        # holds it ACK_COALESCE_SECONDS. A wall-clock bound on the round trip failed under a build.
        link = self.owner()
        link.expect(protocol.MSG_ACK, timeout=1.0)
        time.sleep(0.05)
        sent = time.monotonic()
        seq = link.key("keydown", "a")
        ack = link.acked(seq)
        self.assertLess(time.monotonic() - sent, 0.5)
        self.assertLess(ack["held_us"], receiver.ACK_COALESCE_SECONDS * 1_000_000)

    def test_a_burst_is_one_ack_at_the_end_of_15_ms(self):
        # Socket sends can be scheduled more than 15 ms apart. Drive the real writer's clock
        # and condition wake-ups so these inputs are guaranteed to form one burst.
        now = 0.0
        sent = []
        sock, session = mock.Mock(), mock.Mock()

        def seal(message):
            sent.append(message)
            return b"frame"

        def send(frame):
            nonlocal now
            if len(sent) == 1:
                for seq, now in ((2, 0.025), (3, 0.027), (4, 0.030)):
                    link.dealt_with(seq)
            else:
                link.closed.set()
            return len(frame)

        def wake(timeout):
            nonlocal now
            self.assertEqual(len(sent), 1)
            self.assertAlmostEqual(timeout, 0.035 - now)
            now = next(wake_times)

        session.seal.side_effect = seal
        sock.send.side_effect = send
        wake_times = iter((0.034, 0.035))
        with mock.patch.object(receiver, "time") as clock:
            clock.monotonic.side_effect = lambda: now
            link = receiver._Link(sock, session, B, None, "loopback", "Bee", [], None, [], True)
            now = 0.020
            link.dealt_with(1)
            with mock.patch.object(link.cond, "wait", side_effect=wake) as wait:
                self.machine.responder._writer(link)
            self.assertEqual(wait.call_count, 2)
        self.assertEqual(sent, [protocol.ack_v6(1, 0), protocol.ack_v6(4, 5000)])
        self.assertEqual(link.acked, 4)
        self.assertIsNone(link.pending_since)

    def test_the_ack_timing_rule(self):
        # Timed from the last ack: at once when 15 ms have passed, else 15 ms after it; a heartbeat 0.4 s after.
        self.assertEqual(receiver.ack_due(last_ack_at=10.0, pending_since=10.020), 10.020)
        self.assertEqual(receiver.ack_due(last_ack_at=10.0, pending_since=10.005), 10.015)
        self.assertEqual(receiver.ack_due(last_ack_at=10.0, pending_since=None), 10.4)


class Liveness(Case):
    def test_fast_overlapping_typing_arrives_in_order_without_missing_keys(self):
        link = self.owner()
        expected = []
        for _ in range(100):
            for name, down in (("shift", True), ("a", True), ("b", True), ("a", False),
                               ("b", False), ("shift", False), ("o", True), ("o", True),
                               ("o", False), ("o", True), ("o", False)):
                seq = link.key("keydown" if down else "keyup", name)
                expected.append(("key", name, down))
        self.assertIsNotNone(link.acked(seq, timeout=10.0))
        self.assertEqual(self.machine.injected(), expected)

    def test_a_large_frame_arriving_slowly_keeps_the_link(self):
        with mock.patch.object(receiver, "LINK_READ_TIMEOUT_SECONDS", 0.5):
            link = self.owner()
            frame = link.session.seal(protocol.clipboard_msg("x" * 200000))
            chunk = len(frame) // 8 + 1
            for start in range(0, len(frame), chunk):
                with link.session.send_lock:
                    link.sock.sendall(frame[start:start + chunk])
                time.sleep(0.2)
            self.assertTrue(wait_for(lambda: self.machine.clipboard.set_calls))
            self.assertFalse(link.closed.is_set())

    def test_silence_ends_the_link(self):
        with mock.patch.object(receiver, "LINK_READ_TIMEOUT_SECONDS", 0.3):
            link = self.owner()
            self.assertTrue(link.closed.wait(2))


class Text(Case):
    def test_text_temporarily_releases_modifiers_but_keeps_other_held_input(self):
        link = self.owner()
        modifiers = ("ctrl", "ctrl_r", "alt", "alt_r", "cmd", "cmd_r", "shift", "shift_r")
        for name in modifiers:
            link.key("keydown", name)
        link.key("keydown", "a")
        link.input({"type": "mousedown", "data": {"button": "left"}})
        seq = link.input(protocol.text_msg("e\u0301\U0001f469\u200d\U0001f4bb\n\t日本語"))
        self.assertIsNotNone(link.acked(seq))
        expected = [("key", name, True) for name in modifiers] + [
            ("key", "a", True), ("button", "left", True),
        ] + [("key", name, False) for name in reversed(modifiers)] + [
            ("text", "e\u0301\U0001f469\u200d\U0001f4bb"),
            ("key", "enter", True), ("key", "enter", False),
            ("key", "tab", True), ("key", "tab", False), ("text", "日本語"),
        ] + [("key", name, True) for name in modifiers]
        self.assertEqual(self.machine.injected(), expected)
        link.close()
        released = [("button", "left", False), ("key", "a", False)] + [
            ("key", name, False) for name in reversed(modifiers)
        ]
        self.assertTrue(wait_for(lambda: self.machine.injected() == expected + released), self.machine.injected())

    def test_failed_text_restores_modifiers_and_is_acknowledged(self):
        link = self.owner()
        self.assertIsNotNone(link.acked(link.key("keydown", "ctrl")))
        with mock.patch.object(self.machine.injector, "inject_text", side_effect=RuntimeError("injection failed")):
            with self.assertLogs(receiver.LOGGER, level="ERROR"):
                self.assertIsNotNone(link.acked(link.input(protocol.text_msg("日本語"))))
        self.assertEqual(self.machine.injected(), [
            ("key", "ctrl", True), ("key", "ctrl", False), ("key", "ctrl", True),
        ])
        self.assertIsNotNone(link.acked(link.key("keyup", "ctrl")))
        self.assertEqual(self.machine.injected()[-1], ("key", "ctrl", False))

    def test_empty_or_control_only_text_does_not_toggle_modifiers(self):
        link = self.owner()
        link.key("keydown", "alt")
        for text in ("", "\r\0\x1f\x7f\x85"):
            self.assertIsNotNone(link.acked(link.input(protocol.text_msg(text))))
        self.assertEqual(self.machine.injected(), [("key", "alt", True)])

    def test_failed_modifier_release_restores_only_the_successfully_released_keys(self):
        link = self.owner()
        link.key("keydown", "ctrl")
        self.assertIsNotNone(link.acked(link.key("keydown", "shift")))
        inject = self.machine.injector.inject_key

        def fail_ctrl_release(name, down, us=None):
            if name == "ctrl" and not down:
                raise RuntimeError("release failed")
            inject(name, down, us)

        with mock.patch.object(self.machine.injector, "inject_key", side_effect=fail_ctrl_release):
            with self.assertLogs(receiver.LOGGER, level="ERROR"):
                self.assertIsNotNone(link.acked(link.input(protocol.text_msg("日本語"))))
        self.assertEqual(self.machine.injected(), [
            ("key", "ctrl", True), ("key", "shift", True),
            ("key", "shift", False), ("key", "shift", True),
        ])

    def test_one_failed_modifier_restore_does_not_skip_the_rest(self):
        link = self.owner()
        link.key("keydown", "ctrl")
        self.assertIsNotNone(link.acked(link.key("keydown", "shift")))
        inject = self.machine.injector.inject_key

        def fail_ctrl_restore(name, down, us=None):
            if name == "ctrl" and down:
                raise RuntimeError("restore failed")
            inject(name, down, us)

        with mock.patch.object(self.machine.injector, "inject_key", side_effect=fail_ctrl_restore):
            with self.assertLogs(receiver.LOGGER, level="ERROR"):
                self.assertIsNotNone(link.acked(link.input(protocol.text_msg("日本語"))))
        self.assertEqual(self.machine.injected(), [
            ("key", "ctrl", True), ("key", "shift", True),
            ("key", "shift", False), ("key", "ctrl", False), ("text", "日本語"),
            ("key", "shift", True),
        ])

    def test_committed_unicode_at_the_byte_limit_is_preserved_and_oversize_dropped(self):
        link = self.owner()
        text = "\U0001f469\u200d\U0001f4bb" * 372 + "e\u0301x"
        self.assertEqual(len(text.encode("utf-8")), 4096)
        self.assertIsNotNone(link.acked(link.input(protocol.text_msg(text))))
        self.assertEqual(self.machine.injected(), [("text", text)])
        self.assertIsNotNone(link.acked(link.input(protocol.text_msg(text + "x"))))
        self.assertEqual(self.machine.injected(), [("text", text)])

    def test_text_is_typed_as_characters_with_return_and_tab(self):
        link = self.owner()
        link.input(protocol.text_msg("é😀\na\tb\x01c\x85d\x7f"))
        expected = [("text", "é😀"), ("key", "enter", True), ("key", "enter", False), ("text", "a"),
                    ("key", "tab", True), ("key", "tab", False), ("text", "bcd")]
        self.assertTrue(wait_for(lambda: self.machine.injected() == expected), self.machine.injected())

    def test_text_over_4096_bytes_is_dropped_and_acknowledged(self):
        link = self.owner()
        seq = link.input(protocol.text_msg("é" * 2049))
        self.assertIsNotNone(link.acked(seq))
        self.assertEqual(self.machine.injected(), [])

    def test_the_pure_split(self):
        self.assertEqual(receiver.text_runs("a\r\nb\x00\x9f\x80"), ["a", "\n", "b"])
        self.assertEqual(receiver.text_runs("\t\t"), ["\t", "\t"])
        self.assertEqual(receiver.text_runs(""), [])


class WithoutCapabilities(Case):
    caps = ["clipboard"]

    def test_text_and_gestures_are_dropped_and_acknowledged(self):
        link = self.owner()
        link.input(protocol.text_msg("hello"))
        seq = link.input(protocol.gesture_msg("pinch"))
        self.assertIsNotNone(link.acked(seq))
        self.assertEqual(self.machine.injected(), [])

    def test_an_image_is_dropped_and_the_text_kept(self):
        link = self.owner()
        link.send(protocol.clipboard_msg("words", pngs.png()))
        self.assertTrue(wait_for(lambda: self.machine.clipboard.set_calls == [("words", None)]))


class Injecting(Case):
    def test_each_kind_reaches_the_injector(self):
        link = self.owner()
        link.key("keydown", "a")
        link.key("keyup", "a")
        link.move(3, -4)
        link.input({"type": "mousedown", "data": {"button": "right"}})
        link.input({"type": "mouseup", "data": {"button": "right"}})
        link.input(protocol.scroll_msg(2.5, -1, "pixel"))
        seq = link.input(protocol.gesture_msg("swipe_left"))
        self.assertIsNotNone(link.acked(seq))
        self.assertEqual(self.machine.injected(), [
            ("key", "a", True), ("key", "a", False), ("move", 3, -4), ("button", "right", True),
            ("button", "right", False), ("scroll", 2.5, -1, "pixel"), ("gesture", "swipe_left"),
        ])

    def test_a_malformed_input_is_ignored_and_the_link_stays(self):
        link = self.owner()
        link.input({"type": "mousemove", "data": {"dx": 1.5, "dy": 0}})
        seq = link.key("keydown", "b")
        self.assertIsNotNone(link.acked(seq))
        self.assertEqual(self.machine.injected(), [("key", "b", True)])

    def test_the_input_scale_applies(self):
        self.machine.responder.input_scale = receiver.InputScale(pointer=2.0)
        link = self.owner()
        seq = link.move(3, 1)
        self.assertIsNotNone(link.acked(seq))
        self.assertEqual(self.machine.injected(), [("move", 6, 2)])

    def test_a_driven_move_stops_at_the_return_seam_before_injection(self):
        from core.tests.responder_harness import ident
        a_peer = ident(130)

        self.machine.desktop._monitors = [return_edge.Rect(0, 0, 100, 100), return_edge.Rect(100, 0, 100, 100)]
        self.machine.desktop.display_map = lambda: {"0": return_edge.Rect(0, 0, 100, 100),
                                                     "1": return_edge.Rect(100, 0, 100, 100)}
        peer = next(item for item in self.machine.settings.data["peers"] if item["id"] == protocol.id_text(C))
        peer["side"] = "right"
        self.machine.settings.data["peers"].append(entry(a_peer, "Aye", side="right"))
        self.machine.settings.data["zones"] = [{"peer": protocol.id_text(a_peer), "kind": "edge",
                                                 "display": "0", "side": "right"}]
        link = Initiator(self.machine, B)
        self.addCleanup(link.close)
        link.handshake()
        route = link.take(reach=[a_peer], resistance_px=120)
        self.assertEqual(link.answer(route)[0], protocol.MSG_ACCEPT)
        self.machine.desktop.cursor = (90, 50)

        seq = link.move(200, 0)

        self.assertIsNotNone(link.acked(seq))
        self.assertEqual(self.machine.injected()[-1], ("move", 9, 0))


class LockScreen(Case):
    class Unlock:
        def __init__(self, locked=True, unlocks=True, gate=None):
            self.locked, self.unlocks, self.gate = locked, unlocks, gate
            self.started = threading.Event()

        def is_locked(self):
            return self.locked

        def ensure_unlocked(self):
            self.started.set()
            if self.gate is not None:
                self.gate.wait()
            if self.unlocks:
                self.locked = False
            return self.unlocks

    def test_a_locked_machine_answers_at_once_and_drops_input_while_it_unlocks(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        unlock = self.Unlock(gate=gate)
        self.machine.responder._unlock = unlock
        link = Initiator(self.machine, B)
        self.addCleanup(link.close)
        link.handshake()
        route = link.take()
        self.assertEqual(link.answer(route)[0], protocol.MSG_ACCEPT)
        self.assertTrue(unlock.started.wait(3))
        self.assertTrue(unlock.is_locked())
        seq = link.key("keydown", "a")
        ack = link.acked(seq)
        self.assertEqual(ack.get("locked"), True)
        self.assertEqual(self.machine.injected(), [])
        gate.set()
        self.assertTrue(wait_for(lambda: not self.machine.responder._unlocking.is_set()))
        self.assertFalse(unlock.is_locked())
        seq = link.key("keydown", "b")
        self.assertIsNotNone(link.acked(seq))
        self.assertTrue(wait_for(lambda: self.machine.injected() == [("key", "b", True)]))

    def test_a_machine_that_stays_locked_sends_its_owner_home(self):
        self.machine.responder._unlock = self.Unlock(unlocks=False)
        link = self.owner()
        switch = link.expect(protocol.MSG_SWITCH, timeout=3.0)
        self.assertEqual(switch["next"], protocol.id_text(B))
        self.assertNotIn("edge", switch)


if __name__ == "__main__":
    unittest.main()
