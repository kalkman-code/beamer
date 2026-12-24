"""Tests for the android_reverse_v1 wire codec, live Link/Receiver adapters, and service.

Covers command validation, 100 ms tick pacing, permission gating
(pointer/text/navigation/clipboard_write), loopback desktop<->Android flow,
watchdogs, mutual exclusion with forward mobile input, link attachment, and
clean teardown on disconnect. Pure non-GUI tests.
"""

from types import SimpleNamespace
import threading
import time
import unittest

from core.reverse_input import (
    ACK_TIMEOUT_SECONDS,
    CAPABILITY,
    IDLE_TIMEOUT_SECONDS,
    INFLIGHT_TIMEOUT_SECONDS,
    MAX_CAPABILITIES,
    MAX_FRAME_BYTES,
    MAX_QUEUE_DEPTH,
    MSG_REVERSE_ACCEPT,
    MSG_REVERSE_ACK,
    MSG_REVERSE_FOCUS,
    MSG_REVERSE_INPUT,
    MSG_REVERSE_PING,
    MSG_REVERSE_READY,
    MSG_REVERSE_REFUSE,
    MSG_REVERSE_STOP,
    PERMISSIONS,
    PING_INTERVAL_SECONDS,
    ReverseDesktopAdapter,
    ReverseGeometry,
    ReverseInputService,
    ReverseReceiverAdapter,
    TICK_INTERVAL_SECONDS,
    build_reverse_accept,
    build_reverse_ack,
    build_reverse_focus,
    build_reverse_input,
    build_reverse_ping,
    build_reverse_ready,
    build_reverse_refuse,
    build_reverse_stop,
    capabilities_for_peer,
    decode_wire_message,
    encode_wire_message,
    is_reverse_message,
    parse_wire_message,
    transform_natural_coords,
)
from core.tests import made_up_time


def _geometry(revision=1, rotation=0):
    return ReverseGeometry(
        revision=revision,
        display=0,
        width=1080,
        height=2400,
        rotation=rotation,
        insets=(10, 100, 20, 200),
    )


@made_up_time.each_test
class WireAndGeometryValidationTests(unittest.TestCase):
    def test_geometry_validation_and_coordinate_mapping(self):
        g = _geometry(revision=1, rotation=0)
        self.assertTrue(g.valid)
        self.assertEqual(g.map_point(0.0, 0.0), (10.0, 100.0))
        self.assertEqual(g.map_point(1.0, 1.0), (1059.0, 2199.0))
        self.assertIsNone(g.map_point(float("nan"), 0.5))
        self.assertIsNone(g.map_point(-0.01, 0.5))
        self.assertIsNone(g.map_point(1.01, 0.5))
        self.assertIsNone(g.map_point(True, 0.5))

        # Secondary display, invalid rotation, boolean fields, and zero-content insets are rejected.
        bad_dicts = [
            dict(g.to_dict(), display=1),
            dict(g.to_dict(), rotation=45),
            dict(g.to_dict(), revision=True),
            dict(g.to_dict(), width=0),
            dict(g.to_dict(), height=16385),
            dict(g.to_dict(), insets=[1080, 0, 0, 0]),
            dict(g.to_dict(), insets=[0, 2400, 0, 0]),
            dict(g.to_dict(), insets=[-1, 0, 0, 0]),
            dict(g.to_dict(), insets=[True, 0, 0, 0]),
            dict(g.to_dict(), extra=1),
        ]
        for bad in bad_dicts:
            with self.subTest(bad=bad):
                self.assertIsNone(ReverseGeometry.from_dict(bad))

    def test_natural_coordinate_rotation_transform(self):
        self.assertEqual(transform_natural_coords(0.25, 0.75, 0), (0.25, 0.75))
        self.assertEqual(transform_natural_coords(0.25, 0.75, 90), (0.25, 0.25))
        self.assertEqual(transform_natural_coords(0.25, 0.75, 180), (0.75, 0.25))
        self.assertEqual(transform_natural_coords(0.25, 0.75, 270), (0.75, 0.75))
        self.assertIsNone(transform_natural_coords(0.5, 0.5, 45))
        self.assertIsNone(transform_natural_coords(float("inf"), 0.5, 0))
        self.assertIsNone(transform_natural_coords(True, 0.5, 0))

    def test_strict_wire_codec_roundtrip_and_rejections(self):
        epoch = "a" * 32
        valid_messages = [
            build_reverse_ready(epoch, ["pointer", "text", "navigation", "clipboard_write"], _geometry()),
            build_reverse_focus(epoch, 1, 1),
            build_reverse_accept(epoch, 1, 1),
            build_reverse_refuse(epoch, 1, "busy"),
            build_reverse_input(epoch, 1, 1, 1, "tap", {"x": 0.5, "y": 0.5}),
            build_reverse_ack(epoch, 1, 1, "completed"),
            build_reverse_ping(epoch, 1),
            build_reverse_stop(epoch, 1, "user"),
        ]
        for msg in valid_messages:
            self.assertTrue(is_reverse_message(msg))
            raw = encode_wire_message(msg)
            self.assertLessEqual(len(raw), MAX_FRAME_BYTES)
            parsed = decode_wire_message(raw)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed[0], msg["type"])

        # Reject invalid UTF-8, oversized frames, NaN, duplicate JSON keys, unknown fields,
        # booleans-as-int, and duplicate permissions.
        self.assertIsNone(decode_wire_message(b"\xff\xfe"))
        self.assertIsNone(decode_wire_message(b" " * (MAX_FRAME_BYTES + 1)))
        self.assertIsNone(decode_wire_message(
            b'{"type":"reverse_ping","data":{"epoch":"' + b"a" * 32 + b'","route":1,"route":2}}'
        ))
        self.assertIsNone(decode_wire_message(
            b'{"type":"reverse_input","data":{"epoch":"' + b"a" * 32
            + b'","route":1,"geometry":1,"seq":1,"kind":"tap","payload":{"x":NaN,"y":0.5}}}'
        ))
        self.assertIsNone(parse_wire_message({"type": MSG_REVERSE_PING, "data": {"epoch": epoch, "route": 1}, "extra": 1}))
        self.assertIsNone(parse_wire_message({"type": MSG_REVERSE_PING, "data": {"epoch": epoch, "route": True}}))
        self.assertIsNone(parse_wire_message({"type": MSG_REVERSE_PING, "data": {"epoch": "A" * 32, "route": 1}}))
        self.assertIsNone(parse_wire_message({
            "type": MSG_REVERSE_READY,
            "data": {"epoch": epoch, "permissions": ["pointer", "pointer"], "geometry": _geometry().to_dict()},
        }))
        self.assertIsNone(parse_wire_message({
            "type": MSG_REVERSE_READY,
            "data": {"epoch": epoch, "permissions": [], "geometry": _geometry().to_dict()},
        }))
        self.assertIsNone(parse_wire_message({
            "type": MSG_REVERSE_REFUSE,
            "data": {"epoch": epoch, "route": 1, "why": "unknown_reason"},
        }))
        self.assertIsNone(parse_wire_message({
            "type": MSG_REVERSE_STOP,
            "data": {"epoch": epoch, "route": 1, "reason": "unknown_reason"},
        }))

        # Oversized reverse_input payload (> 8192 bytes) is rejected even before command validation.
        oversized = {
            "type": MSG_REVERSE_INPUT,
            "data": {
                "epoch": epoch,
                "route": 1,
                "geometry": 1,
                "seq": 1,
                "kind": "text",
                "payload": {"text": "x" * 9000, "editor": 1},
            },
        }
        self.assertIsNone(parse_wire_message(oversized))

    def test_capability_offer_respects_opt_in_platform_and_16_cap_limit(self):
        base = tuple(f"cap_{i}" for i in range(15))
        self.assertNotIn(CAPABILITY, capabilities_for_peer(base, "android", enabled=False))
        self.assertNotIn(CAPABILITY, capabilities_for_peer(base, "ios", enabled=True))
        offered = capabilities_for_peer(base, "android", enabled=True)
        self.assertIn(CAPABILITY, offered)
        self.assertEqual(len(offered), MAX_CAPABILITIES)

        # Already full (16 caps) must not exceed 16.
        full = tuple(f"cap_{i}" for i in range(16))
        self.assertEqual(len(capabilities_for_peer(full, "android", enabled=True)), MAX_CAPABILITIES)
        self.assertNotIn(CAPABILITY, capabilities_for_peer(full, "android", enabled=True))


@made_up_time.each_test
class ReverseAdapterPermissionAndCommandTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.sent = []
        self.acks = []
        self.stops = []
        self.sender_is_active = False

    def _make_adapter(self, *, local_platform="macos", peer_platform="android",
                      local_caps=(CAPABILITY,), peer_caps=(CAPABILITY,), authenticated=True):
        return ReverseDesktopAdapter(
            "conn-1",
            peer_id="phone-1",
            local_platform=local_platform,
            peer_platform=peer_platform,
            local_caps=local_caps,
            peer_caps=peer_caps,
            authenticated=authenticated,
            send=self.sent.append,
            clock=lambda: self.now,
            sender_active=lambda: self.sender_is_active,
            on_ack=lambda seq, status: self.acks.append((seq, status)),
            on_stop=self.stops.append,
        )

    def _activate(self, adapter, permissions, epoch="a" * 32, revision=1):
        ready = build_reverse_ready(epoch, list(permissions), _geometry(revision=revision))
        self.assertTrue(adapter.receive(ready))
        self.assertEqual(adapter.state, "ready")
        self.assertTrue(adapter.request_focus())
        self.assertEqual(adapter.state, "focusing")
        self.assertEqual(self.sent[-1]["type"], MSG_REVERSE_FOCUS)
        route = self.sent[-1]["data"]["route"]
        self.assertTrue(adapter.receive(build_reverse_accept(epoch, route, revision)))
        self.assertEqual(adapter.state, "active")
        return route

    def test_ineligible_peers_cannot_receive_or_focus(self):
        for kwargs in (
            {"peer_platform": "ios"},
            {"peer_platform": "windows"},
            {"local_platform": "android"},
            {"local_caps": ("gestures",)},
            {"peer_caps": ("gestures",)},
            {"authenticated": False},
            {"local_caps": tuple(f"c{i}" for i in range(17))},
        ):
            with self.subTest(kwargs=kwargs):
                adapter = self._make_adapter(**kwargs)
                self.assertFalse(adapter.eligible)
                self.assertFalse(adapter.receive(build_reverse_ready("a" * 32, ["pointer"], _geometry())))
                self.assertFalse(adapter.request_focus())

    def test_permission_gating_for_all_four_categories(self):
        # 1) pointer-only allows point/tap/long_press/scroll, blocks text/navigate/clipboard_write.
        adapter = self._make_adapter()
        self._activate(adapter, {"pointer"})
        self.assertEqual(adapter.send_point(0.2, 0.3), 1)
        self.assertEqual(adapter.send_tap(0.5, 0.5), 2)
        self.assertEqual(adapter.send_long_press(0.5, 0.5), 3)
        self.assertEqual(adapter.send_scroll(0.5, 0.5, 0.0, -0.25), 4)
        self.assertIsNone(adapter.send_text("hello", 1))
        self.assertIsNone(adapter.send_navigate("back"))
        self.assertIsNone(adapter.send_clipboard_write("clip"))
        self.assertEqual(adapter.pending_count, 4)

        # 2) text-only allows valid UTF-8 text with positive editor int, blocks NUL/empty/>4096B/others.
        self.sent.clear()
        adapter = self._make_adapter()
        self._activate(adapter, {"text"}, epoch="b" * 32)
        self.assertIsNone(adapter.send_tap(0.5, 0.5))
        self.assertIsNone(adapter.send_text("", 1))
        self.assertIsNone(adapter.send_text("a\x00b", 1))
        self.assertIsNone(adapter.send_text("£" * 2049, 1))  # 4098 UTF-8 bytes
        self.assertIsNone(adapter.send_text("ok", 0))
        self.assertIsNone(adapter.send_text("ok", True))
        self.assertEqual(adapter.send_text("£" * 2048, 7), 1)  # exactly 4096 UTF-8 bytes
        self.assertEqual(self.sent[-1]["data"]["kind"], "text")
        self.assertEqual(self.sent[-1]["data"]["payload"], {"text": "£" * 2048, "editor": 7})

        # 3) navigation-only allows back/home only.
        self.sent.clear()
        adapter = self._make_adapter()
        self._activate(adapter, {"navigation"}, epoch="c" * 32)
        self.assertEqual(adapter.send_navigate("back"), 1)
        self.assertEqual(adapter.send_navigate("home"), 2)
        self.assertIsNone(adapter.send_navigate("recents"))
        self.assertIsNone(adapter.send_tap(0.5, 0.5))

        # 4) clipboard_write-only allows bounded UTF-8 text, blocks NUL/empty/>4096B/others.
        self.sent.clear()
        adapter = self._make_adapter()
        self._activate(adapter, {"clipboard_write"}, epoch="d" * 32)
        self.assertEqual(adapter.send_clipboard_write("copied text"), 1)
        self.assertIsNone(adapter.send_clipboard_write(""))
        self.assertIsNone(adapter.send_clipboard_write("a\x00b"))
        self.assertIsNone(adapter.send_clipboard_write("x" * 4097))
        self.assertIsNone(adapter.send_navigate("back"))

    def test_command_validation_rejects_bad_payloads_without_advancing_seq(self):
        adapter = self._make_adapter()
        self._activate(adapter, PERMISSIONS)
        invalid = [
            ("tap", {"x": -0.1, "y": 0.5}),
            ("tap", {"x": 1.1, "y": 0.5}),
            ("tap", {"x": float("nan"), "y": 0.5}),
            ("tap", {"x": True, "y": 0.5}),
            ("tap", {"x": 0.5, "y": 0.5, "extra": 1}),
            ("scroll", {"x": 0.5, "y": 0.5, "dx": 0.0, "dy": 0.0}),
            ("scroll", {"x": 0.5, "y": 0.5, "dx": 1.5, "dy": 0.0}),
            ("unknown", {"x": 0.5, "y": 0.5}),
        ]
        for kind, payload in invalid:
            self.assertIsNone(adapter.send_command(kind, payload))
        # Valid command still gets seq=1 because rejected commands did not advance seq.
        self.assertEqual(adapter.send_tap(0.5, 0.5), 1)

    def test_queue_depth_cap_enforced_at_8_pending(self):
        adapter = self._make_adapter()
        route = self._activate(adapter, {"pointer"})
        for expected_seq in range(1, MAX_QUEUE_DEPTH + 1):
            self.assertEqual(adapter.send_tap(0.5, 0.5), expected_seq)
        self.assertIsNone(adapter.send_tap(0.5, 0.5))
        self.assertTrue(adapter.receive(build_reverse_ack("a" * 32, route, 1, "completed")))
        self.assertEqual(adapter.send_tap(0.5, 0.5), 9)

    def test_tick_pacing_ping_cadence_and_ack_watchdog(self):
        adapter = self._make_adapter()
        self._activate(adapter, {"pointer"})
        self.sent.clear()

        # Advance in 100 ms ticks: no ping before 500 ms, exactly one ping at 500 ms and 1000 ms.
        for step in range(1, 5):
            self.now = step * TICK_INTERVAL_SECONDS
            self.assertTrue(adapter.tick())
            self.assertEqual([m for m in self.sent if m["type"] == MSG_REVERSE_PING], [])

        self.now = PING_INTERVAL_SECONDS
        self.assertTrue(adapter.tick())
        pings = [m for m in self.sent if m["type"] == MSG_REVERSE_PING]
        self.assertEqual(len(pings), 1)
        self.assertEqual(adapter.tick_count, 5)

        # Next 400 ms emits no duplicate ping; at 1.0 s emits a second ping.
        self.now = 0.9
        self.assertTrue(adapter.tick())
        self.assertEqual(len([m for m in self.sent if m["type"] == MSG_REVERSE_PING]), 1)
        self.now = 1.0
        self.assertTrue(adapter.tick())
        self.assertEqual(len([m for m in self.sent if m["type"] == MSG_REVERSE_PING]), 2)

        # Send a command at t=1.2 s; missing ack for 2.0 s stops with timeout and emits reverse_stop.
        self.now = 1.2
        self.assertEqual(adapter.send_tap(0.5, 0.5), 1)
        self.now = 1.2 + ACK_TIMEOUT_SECONDS - 0.1
        self.assertTrue(adapter.tick())
        self.now = 1.2 + ACK_TIMEOUT_SECONDS
        self.assertFalse(adapter.tick())
        self.assertEqual(adapter.state, "idle")
        self.assertEqual(adapter.reason, "timeout")
        self.assertEqual(self.sent[-1]["type"], MSG_REVERSE_STOP)
        self.assertEqual(self.sent[-1]["data"]["reason"], "timeout")

    def test_mutual_exclusion_with_forward_sender_active(self):
        adapter = self._make_adapter()
        self.assertTrue(adapter.receive(build_reverse_ready("a" * 32, ["pointer"], _geometry())))
        self.sender_is_active = True
        self.assertFalse(adapter.request_focus())
        self.assertEqual(adapter.state, "ready")

        self.sender_is_active = False
        self._activate(adapter, {"pointer"}, epoch="b" * 32)
        self.sender_is_active = True
        self.now += TICK_INTERVAL_SECONDS
        self.assertFalse(adapter.tick())
        self.assertEqual(adapter.state, "idle")
        self.assertEqual(adapter.reason, "interrupted")
        self.assertEqual(self.sent[-1]["type"], MSG_REVERSE_STOP)
        self.assertEqual(self.sent[-1]["data"]["reason"], "interrupted")

    def test_disconnect_teardown_clears_state_and_blocks_further_use(self):
        adapter = self._make_adapter()
        route = self._activate(adapter, PERMISSIONS)
        self.assertEqual(adapter.send_tap(0.5, 0.5), 1)
        self.sent.clear()

        adapter.disconnect()
        self.assertEqual(adapter.state, "disconnected")
        self.assertFalse(adapter.active)
        self.assertIsNone(adapter.ready_offer)
        self.assertIsNone(adapter.epoch)
        self.assertEqual(adapter.permissions, frozenset())
        self.assertEqual(adapter.pending_count, 0)
        self.assertEqual(adapter.reason, "disconnect")
        self.assertEqual(self.stops, ["disconnect"])
        # Disconnect never tries to send on the dead link.
        self.assertEqual(self.sent, [])

        # All operations after disconnect are safe no-ops.
        self.assertFalse(adapter.receive(build_reverse_ready("f" * 32, ["pointer"], _geometry())))
        self.assertFalse(adapter.receive(build_reverse_ack("a" * 32, route, 1, "completed")))
        self.assertFalse(adapter.request_focus())
        self.assertIsNone(adapter.send_tap(0.5, 0.5))
        self.assertFalse(adapter.tick())

    def test_foreign_stop_and_ack_ignored_and_out_of_order_ack_stops(self):
        adapter = self._make_adapter()
        route = self._activate(adapter, {"pointer"}, epoch="a" * 32)
        self.assertEqual(adapter.send_tap(0.5, 0.5), 1)
        self.assertEqual(adapter.send_tap(0.6, 0.6), 2)

        # Foreign epoch or route cannot disturb the active session.
        self.assertFalse(adapter.receive(build_reverse_stop("b" * 32, route, "user")))
        self.assertFalse(adapter.receive(build_reverse_stop("a" * 32, route + 1, "user")))
        self.assertFalse(adapter.receive(build_reverse_ack("b" * 32, route, 1, "completed")))
        self.assertTrue(adapter.active)

        # Out-of-order ack (seq 2 before seq 1) stops with failed and emits reverse_stop.
        self.assertFalse(adapter.receive(build_reverse_ack("a" * 32, route, 2, "completed")))
        self.assertEqual(adapter.state, "idle")
        self.assertEqual(adapter.reason, "failed")
        self.assertEqual(self.sent[-1]["type"], MSG_REVERSE_STOP)
        self.assertEqual(self.sent[-1]["data"]["reason"], "failed")

    def test_refuse_epoch_replay_route_monotonicity_and_local_stop_when_send_fails(self):
        fail_send = [False]
        sent = []

        def flaky_send(msg):
            if fail_send[0]:
                raise OSError("broken pipe")
            sent.append(msg)
            return True

        adapter = ReverseDesktopAdapter(
            "conn-flaky",
            peer_id="phone-2",
            local_platform="windows",
            peer_platform="android",
            local_caps=(CAPABILITY,),
            peer_caps=(CAPABILITY,),
            send=flaky_send,
            clock=lambda: self.now,
            on_stop=self.stops.append,
        )
        # Focus refused -> withdraws readiness; same epoch cannot be replayed; route increments next time.
        self.assertTrue(adapter.receive(build_reverse_ready("1" * 32, ["pointer"], _geometry(revision=1))))
        self.assertTrue(adapter.request_focus())
        self.assertEqual(adapter.route, 1)
        self.assertTrue(adapter.receive(build_reverse_refuse("1" * 32, 1, "busy")))
        self.assertEqual(adapter.state, "idle")
        self.assertEqual(adapter.refuse_reason, "busy")
        self.assertFalse(adapter.receive(build_reverse_ready("1" * 32, ["pointer"], _geometry(revision=2))))

        # Fresh epoch succeeds and allocates route 2 (never resets).
        self.assertTrue(adapter.receive(build_reverse_ready("2" * 32, ["pointer"], _geometry(revision=2))))
        # Newer ready offer before focus replaces the prior offer cleanly.
        self.assertTrue(adapter.receive(build_reverse_ready("3" * 32, ["pointer", "text"], _geometry(revision=3))))
        self.assertEqual(adapter.geometry.revision, 3)
        self.assertTrue(adapter.request_focus())
        self.assertEqual(adapter.route, 2)
        self.assertTrue(adapter.receive(build_reverse_accept("3" * 32, 2, 3)))
        self.assertTrue(adapter.active)

        # Even if send raises during stop(), local state stops cleanly.
        fail_send[0] = True
        self.assertTrue(adapter.stop("user"))
        self.assertEqual(adapter.state, "idle")
        self.assertEqual(adapter.reason, "user")

    def test_focus_timeout_and_receiver_refusal_reasons(self):
        adapter = self._make_adapter()
        self.assertTrue(adapter.receive(build_reverse_ready("e" * 32, ["pointer"], _geometry())))
        self.assertTrue(adapter.request_focus())
        self.now = ACK_TIMEOUT_SECONDS
        self.assertFalse(adapter.tick())
        self.assertEqual(adapter.state, "idle")
        self.assertEqual(adapter.reason, "timeout")
        self.assertEqual(self.sent[-1]["type"], MSG_REVERSE_STOP)

        # Receiver refusal reasons: unavailable (before ready), stale (bad geometry), busy (already active).
        rx_sent = []
        rx = ReverseReceiverAdapter("conn-rx", clock=lambda: self.now, send=rx_sent.append)
        self.assertFalse(rx.receive(build_reverse_focus("a" * 32, 1, 1)))
        self.assertEqual(rx_sent[-1], build_reverse_refuse("a" * 32, 1, "unavailable"))

        self.assertTrue(rx.publish_ready(peer_platform="linux", permissions={"pointer"}, geometry=_geometry(revision=1), epoch="a" * 32))
        self.assertFalse(rx.receive(build_reverse_focus("a" * 32, 1, 99)))
        self.assertEqual(rx_sent[-1], build_reverse_refuse("a" * 32, 1, "stale"))

        self.assertTrue(rx.receive(build_reverse_focus("a" * 32, 1, 1)))
        self.assertEqual(rx_sent[-1], build_reverse_accept("a" * 32, 1, 1))
        self.assertFalse(rx.receive(build_reverse_focus("a" * 32, 2, 1)))
        self.assertEqual(rx_sent[-1], build_reverse_refuse("a" * 32, 2, "busy"))
        self.assertTrue(rx.active)

    def test_may_send_validates_outbound_frames_against_session_state(self):
        adapter = self._make_adapter()
        epoch = "a" * 32
        self.assertFalse(adapter.may_send(build_reverse_ping(epoch, 1)))
        self.assertTrue(adapter.receive(build_reverse_ready(epoch, ["pointer"], _geometry(revision=2))))
        self.assertTrue(adapter.request_focus())
        self.assertTrue(adapter.may_send(build_reverse_focus(epoch, 1, 2)))
        self.assertFalse(adapter.may_send(build_reverse_ping(epoch, 1)))
        self.assertTrue(adapter.receive(build_reverse_accept(epoch, 1, 2)))
        self.assertTrue(adapter.may_send(build_reverse_ping(epoch, 1)))
        self.assertTrue(adapter.may_send(build_reverse_input(epoch, 1, 2, 1, "tap", {"x": 0.5, "y": 0.5})))
        self.assertFalse(adapter.may_send(build_reverse_input(epoch, 1, 2, 1, "navigate", {"action": "back"})))
        self.assertFalse(adapter.may_send(build_reverse_ready(epoch, ["pointer"], _geometry(revision=2))))


@made_up_time.each_test
class LoopbackAndServiceTests(unittest.TestCase):
    def test_end_to_end_wire_loopback_between_desktop_and_receiver_adapters(self):
        now = [0.0]
        dispatched = []
        desktop_acks = []
        desktop_stops = []
        receiver_stops = []

        # Wire-encode and wire-decode every frame to prove strict R7 framing end to end.
        desktop = None
        receiver = None

        def send_to_receiver(msg):
            raw = encode_wire_message(msg)
            parsed = decode_wire_message(raw)
            self.assertIsNotNone(parsed)
            return receiver.receive(msg, raw_bytes=raw)

        def send_to_desktop(msg):
            raw = encode_wire_message(msg)
            parsed = decode_wire_message(raw)
            self.assertIsNotNone(parsed)
            return desktop.receive(msg, raw_bytes=raw)

        desktop = ReverseDesktopAdapter(
            "conn-loop",
            peer_id="android-pixel",
            local_platform="macos",
            peer_platform="android",
            local_caps=(CAPABILITY,),
            peer_caps=(CAPABILITY,),
            send=send_to_receiver,
            clock=lambda: now[0],
            on_ack=lambda seq, status: desktop_acks.append((seq, status)),
            on_stop=desktop_stops.append,
        )
        receiver = ReverseReceiverAdapter(
            "conn-loop",
            clock=lambda: now[0],
            send=send_to_desktop,
            on_dispatch=dispatched.append,
            on_stop=receiver_stops.append,
        )

        self.assertTrue(receiver.publish_ready(
            peer_platform="macos",
            permissions={"pointer", "text", "navigation", "clipboard_write"},
            geometry=_geometry(revision=3),
            epoch="1" * 32,
        ))
        self.assertEqual(desktop.state, "ready")
        self.assertTrue(desktop.request_focus())
        self.assertEqual(desktop.state, "active")
        self.assertTrue(receiver.active)

        # Forward pointer, scroll, text (with matching editor), navigate, clipboard_write.
        receiver.set_editor(42)
        self.assertEqual(desktop.send_tap(0.5, 0.5), 1)
        self.assertEqual(desktop.send_scroll(0.5, 0.5, 0.0, 0.3), 2)
        self.assertEqual(desktop.send_text("hello world", 42), 3)
        self.assertEqual(desktop.send_navigate("back"), 4)
        self.assertEqual(desktop.send_clipboard_write("clip"), 5)

        # Commands execute serially: only seq 1 is dispatched until completed.
        self.assertEqual([c.seq for c in dispatched], [1])
        for expected_seq in range(1, 6):
            cmd = dispatched[-1]
            self.assertEqual(cmd.seq, expected_seq)
            now[0] += 0.05
            self.assertIsNotNone(receiver.complete(cmd, "completed"))

        self.assertEqual(desktop_acks, [(i, "completed") for i in range(1, 6)])
        self.assertEqual(desktop.pending_count, 0)

        # Keepalive via 100 ms ticks keeps both sides alive beyond 2 s.
        for _ in range(25):
            now[0] += TICK_INTERVAL_SECONDS
            self.assertTrue(desktop.tick())
            self.assertTrue(receiver.tick())
        self.assertTrue(desktop.active)
        self.assertTrue(receiver.active)

        # Cancellation stops both sides cleanly with matching reason.
        self.assertEqual(desktop.send_tap(0.2, 0.2), 6)
        self.assertEqual(dispatched[-1].seq, 6)
        receiver.complete(dispatched[-1], "cancelled")
        self.assertFalse(receiver.active)
        self.assertFalse(desktop.active)
        self.assertEqual(desktop_acks[-1], (6, "cancelled"))
        self.assertEqual(desktop_stops[-1], "interrupted")
        self.assertEqual(receiver_stops[-1], "interrupted")

    def test_receiver_watchdog_100ms_tick_sends_stop_on_inflight_and_idle_timeout(self):
        now = [0.0]
        sent = []
        receiver = ReverseReceiverAdapter("conn-wd", clock=lambda: now[0], send=sent.append)
        self.assertTrue(receiver.publish_ready(
            peer_platform="linux",
            permissions={"pointer"},
            geometry=_geometry(),
            epoch="2" * 32,
        ))
        self.assertTrue(receiver.receive(build_reverse_focus("2" * 32, 1, 1)))
        self.assertTrue(receiver.receive(build_reverse_input("2" * 32, 1, 1, 1, "tap", {"x": 0.5, "y": 0.5})))
        now[0] = INFLIGHT_TIMEOUT_SECONDS
        self.assertFalse(receiver.tick())
        self.assertEqual(sent[-1]["type"], MSG_REVERSE_STOP)
        self.assertEqual(sent[-1]["data"]["reason"], "timeout")

        # Idle timeout after 2,000 ms without heartbeat.
        sent.clear()
        now[0] = 0.0
        receiver = ReverseReceiverAdapter("conn-idle", clock=lambda: now[0], send=sent.append)
        self.assertTrue(receiver.publish_ready(
            peer_platform="windows",
            permissions={"pointer"},
            geometry=_geometry(),
            epoch="3" * 32,
        ))
        self.assertTrue(receiver.receive(build_reverse_focus("3" * 32, 1, 1)))
        now[0] = IDLE_TIMEOUT_SECONDS
        self.assertFalse(receiver.tick())
        self.assertEqual(sent[-1]["type"], MSG_REVERSE_STOP)
        self.assertEqual(sent[-1]["data"]["reason"], "timeout")

    def test_service_attach_link_100ms_ticker_and_clean_close(self):
        service = ReverseInputService(local_platform="macos", tick_interval=0.01)
        sent = []
        # Ineligible iOS peer is not attached.
        self.assertIsNone(service.attach(
            "conn-ios", "ios-1", peer_platform="ios",
            local_caps=(CAPABILITY,), peer_caps=(CAPABILITY,), send=sent.append,
        ))
        fake_link = SimpleNamespace(
            session="sess-android-1",
            peer_id=b"android-peer-001",
            peer_platform="android",
            own_caps=(CAPABILITY, "gestures"),
            caps=(CAPABILITY, "gestures"),
            post=sent.append,
        )
        adapter = service.attach_link(fake_link)
        self.assertIsNotNone(adapter)
        self.assertIs(service.adapter("sess-android-1"), adapter)
        self.assertIs(service.adapter_for_peer(b"android-peer-001"), adapter)

        epoch = "9" * 32
        self.assertTrue(service.receive(
            "sess-android-1",
            build_reverse_ready(epoch, ["pointer"], _geometry(revision=1)),
        ))
        self.assertTrue(adapter.request_focus())
        self.assertTrue(service.may_send("sess-android-1", build_reverse_focus(epoch, 1, 1)))

        service.start()
        deadline = time.monotonic() + 1.0
        while adapter.tick_count < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertGreaterEqual(adapter.tick_count, 3)

        service.close()
        self.assertEqual(adapter.state, "disconnected")
        self.assertEqual(service.connections(), ())
        self.assertFalse(service.may_send("sess-android-1", build_reverse_focus(epoch, 1, 1)))
        # Confirm ticker thread exited cleanly.
        self.assertFalse(any(t.name == "Beamer-reverse-input-tick" and t.is_alive() for t in threading.enumerate()))


if __name__ == "__main__":
    unittest.main()
