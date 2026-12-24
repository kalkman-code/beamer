"""Motion stays bounded without mistaking a busy receiver for a dead peer."""

import threading
import time
import unittest
import collections
import queue
from types import SimpleNamespace

from core import link as link_module, owner, protocol
from core.tests import made_up_time
from core.tests.app_methods import load_methods
from core.tests.test_link import Side


@made_up_time.each_test
class MotionFlowTests(unittest.TestCase):
    def test_non_motion_queue_and_clipboard_barriers_do_not_consult_motion_capabilities(self):
        sender_type = load_methods("win_app/sender.py", "LinkSender", ["_queue", "_deliver", "_merged_move"],
                                   {"owner_module": owner, "protocol": protocol, "queue": queue,
                                    "MODIFIER_KEYS": frozenset()})
        sender = sender_type()
        sender.links = SimpleNamespace()
        sender._outbound = queue.Queue()
        sender._tick_event = threading.Event()
        key = owner.Send("far", protocol.key_msg("keydown", "a"))
        scroll = owner.Send("far", protocol.scroll_msg(1, 0, "line"))
        sender._queue([key, scroll, owner.Send("far", protocol.mousemove_msg(1, 1))])
        self.assertEqual(sender._outbound.qsize(), 3)
        sender._clip_lock = threading.Lock()
        sender._clip_wait = {"far": collections.deque([key])}
        sender._deliver(scroll)
        sender._deliver(owner.Send("far", protocol.mousemove_msg(1, 1)))
        self.assertEqual(len(sender._clip_wait["far"]), 3)

    def test_sender_clipboard_wait_coalesces_motion_without_crossing_a_key(self):
        sender_type = load_methods("win_app/sender.py", "LinkSender", ["_deliver", "_merged_move"],
                                   {"owner_module": owner, "protocol": protocol})
        sender = sender_type()
        peer = "far"
        sender._clip_lock = threading.Lock()
        sender.links = SimpleNamespace(caps=lambda _: {"motion_path"})
        sender._clip_wait = {peer: collections.deque()}
        for index in range(1000):
            sender._deliver(owner.Send(peer, protocol.mousemove_msg(1, 1 if index % 2 else -1)))
        sender._deliver(owner.Send(peer, protocol.key_msg("keydown", "a")))
        sender._deliver(owner.Send(peer, protocol.mousemove_msg(2, 3)))
        waiting = sender._clip_wait[peer]
        self.assertLessEqual(len(waiting), 18)
        self.assertEqual(sum(a.message["data"]["dx"] for a in list(waiting)[:-2]), 1000)
        self.assertEqual(sum(a.message["data"]["dy"] for a in list(waiting)[:-2]), 0)
        self.assertEqual(waiting[-2].message["type"], "keydown")

    def setUp(self):
        self.now = [10.0]
        side = Side()
        self.link = side.link(clock=lambda: self.now[0])
        self.link.peer_id = side.peer()["id"]
        self.link._live = True
        self.link._caps = frozenset({"motion_path"})
        self.link._checked_at = self.link._logged_at = 10.0
        self.link._last_tx = 10.0

    def test_unsent_motion_merges_mixed_axes_and_keeps_control_order(self):
        for dx, dy in ((1, 0), (0, 2), (3, 4)):
            self.assertTrue(self.link.send_input(protocol.mousemove_msg(dx, dy)))
        self.assertTrue(self.link.send_input(protocol.key_msg("keydown", "a")))
        self.assertTrue(self.link.send_input(protocol.mousemove_msg(5, 6)))
        messages = list(self.link._outbox)
        self.assertEqual([m["type"] for m in messages], ["mousemove", "keydown", "mousemove"])
        self.assertEqual(protocol.read_input(messages[0]), {"type": "mousemove", "dx": 4, "dy": 6, "seq": 3,
                                                          "samples": [[1, 0], [0, 2], [3, 4]]})
        self.assertEqual(set(self.link._queued_at), {3, 4, 5})
        self.assertEqual(self.link._queued_bytes, sum(link_module._weight(m) for m in messages))

    def test_progressing_ack_does_not_drop_a_slow_receiver(self):
        self.link._written_seq = 100
        self.link._sent_at.extend((seq, 10.0) for seq in range(1, 101))
        self.now[0] = 11.4
        self.link._ack({"seq": 1, "held_us": 0, "locked": False})
        self.now[0] = 11.6
        try:
            self.link._tick(self.now[0])
        except link_module.LinkEnded as exc:
            self.fail(f"An advancing ACK must keep a busy receiver connected: {exc}")
        self.assertTrue(self.link.live())
        self.now[0] = 11.4 + link_module.ACK_STALL_SECONDS + .01
        with self.assertRaises(link_module.LinkEnded):
            self.link._tick(self.now[0])

    def test_idle_or_duplicate_ack_cannot_keep_unprocessed_input_alive(self):
        self.link._written_seq = 1
        self.link._sent_at.append((1, 10.0))
        self.now[0] = 11.4
        self.link._ack({"seq": 0, "held_us": 0, "locked": False})
        self.now[0] = 11.6
        with self.assertRaises(link_module.LinkEnded):
            self.link._tick(self.now[0])

    def test_steady_travel_with_reversing_axis_jitter_cannot_fill_the_outbox(self):
        for index in range(10000):
            self.assertTrue(self.link.send_input(protocol.mousemove_msg(1, 1 if index % 2 else -1)))
        self.assertLessEqual(len(self.link._outbox), 157)
        self.assertEqual(sum(m["data"]["dx"] for m in self.link._outbox), 10000)
        self.assertEqual(sum(m["data"]["dy"] for m in self.link._outbox), 0)

    def test_writer_bounds_unacknowledged_input_and_resumes_on_ack(self):
        class Session:
            def seal(self, message):
                return b"x"

        class Socket:
            def send(self, frame):
                return len(frame)

            def shutdown(self, how):
                pass

            def close(self):
                pass

        sock = Socket()
        self.link._sock = sock
        for index in range(100):
            self.assertTrue(self.link.send_input(protocol.key_msg("keydown", "a")))
        worker = threading.Thread(target=self.link._write, args=(sock, Session()))
        worker.start()
        self.addCleanup(worker.join, 1)
        self.addCleanup(self.link._close)
        deadline = time.monotonic() + 1
        while self.link._written_seq < 32 and time.monotonic() < deadline:
            time.sleep(.001)
        time.sleep(.02)
        self.assertEqual(self.link._written_seq, 32)
        self.link._ack({"seq": 32, "held_us": 0, "locked": False})
        deadline = time.monotonic() + 1
        while self.link._written_seq < 64 and time.monotonic() < deadline:
            time.sleep(.001)
        self.assertEqual(self.link._written_seq, 64)

    def test_unsent_scroll_merges_same_mode_and_preserves_modifier_and_mode_barriers(self):
        self.assertTrue(self.link.send_input(protocol.scroll_msg(-4.5, 1.25, "pixel")))
        self.assertTrue(self.link.send_input(protocol.scroll_msg(-3.5, -0.25, "pixel")))
        self.assertTrue(self.link.send_input(protocol.scroll_msg(-1, 0, "line")))
        self.assertTrue(self.link.send_input(protocol.scroll_msg(-2, 1, "line")))
        self.assertTrue(self.link.send_input(protocol.key_msg("keydown", "ctrl")))
        self.assertTrue(self.link.send_input(protocol.scroll_msg(1, 0, "line")))
        self.assertTrue(self.link.send_input(protocol.key_msg("keyup", "ctrl")))
        self.assertTrue(self.link.send_input(protocol.scroll_msg(-1, 0, "line")))
        messages = list(self.link._outbox)
        self.assertEqual([m["type"] for m in messages], [
            "scroll", "scroll", "keydown", "scroll", "keyup", "scroll",
        ])
        self.assertEqual(protocol.read_input(messages[0]), {
            "type": "scroll", "dy": -8.0, "dx": 1.0, "mode": "pixel", "seq": 2,
        })
        self.assertEqual(protocol.read_input(messages[1]), {
            "type": "scroll", "dy": -3, "dx": 1, "mode": "line", "seq": 4,
        })
        self.assertEqual(protocol.read_input(messages[3]), {
            "type": "scroll", "dy": 1, "dx": 0, "mode": "line", "seq": 6,
        })
        self.assertEqual(protocol.read_input(messages[5]), {
            "type": "scroll", "dy": -1, "dx": 0, "mode": "line", "seq": 8,
        })
        self.assertEqual(set(self.link._queued_at), {2, 4, 5, 6, 7, 8})
        self.assertEqual(self.link._queued_bytes, sum(link_module._weight(m) for m in messages))
        self.assertIsNone(protocol.coalesce_scroll(
            protocol.scroll_msg(protocol.MOVE_MAX, 0, "pixel", 1),
            protocol.scroll_msg(1.0, 0, "pixel", 2),
        ))

    def test_sender_clipboard_wait_and_mac_worker_coalesce_scroll_without_crossing_keys(self):
        sender_type = load_methods("win_app/sender.py", "LinkSender", ["_queue", "_deliver", "_merged_move"],
                                   {"owner_module": owner, "protocol": protocol, "queue": queue,
                                    "MODIFIER_KEYS": frozenset()})
        sender = sender_type()
        peer = "far"
        sender.links = SimpleNamespace()
        sender._outbound = queue.Queue()
        sender._tick_event = threading.Event()
        sender._queue([
            owner.Send(peer, protocol.scroll_msg(-1.0, 0.0, "line")),
            owner.Send(peer, protocol.scroll_msg(-2.0, 0.0, "line")),
            owner.Send(peer, protocol.key_msg("keydown", "ctrl")),
            owner.Send(peer, protocol.scroll_msg(1.0, 0.0, "line")),
        ])
        queued = list(sender._outbound.queue)
        self.assertEqual(len(queued), 3)
        self.assertEqual(queued[0].message, protocol.scroll_msg(-3.0, 0.0, "line"))
        self.assertEqual(queued[1].message["type"], "keydown")
        self.assertEqual(queued[2].message, protocol.scroll_msg(1.0, 0.0, "line"))

        sender._clip_lock = threading.Lock()
        sender._clip_wait = {peer: collections.deque()}
        for _ in range(100):
            sender._deliver(owner.Send(peer, protocol.scroll_msg(-2.5, 0.5, "pixel")))
        sender._deliver(owner.Send(peer, protocol.key_msg("keydown", "ctrl")))
        sender._deliver(owner.Send(peer, protocol.scroll_msg(1.0, 0.0, "pixel")))
        waiting = list(sender._clip_wait[peer])
        self.assertEqual(len(waiting), 3)
        self.assertEqual(waiting[0].message, protocol.scroll_msg(-250.0, 50.0, "pixel"))
        self.assertEqual(waiting[1].message["type"], "keydown")
        self.assertEqual(waiting[2].message, protocol.scroll_msg(1.0, 0.0, "pixel"))

    def test_mac_translator_cancels_trackpad_momentum_on_touch_move_click_and_key(self):
        from dataclasses import dataclass
        from core import keytable
        from core.capture_types import MacDeadKeys
        from core.tests.test_mobile_pairing_config import selected_nodes

        fake_quartz = selected_nodes("mac_app/tests/bridge_fakes.py", ("FakeQuartz",), {})["FakeQuartz"]

        @dataclass
        class KeyResult:
            is_trigger: bool
            is_down: bool
            is_repeat: bool
            messages: list

        namespace = {
            "Quartz": fake_quartz,
            "KeyResult": KeyResult,
            "MacDeadKeys": MacDeadKeys,
            "MODIFIER_KEY_CODES": frozenset({0x36, 0x37, 0x38, 0x39, 0x3A, 0x3B, 0x3C, 0x3D, 0x3E}),
            "CAPS_LOCK_KEY_CODE": 0x39,
            "CHORD_MODIFIER_KEY_CODES": frozenset({0x36, 0x37, 0x3A, 0x3B, 0x3D, 0x3E}),
            "NX_DEVICE_MODIFIER_BITS": {0x3B: 0x0001},
            "_ALL_NX_DEVICE_MODIFIER_BITS": 0x0001,
            "SPECIAL_KEY_NAMES": {0x3B: "ctrl"},
            "PRINTABLE_KEY_FALLBACKS": {0x00: "a"},
            "WIRE_OTHER_BUTTONS": {2: "middle", 3: "back", 4: "forward"},
            "keytable": keytable,
            "protocol": protocol,
        }
        translator_cls = load_methods(
            "mac_app/bridge.py",
            "QuartzEventTranslator",
            ("__init__", "key_result", "mouse_messages", "button_of", "reset_mouse_accumulators",
             "_modifier_transition", "_special_key_messages", "_caps_lock_messages", "_unicode_character"),
            namespace,
        )
        translator = translator_cls(fake_quartz)

        def scroll_ev(dy, scroll_phase=0, momentum_phase=0):
            return {
                fake_quartz.kCGScrollWheelEventIsContinuous: 1,
                fake_quartz.kCGScrollWheelEventPointDeltaAxis1: dy,
                fake_quartz.kCGScrollWheelEventPointDeltaAxis2: 0.0,
                fake_quartz.kCGScrollWheelEventScrollPhase: scroll_phase,
                fake_quartz.kCGScrollWheelEventMomentumPhase: momentum_phase,
            }

        # Active finger gesture followed by momentum start/continue emits scroll messages.
        self.assertEqual(len(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-10.0, scroll_phase=1))), 1)
        self.assertEqual(len(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-8.0, scroll_phase=2))), 1)
        self.assertEqual(len(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-4.0, scroll_phase=4))), 1)
        self.assertEqual(len(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-6.0, momentum_phase=1))), 1)
        self.assertTrue(translator._in_momentum)

        # Touching the trackpad (MayBegin = 128, dy=0) cancels momentum until a new gesture begins.
        self.assertEqual(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(0.0, scroll_phase=128)), [])
        self.assertFalse(translator._in_momentum)
        self.assertEqual(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-5.0, momentum_phase=2)), [])
        self.assertEqual(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(0.0, momentum_phase=3)), [])

        # New finger scroll re-enables momentum; pointer move cancels momentum.
        self.assertEqual(len(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-9.0, scroll_phase=1))), 1)
        self.assertEqual(len(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-6.0, momentum_phase=1))), 1)
        self.assertEqual(
            translator.mouse_messages(
                fake_quartz.kCGEventMouseMoved,
                {fake_quartz.kCGMouseEventDeltaX: 3.0, fake_quartz.kCGMouseEventDeltaY: 1.0},
            ),
            [{"type": "mousemove", "data": {"dx": 3, "dy": 1}}],
        )
        self.assertEqual(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-5.0, momentum_phase=2)), [])

        # Modifier key press (e.g. Ctrl) cancels momentum so coasting never becomes Ctrl+Wheel zoom.
        self.assertEqual(len(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-9.0, scroll_phase=1))), 1)
        self.assertEqual(len(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-6.0, momentum_phase=1))), 1)
        translator.key_result(
            fake_quartz.kCGEventFlagsChanged,
            {fake_quartz.kCGKeyboardEventKeycode: 0x3B, "flags": fake_quartz.kCGEventFlagMaskControl | 0x0001},
            None,
            {},
        )
        self.assertEqual(translator.mouse_messages(fake_quartz.kCGEventScrollWheel, scroll_ev(-4.0, momentum_phase=2)), [])


if __name__ == "__main__":
    unittest.main()
