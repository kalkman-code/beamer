"""GH #97: return crossing across a peer placed between two displays on the same machine."""

import ctypes
import logging
import socket
import unittest
from types import SimpleNamespace
from unittest import mock

import capture_win
import capture_x11
from core import crossing_gate, crossing_resistance, feature_flags, local_screens, protocol, receiver, return_edge, screen_options, ways
from core.return_edge import Rect
from core.tests.app_methods import load_methods
from core.tests.responder_harness import CAPS, TOKENS, FakeDesktop, Machine, entry
from links_rig import B, HERE, Rig
from mac_app import crossing as mac_crossing


class HookPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MouseData(ctypes.Structure):
    _fields_ = [
        ("pt", HookPoint),
        ("mouseData", ctypes.c_ulong),
        ("flags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class FakeUser32:
    """Minimal user32 stand-in wired to a synthetic FakeDesktop cursor."""

    def __init__(self, desktop):
        self.desktop = desktop
        self.next_calls = 0

    def GetCursorPos(self, ptr):
        point = ptr._obj
        point.x, point.y = self.desktop.cursor
        return 1

    def SetCursorPos(self, x, y):
        self.desktop.set_cursor_position(int(x), int(y))
        return 1

    def CallNextHookEx(self, _hook, _code, _wparam, _lparam):
        self.next_calls += 1
        return 0


def _wire_hooks(rig):
    """Attach a real capture_win.Hooks instance to a synthetic Rig sender and desktop."""
    def on_mouse(message, x, y, mouse_data):
        if message == capture_win.WM_MOUSEMOVE:
            return rig.sender.on_pointer_move()
        return False

    hooks = capture_win.Hooks(
        mock.Mock(return_value=False),
        on_mouse,
        rig.sender.on_motion,
        on_seam=rig.sender.seam_clip_position,
        on_own_motion=rig.sender.on_own_screen_motion,
    )
    rig.sender.sync_pointer_position = hooks.sync_pointer_position
    hooks.sync_pointer_position(rig.desktop.cursor)
    return hooks


def _send_mouse_move(hooks, user32, x, y, dx=0, dy=0, sender=None):
    """Simulate Windows WH_MOUSE_LL followed by WM_INPUT raw motion (if not swallowed)."""
    data = MouseData(HookPoint(int(x), int(y)), 0, 0, 0, 0)
    with mock.patch.object(capture_win, "MSLLHOOKSTRUCT", MouseData, create=True), \
            mock.patch.object(capture_win, "POINT", HookPoint, create=True), \
            mock.patch.object(capture_win, "user32", user32):
        swallowed = hooks._mouse_proc(capture_win.HC_ACTION, capture_win.WM_MOUSEMOVE, ctypes.byref(data))
    if not swallowed:
        user32.desktop.cursor = (int(x), int(y))
    if sender is not None and (dx or dy):
        sender.on_motion(dx, dy)
    return swallowed


def _build_pc_mac_pc(monitors, pc_zones, mac_monitors, mac_zones, *,
                     departure, resistance_px=0, centre_on_leave=False, centering="off"):
    """Build PC (sender + Windows hooks) and Mac (responder) with Mac sitting between two PC displays."""
    pc = Rig(
        cursor=departure,
        monitors=monitors,
        entries=[entry(HERE, "Mac", side="right", token=TOKENS[B])],
        zones=pc_zones,
        up=(HERE,),
        machine_id=protocol.id_text(B),
        crossing_resistance_px=resistance_px,
        centre_pointer_on_leave=centre_on_leave,
        cursor_centering=centering,
    )
    pc.settings.data["machine_id"] = protocol.id_text(B)

    mac = Machine(
        [entry(B, "PC", side="left")],
        mac_zones,
        desktop=FakeDesktop(mac_monitors),
    )
    left_sock, right_sock = socket.socketpair()
    link = receiver._Link(
        left_sock, SimpleNamespace(revoke_media=lambda: None), B,
        protocol.key_id(TOKENS[B]), "127.0.0.1", "PC", CAPS,
        HERE, CAPS, True, platform="windows",
    )
    mac.responder._links[B] = link
    mac.responder.cursor_concealment = lambda: False

    hooks = _wire_hooks(pc)
    user32 = FakeUser32(pc.desktop)
    return pc, mac, link, hooks, user32, (left_sock, right_sock)


def _complete_take(pc, mac, link):
    focus = pc.sent(HERE, protocol.MSG_FOCUS)[-1]
    mac.responder._on_focus(link, focus)
    for _peer, model in mac.responder._armed:
        model._arrival_at = None
    pc.links.caps_of[HERE] = frozenset(CAPS)
    pc.links._link = lambda peer: SimpleNamespace(live=lambda: True, caps=CAPS, _own_caps=CAPS)
    accept = next(m for m in reversed(link.outbox) if m["type"] == protocol.MSG_ACCEPT)
    pc.inbound(HERE, accept)
    subs = pc.sent(HERE, protocol.MSG_CROSSING_HOLD)
    if subs:
        mac.responder._on_crossing_hold(link, subs[-1])
        res = next(m for m in reversed(link.outbox) if m["type"] == protocol.MSG_CROSSING_HOLD_RESULT)
        pc.inbound(HERE, res)
    return focus


class WindowsReturnCrossingTests(unittest.TestCase):
    def _pc_mac_pc_horizontal(self, pc_monitors, *, centre_on_leave=False, centering="off",
                              resistance_px=0, mac_monitors=None):
        mac_monitors = mac_monitors or [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080)]
        pc_zones = [
            {
                "peer": protocol.id_text(HERE), "kind": "edge", "display": "1", "side": "right",
                "target_display": "0", "target_side": "left",
                "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
            },
            {
                "peer": protocol.id_text(HERE), "kind": "edge", "display": "2", "side": "left",
                "target_display": "1", "target_side": "right",
                "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
            },
        ]
        mac_zones = [
            {
                "peer": protocol.id_text(B), "kind": "edge", "display": "0", "side": "left",
                "target_display": "1", "target_side": "right",
                "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
            },
            {
                "peer": protocol.id_text(B), "kind": "edge", "display": "1", "side": "right",
                "target_display": "2", "target_side": "left",
                "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
            },
        ]
        departure = (pc_monitors[1].right, pc_monitors[1].y + 468)
        pc, mac, link, hooks, user32, socks = _build_pc_mac_pc(
            pc_monitors, pc_zones, mac_monitors, mac_zones,
            departure=departure, resistance_px=resistance_px,
            centre_on_leave=centre_on_leave, centering=centering,
        )
        self.addCleanup(mac.stop)
        self.addCleanup(link.close)
        for sock in socks:
            self.addCleanup(sock.close)
        return pc, mac, link, hooks, user32

    def test_pc_mac_pc_return_via_mac_right_edge_lands_and_moves_on_pc_c_across_layouts(self):
        arrangements = {
            "side_by_side": [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080), Rect(3840, 0, 1920, 1080)],
            "c_left_of_a": [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080), Rect(-1920, 0, 1920, 1080)],
            "c_at_a_corner": [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080), Rect(-1920, 1080, 1920, 1080)],
        }
        for name, monitors in arrangements.items():
            for centre_on_leave in (False, True):
                for centering in ("off", "always"):
                    with self.subTest(layout=name, centre_on_leave=centre_on_leave, centering=centering):
                        pc, mac, link, hooks, user32 = self._pc_mac_pc_horizontal(
                            monitors, centre_on_leave=centre_on_leave, centering=centering, resistance_px=0,
                        )
                        # Depart PC B right edge -> Mac 1 left edge.
                        pc.push(dx=10)
                        self.assertTrue(pc.sender.redirecting)
                        _complete_take(pc, mac, link)
                        # Simulate local mouse motion while redirected so hooks holds the pin.
                        _send_mouse_move(hooks, user32, pc.sender._pin_point[0] + 15, pc.sender._pin_point[1])
                        self.assertEqual(hooks.pointer_position(), pc.sender._pin_point)

                        # Move across Mac 1 -> Mac 2 -> push right edge of Mac 2 at y=540 (offset 0.5).
                        mac.desktop.cursor = (3839, 540)
                        mac.responder._on_input(link, protocol.mousemove_msg(10, 0, seq=1))
                        switches = [m for m in link.outbox if m["type"] == protocol.MSG_SWITCH]
                        self.assertEqual(len(switches), 1)
                        read = protocol.read_switch(switches[0])
                        self.assertEqual((read["edge"], read["display"], read["side"]), ("left", "2", "left"))

                        # Return arrives on PC: must land on PC C, not PC B's departure/parked pin.
                        pc.inbound(HERE, switches[0])
                        self.assertFalse(pc.sender.redirecting)
                        c = monitors[2]
                        expected_land = (c.x + c.width // 2, c.y + c.height // 2) if centering == "always" else (c.x, c.y + 540)
                        self.assertEqual(pc.desktop.cursor, expected_land)
                        self.assertEqual(hooks.pointer_position(), expected_land)

                        # Subsequent PC mouse moves rightward on PC C must stay on PC C and not
                        # jump back to PC B or immediately cross back to Mac 1.
                        for step in (24, 19, 21):
                            nx = pc.desktop.cursor[0] + step
                            ny = pc.desktop.cursor[1]
                            swallowed = _send_mouse_move(hooks, user32, nx, ny, dx=step, dy=0, sender=pc.sender)
                            self.assertFalse(swallowed)
                            self.assertFalse(pc.sender.redirecting)
                            self.assertEqual(pc.desktop.cursor, (nx, ny))

    def test_pc_mac_pc_after_grace_expires_moving_into_pc_c_never_loops_via_pc_b(self):
        monitors = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080), Rect(3840, 0, 1920, 1080)]
        pc, mac, link, hooks, user32 = self._pc_mac_pc_horizontal(
            monitors, centre_on_leave=True, centering="off", resistance_px=0,
        )
        pc.push(dx=10)
        _complete_take(pc, mac, link)
        mac.desktop.cursor = (3839, 540)
        mac.responder._on_input(link, protocol.mousemove_msg(10, 0, seq=1))
        switch = next(m for m in link.outbox if m["type"] == protocol.MSG_SWITCH)
        pc.inbound(HERE, switch)
        self.assertEqual(pc.desktop.cursor, (3840, 540))

        # Expire arrival grace on PC, then send raw rightward motion while cursor is still on C's left pixel.
        for _peer, model in pc.sender._models:
            model._arrival_at = None
        pc.sender.on_motion(12, 0)
        self.assertFalse(pc.sender.redirecting)
        swallowed = _send_mouse_move(hooks, user32, 3852, 540, dx=12, dy=0, sender=pc.sender)
        self.assertFalse(swallowed)
        self.assertFalse(pc.sender.redirecting)
        self.assertEqual(pc.desktop.cursor, (3852, 540))

    def test_pc_mac_pc_return_via_mac_left_edge_lands_and_moves_on_pc_b(self):
        monitors = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080), Rect(3840, 0, 1920, 1080)]
        pc, mac, link, hooks, user32 = self._pc_mac_pc_horizontal(
            monitors, centre_on_leave=True, centering="off", resistance_px=0,
        )
        # Start on PC C left edge and push left into Mac 2 right edge.
        pc.desktop.cursor = (3840, 324)
        hooks.sync_pointer_position(pc.desktop.cursor)
        pc.push(dx=-10)
        self.assertTrue(pc.sender.redirecting)
        focus = _complete_take(pc, mac, link)
        self.assertEqual((focus["data"]["edge"], focus["data"]["display"], focus["data"]["side"]),
                         ("right", "1", "right"))
        # Pin parked at PC C centre during the visit.
        self.assertEqual(pc.sender._pin_point, (4800, 540))
        _send_mouse_move(hooks, user32, 4780, 540)
        self.assertEqual(hooks.pointer_position(), (4800, 540))

        # Cross across Mac 2 -> Mac 1 -> push Mac 1 left edge at y=270 (offset 0.25).
        mac.desktop.cursor = (0, 270)
        mac.responder._on_input(link, protocol.mousemove_msg(-10, 0, seq=1))
        switch = next(m for m in link.outbox if m["type"] == protocol.MSG_SWITCH)
        pc.inbound(HERE, switch)

        self.assertFalse(pc.sender.redirecting)
        self.assertEqual(pc.desktop.cursor, (3839, 270))
        self.assertEqual(hooks.pointer_position(), (3839, 270))

        # Moving left into PC B stays on PC B (does not yank to PC C's left edge or cross back).
        for step in (-20, -25, -18):
            nx = pc.desktop.cursor[0] + step
            ny = pc.desktop.cursor[1]
            swallowed = _send_mouse_move(hooks, user32, nx, ny, dx=step, dy=0, sender=pc.sender)
            self.assertFalse(swallowed)
            self.assertFalse(pc.sender.redirecting)
            self.assertEqual(pc.desktop.cursor, (nx, ny))

    def test_pc_mac_pc_proportional_mapping_across_different_display_heights(self):
        monitors = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080), Rect(3840, 0, 1920, 1080)]
        mac_monitors = [Rect(0, 0, 2560, 1440), Rect(2560, 0, 2560, 1440)]
        pc, mac, link, hooks, user32 = self._pc_mac_pc_horizontal(
            monitors, mac_monitors=mac_monitors, centre_on_leave=True, resistance_px=0,
        )
        pc.push(dx=10)
        _complete_take(pc, mac, link)
        # Push Mac 2 right edge at 75% down its 1440px height -> must land 75% down PC C's 1080px height (y=810).
        mac.desktop.cursor = (5119, 1080)
        mac.responder._on_input(link, protocol.mousemove_msg(10, 0, seq=1))
        switch = next(m for m in link.outbox if m["type"] == protocol.MSG_SWITCH)
        pc.inbound(HERE, switch)
        self.assertEqual(pc.desktop.cursor, (3840, 810))
        self.assertEqual(hooks.pointer_position(), (3840, 810))

    def test_return_places_cursor_before_unhiding_and_swallows_inflight_pin_move(self):
        monitors = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080), Rect(3840, 0, 1920, 1080)]
        pc, mac, link, hooks, user32 = self._pc_mac_pc_horizontal(
            monitors, centre_on_leave=True, resistance_px=0,
        )
        order = []
        orig_place = pc.desktop.set_cursor_position
        orig_redirect = pc.sender._redirect_callback

        def track_place(x, y):
            order.append(("place", (x, y)))
            orig_place(x, y)

        def track_redirect(value):
            order.append(("redirect", value, pc.desktop.cursor))
            if orig_redirect:
                orig_redirect(value)

        pc.desktop.set_cursor_position = track_place
        pc.sender._redirect_callback = track_redirect

        pc.push(dx=10)
        _complete_take(pc, mac, link)
        order.clear()

        mac.desktop.cursor = (3839, 540)
        mac.responder._on_input(link, protocol.mousemove_msg(10, 0, seq=1))
        switch = next(m for m in link.outbox if m["type"] == protocol.MSG_SWITCH)
        pc.inbound(HERE, switch)

        self.assertEqual(order[0], ("place", (3840, 540)))
        self.assertEqual(order[1], ("redirect", False, (3840, 540)))

        # A concurrent landing sync during an in-flight WM_MOUSEMOVE from the old pin swallows the stale move.
        hooks.sync_pointer_position((2880, 540))
        def sync_during_hook(_msg, _x, _y, _data):
            hooks.sync_pointer_position((3840, 540))
            pc.desktop.cursor = (3840, 540)
            return False

        hooks._on_mouse = sync_during_hook
        swallowed = _send_mouse_move(hooks, user32, 2904, 540)
        self.assertEqual(swallowed, 1)
        self.assertEqual(pc.desktop.cursor, (3840, 540))
        self.assertEqual(hooks.pointer_position(), (3840, 540))

    def test_plain_pc_mac_return_unchanged_and_no_edge_keeps_departure_fallback(self):
        monitors = [Rect(0, 0, 1920, 1080)]
        pc_zones = [{"peer": protocol.id_text(HERE), "kind": "edge", "side": "right"}]
        mac_zones = [{"peer": protocol.id_text(B), "kind": "edge", "side": "left"}]
        pc, mac, link, hooks, user32, socks = _build_pc_mac_pc(
            monitors, pc_zones, [Rect(0, 0, 1920, 1080)], mac_zones,
            departure=(1919, 300), resistance_px=0, centre_on_leave=False,
        )
        self.addCleanup(mac.stop)
        self.addCleanup(link.close)
        for sock in socks:
            self.addCleanup(sock.close)

        # Plain edge return lands at the returned height along PC's right edge.
        pc.push(dx=10)
        _complete_take(pc, mac, link)
        mac.desktop.cursor = (0, 810)
        mac.responder._on_input(link, protocol.mousemove_msg(-10, 0, seq=1))
        switch = next(m for m in link.outbox if m["type"] == protocol.MSG_SWITCH)
        pc.inbound(HERE, switch)
        self.assertEqual(pc.desktop.cursor, (1919, 810))
        swallowed = _send_mouse_move(hooks, user32, 1895, 810, dx=-24, dy=0, sender=pc.sender)
        self.assertFalse(swallowed)
        self.assertEqual(pc.desktop.cursor, (1895, 810))

        # No-edge return (shortcut / unattached edge) preserves the departure point as fallback.
        pc.desktop.cursor = (1919, 300)
        hooks.sync_pointer_position((1919, 300))
        pc.push(dx=10)
        _complete_take(pc, mac, link)
        pc.inbound(HERE, protocol.switch_v6(pc.sender._owner.route, B))
        self.assertFalse(pc.sender.redirecting)
        self.assertEqual(pc.desktop.cursor, (1919, 300))

    def test_vertical_stack_pc_top_mac_pc_bottom_returns_to_crossed_edge_both_ways(self):
        pc_monitors = [Rect(0, 0, 1920, 1080), Rect(0, 1080, 1920, 1080)]
        mac_monitors = [Rect(0, 0, 1920, 1080)]
        pc_zones = [
            {
                "peer": protocol.id_text(HERE), "kind": "edge", "display": "0", "side": "bottom",
                "target_display": "0", "target_side": "top",
                "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
            },
            {
                "peer": protocol.id_text(HERE), "kind": "edge", "display": "1", "side": "top",
                "target_display": "0", "target_side": "bottom",
                "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
            },
        ]
        mac_zones = [
            {
                "peer": protocol.id_text(B), "kind": "edge", "display": "0", "side": "top",
                "target_display": "0", "target_side": "bottom",
                "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
            },
            {
                "peer": protocol.id_text(B), "kind": "edge", "display": "0", "side": "bottom",
                "target_display": "1", "target_side": "top",
                "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0],
            },
        ]
        pc, mac, link, hooks, user32, socks = _build_pc_mac_pc(
            pc_monitors, pc_zones, mac_monitors, mac_zones,
            departure=(960, 1079), resistance_px=0, centre_on_leave=True,
        )
        self.addCleanup(mac.stop)
        self.addCleanup(link.close)
        for sock in socks:
            self.addCleanup(sock.close)

        # Leave PC Top bottom edge -> Mac top -> return through Mac bottom edge -> PC Bottom top edge.
        pc.push(dy=10)
        self.assertTrue(pc.sender.redirecting)
        _complete_take(pc, mac, link)
        self.assertEqual(pc.sender._pin_point, (960, 540))
        _send_mouse_move(hooks, user32, 960, 560)

        mac.desktop.cursor = (480, 1079)
        mac.responder._on_input(link, protocol.mousemove_msg(0, 10, seq=1))
        switch = next(m for m in link.outbox if m["type"] == protocol.MSG_SWITCH)
        pc.inbound(HERE, switch)

        self.assertFalse(pc.sender.redirecting)
        self.assertEqual(pc.desktop.cursor, (480, 1080))
        self.assertEqual(hooks.pointer_position(), (480, 1080))

        # Moving downward into PC Bottom must stay on PC Bottom, not snap back to PC Top.
        swallowed = _send_mouse_move(hooks, user32, 480, 1110, dx=0, dy=30, sender=pc.sender)
        self.assertFalse(swallowed)
        self.assertFalse(pc.sender.redirecting)
        self.assertEqual(pc.desktop.cursor, (480, 1110))

        # Now leave PC Bottom top edge -> Mac bottom -> return through Mac top edge -> PC Top bottom edge.
        pc.desktop.cursor = (1440, 1080)
        hooks.sync_pointer_position((1440, 1080))
        pc.push(dy=-10)
        self.assertTrue(pc.sender.redirecting)
        _complete_take(pc, mac, link)

        mac.desktop.cursor = (1440, 0)
        mac.responder._on_input(link, protocol.mousemove_msg(0, -10, seq=2))
        switch_up = [m for m in link.outbox if m["type"] == protocol.MSG_SWITCH][-1]
        pc.inbound(HERE, switch_up)

        self.assertFalse(pc.sender.redirecting)
        self.assertEqual(pc.desktop.cursor, (1440, 1079))
        self.assertEqual(hooks.pointer_position(), (1440, 1079))
        swallowed = _send_mouse_move(hooks, user32, 1440, 1049, dx=0, dy=-30, sender=pc.sender)
        self.assertFalse(swallowed)
        self.assertFalse(pc.sender.redirecting)
        self.assertEqual(pc.desktop.cursor, (1440, 1049))

    def test_x11_hooks_sync_pointer_position_clears_stale_pin(self):
        hooks = capture_x11.Hooks(mock.Mock(), mock.Mock(), mock.Mock())
        hooks._last_pointer_position = (2880, 540)
        hooks.sync_pointer_position((3840, 540))
        self.assertEqual(hooks.pointer_position(), (3840, 540))
        hooks.sync_pointer_position(None)
        self.assertIsNone(hooks.pointer_position())


class MacReturnCrossingTests(unittest.TestCase):
    def _mac_controller(self, displays, zones):
        ctrl_type = load_methods(
            "mac_app/bridge.py", "KVMController",
            ["_arrive", "_shortcut_landing", "_sync_after_arrival_warp", "_handle_local_mouse",
             "_reset_local_screens", "_handle_display_peer_mouse",
             "_edge_notch_return", "_modifier_crossing_held",
             "_drag19_trace_gate", "_log_app_hold"],
            dict(
                crossing=mac_crossing, return_edge=return_edge,
                feature_flags=feature_flags, crossing_resistance=crossing_resistance,
                screen_options=screen_options, crossing_gate=crossing_gate,
                protocol=protocol, CROSSING_RETRY_SECONDS=5, APP_HOLD_LOG_SECONDS=60.0,
            ),
        )
        ctrl = ctrl_type()
        ctrl_type.crossing_held = property(lambda app: app.crossing_paused)
        ctrl_type.app_hold = lambda app: None
        ctrl.clock = lambda: 10.0
        ctrl._drag19_trace_until = 0.0
        ctrl.home_hold = SimpleNamespace(blocks=lambda now: False)
        ctrl.crossing = mac_crossing.CrossingEngine.from_zones(
            {"resistance_px": 0, "block_while_dragging": True}, zones, [{"id": "pc-1", "side": "right"}],
        )
        ctrl.local_screens = local_screens.LocalScreens(ctrl.clock)
        ctrl._local_screens_pointer = None
        ctrl._local_screens_monitors = None
        ctrl._local_action_pointer = None
        ctrl._modifier_crossing_held = lambda _event: False
        ctrl._crossing_failed = False
        ctrl._crossing_failed_at = 0
        ctrl._waiting_for_interior_motion = False
        ctrl._explain_edge = lambda *args, **kwargs: None
        ctrl._cursor_read_error_logged = False
        ctrl.crossing_paused = False
        ctrl.drawing_hold = False
        ctrl.full_screen_app = None
        ctrl._full_screen_app = None
        ctrl.redirecting = False
        ctrl.receiving = False
        ctrl.book = SimpleNamespace(lock=mock.MagicMock(), _load=lambda: {})
        ctrl._headless_pending = ctrl._headless_route = None
        ctrl._display_peer_result = {"routes": [], "inactive": {}}
        ctrl.responder = None
        ctrl.owner = SimpleNamespace(input_mode="both", on=None, away=False)
        ctrl.cfg = SimpleNamespace(crossing_modifier="", crossing={"resistance_px": 0, "cursor_centering": "off"})
        ctrl.translator = SimpleNamespace(movement_event_types={1})
        ctrl.quartz = SimpleNamespace(
            CGEventGetLocation=lambda event: event["point"],
            CGEventGetDoubleValueField=lambda event, field: event[field],
            kCGEventMouseMoved=1,
            kCGMouseEventDeltaX="dx",
            kCGMouseEventDeltaY="dy",
        )
        ctrl._current_displays = lambda: displays
        ctrl._current_desktop_bounds = lambda: (
            min(d[0] for d in displays), min(d[1] for d in displays),
            max(d[2] for d in displays), max(d[3] for d in displays),
        )
        ctrl.notch_range = None
        ctrl.notch_depth = 0
        ctrl.identity = lambda: {"id": b"\x01" * 16}
        ctrl._crossing_ready = lambda _peer: True
        ctrl._notify_crossing = mock.Mock()
        ctrl.on_local_screens = None
        ctrl.local_actions = SimpleNamespace(enabled=False, cancel=lambda: None)
        ctrl.logger = logging.getLogger(__name__)
        warps = []
        ctrl._warp_cursor_to = lambda pt: warps.append(pt)
        return ctrl, warps

    def test_mac_a_pc_mac_b_return_resets_stale_local_pointer_and_lands_both_edges(self):
        displays = [(0.0, 0.0, 1920.0, 1080.0), (1920.0, 0.0, 3840.0, 1080.0)]
        zones = [
            {"peer": "pc-1", "kind": "edge", "display": "0", "side": "right",
             "target_display": "0", "target_side": "left"},
            {"peer": "pc-1", "kind": "edge", "display": "1", "side": "left",
             "target_display": "0", "target_side": "right"},
        ]
        ctrl, warps = self._mac_controller(displays, zones)
        # Simulate a stale event at Mac A's centre right before _arrive warps to Mac B's left edge.
        ctrl._local_screens_pointer = (960.0, 540.0)
        ctrl.crossing._last_x, ctrl.crossing._last_y = (960.0, 540.0)

        ctrl._arrive("left", 0.5, display="1", side="left", peer="pc-1")
        landed = warps[-1]
        self.assertEqual(landed, (1922.0, 539.5))
        self.assertEqual(ctrl._local_screens_pointer, landed)
        self.assertEqual((ctrl.crossing._last_x, ctrl.crossing._last_y), landed)
        self.assertTrue(ctrl._waiting_for_interior_motion)

        # First interior move on Mac B clears waiting; subsequent move stays on Mac B without warping back to Mac A.
        warps.clear()
        ctrl._handle_local_mouse(1, {"point": (1940.0, 539.5), "dx": 18.0, "dy": 0.0})
        self.assertFalse(ctrl._waiting_for_interior_motion)
        ctrl._handle_local_mouse(1, {"point": (1960.0, 539.5), "dx": 20.0, "dy": 0.0})
        self.assertEqual(warps, [])

        # Return via the opposite edge lands on Mac A's right edge.
        ctrl._arrive("right", 0.25, display="0", side="right", peer="pc-1")
        self.assertAlmostEqual(warps[-1][0], 1917.0)
        self.assertAlmostEqual(warps[-1][1], 269.75)

    def test_mac_vertical_stack_return_lands_on_crossed_display_edge(self):
        displays = [(0.0, 0.0, 1920.0, 1080.0), (0.0, 1080.0, 1920.0, 2160.0)]
        zones = [
            {"peer": "pc-1", "kind": "edge", "display": "0", "side": "bottom",
             "target_display": "0", "target_side": "top"},
            {"peer": "pc-1", "kind": "edge", "display": "1", "side": "top",
             "target_display": "0", "target_side": "bottom"},
        ]
        ctrl, warps = self._mac_controller(displays, zones)
        ctrl._local_screens_pointer = (960.0, 540.0)
        ctrl._arrive("top", 0.5, display="1", side="top", peer="pc-1")
        self.assertEqual(warps[-1], (959.5, 1082.0))
        self.assertEqual(ctrl._local_screens_pointer, (959.5, 1082.0))

        ctrl._arrive("bottom", 0.5, display="0", side="bottom", peer="pc-1")
        self.assertEqual(warps[-1], (959.5, 1077.0))
        self.assertEqual(ctrl._local_screens_pointer, (959.5, 1077.0))

    def test_plain_mac_pc_return_unchanged_and_no_edge_keeps_departure(self):
        displays = [(0.0, 0.0, 1920.0, 1080.0)]
        zones = [{"peer": "pc-1", "kind": "edge", "side": "right"}]
        ctrl, warps = self._mac_controller(displays, zones)
        ctrl._arrive("right", 0.5, peer="pc-1")
        self.assertEqual(warps[-1], (1917.0, 539.5))
        self.assertEqual(ctrl._local_screens_pointer, (1917.0, 539.5))

        warps.clear()
        ctrl._arrive(None, None, peer="pc-1")
        self.assertEqual(warps, [])


class _FakeClock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _clamp_to_desktop(monitors, x, y):
    ix, iy = int(x), int(y)
    for monitor in monitors:
        if monitor.x <= ix <= monitor.right and monitor.y <= iy <= monitor.bottom:
            return ix, iy
    best = None
    best_distance = None
    for monitor in monitors:
        cx = max(monitor.x, min(monitor.right, ix))
        cy = max(monitor.y, min(monitor.bottom, iy))
        distance = (cx - ix) ** 2 + (cy - iy) ** 2
        if best_distance is None or distance < best_distance:
            best_distance = distance
            best = (cx, cy)
    return best


def _portrait_ultrawide_landscape_layout(mac1_size, pc_monitors, pc1_key, pc2_key):
    mac1_w, mac1_h = mac1_size
    mac2_w = int(mac1_w * 0.75)
    mac2_h = mac1_h
    mac2_dx = int(mac1_w * 0.1)
    mac_monitors = [
        Rect(0, 0, mac1_w, mac1_h),
        Rect(mac2_dx, mac1_h, mac2_w, mac2_h),
    ]

    pc_id = protocol.id_text(B)
    mac_id = protocol.id_text(HERE)
    scale = 20.0
    m1_w, m1_h = round(mac1_w / scale), round(mac1_h / scale)
    m2_h = round(mac2_h / scale)
    pc1_rect = pc_monitors[int(pc1_key)]
    pc2_rect = pc_monitors[int(pc2_key)]
    pc1_w = round(pc1_rect.width / scale)
    mac_top = 12

    left_min = min(r.x for r in pc_monitors)
    top_min = min(r.y for r in pc_monitors)
    right_max = max(r.x + r.width for r in pc_monitors)
    bottom_max = max(r.y + r.height for r in pc_monitors)
    tile_w = round((right_max - left_min) / scale)
    tile_h = round((bottom_max - top_min) / scale)
    sx = tile_w / (right_max - left_min)
    sy = tile_h / (bottom_max - top_min)

    layout = {
        pc_id: {
            "x": 0, "y": 0, "w": tile_w, "h": tile_h,
            "displays": {
                str(i): {"x": r.x, "y": r.y, "w": r.width, "h": r.height}
                for i, r in enumerate(pc_monitors)
            },
            "display_offsets": {
                pc1_key: {
                    "x": round(0 - (pc1_rect.x - left_min) * sx),
                    "y": round(0 - (pc1_rect.y - top_min) * sy),
                },
                pc2_key: {
                    "x": round(pc1_w + m1_w - (pc2_rect.x - left_min) * sx),
                    "y": round(mac_top - (pc2_rect.y - top_min) * sy),
                },
            },
        },
        mac_id: {
            "x": pc1_w, "y": mac_top, "w": m1_w, "h": m1_h + m2_h,
            "displays": {
                "0": {"x": 0, "y": 0, "w": mac1_w, "h": mac1_h},
                "1": {"x": mac2_dx, "y": mac1_h, "w": mac2_w, "h": mac2_h},
            },
        },
    }
    pc_settings = {
        "machine_id": pc_id,
        "peers": [entry(HERE, "Mac", side="right", token=TOKENS[B])],
        "zones": [],
        "layout": layout,
    }
    mac_settings = {
        "machine_id": mac_id,
        "peers": [entry(B, "PC", side="left")],
        "zones": [],
        "layout": layout,
    }
    pc_zones = ways.compile_layout(pc_settings, layout)["settings"]["zones"]
    mac_zones = ways.compile_layout(mac_settings, layout)["settings"]["zones"]
    return mac_monitors, pc_zones, mac_zones


def _bind_clock(models, clock, *, reset_arrival=False):
    for _peer, model in models:
        model._clock = clock
        model._last_at = clock()
        if reset_arrival and model._arrival_at is not None:
            model._arrival_at = clock()


class PortraitUltrawideLandscapeReturnTests(unittest.TestCase):
    MAC1_SIZES = (
        (5120, 1440),
        (3440, 1440),
        (2560, 1080),
    )
    PC_ARRANGEMENTS = (
        ("pc1_primary_level", [Rect(0, 0, 1080, 1920), Rect(1080, 0, 1920, 1080)], "0", "1"),
        ("pc1_primary_offset", [Rect(0, 0, 1080, 1920), Rect(1080, 240, 1920, 1080)], "0", "1"),
        ("pc2_primary_level", [Rect(0, 0, 1920, 1080), Rect(-1080, 0, 1080, 1920)], "1", "0"),
        ("pc2_primary_offset", [Rect(0, 0, 1920, 1080), Rect(-1080, -240, 1080, 1920)], "1", "0"),
    )

    def _build_session(self, mac1_size, pc_monitors, pc1_key, pc2_key, *,
                       start, resistance_px, centre_on_leave, clock):
        mac_monitors, pc_zones, mac_zones = _portrait_ultrawide_landscape_layout(
            mac1_size, pc_monitors, pc1_key, pc2_key,
        )
        pc = Rig(
            cursor=start,
            monitors=pc_monitors,
            entries=[entry(HERE, "Mac", side="right", token=TOKENS[B])],
            zones=pc_zones,
            up=(HERE,),
            machine_id=protocol.id_text(B),
            crossing_resistance_px=resistance_px,
            centre_pointer_on_leave=centre_on_leave,
            cursor_centering="off",
        )
        pc.settings.data["machine_id"] = protocol.id_text(B)
        pc.sender._clock = clock
        _bind_clock(pc.sender._models, clock)

        mac_desktop = FakeDesktop(mac_monitors)
        mac = Machine(
            [entry(B, "PC", side="left")],
            mac_zones,
            desktop=mac_desktop,
        )
        orig_move = mac.injector.inject_mouse_move

        def move_mac(dx, dy):
            orig_move(dx, dy)
            cx, cy = mac_desktop.cursor
            mac_desktop.cursor = _clamp_to_desktop(mac_monitors, cx + dx, cy + dy)

        mac.injector.inject_mouse_move = move_mac

        left_sock, right_sock = socket.socketpair()
        link = receiver._Link(
            left_sock, SimpleNamespace(revoke_media=lambda: None), B,
            protocol.key_id(TOKENS[B]), "127.0.0.1", "PC", CAPS,
            HERE, CAPS, True, platform="windows",
        )
        mac.responder._links[B] = link
        mac.responder.cursor_concealment = lambda: False

        def on_mouse(message, x, y, mouse_data):
            if message == capture_win.WM_MOUSEMOVE:
                return pc.sender.on_pointer_move()
            return False

        hooks = capture_win.Hooks(
            mock.Mock(return_value=False),
            on_mouse,
            pc.sender.on_motion,
            on_seam=pc.sender.seam_clip_position,
            on_own_motion=pc.sender.on_own_screen_motion,
        )
        if hasattr(hooks, "sync_pointer_position"):
            pc.sender.sync_pointer_position = hooks.sync_pointer_position
            hooks.sync_pointer_position(pc.desktop.cursor)
        else:
            hooks._last_mouse_point = pc.desktop.cursor
        user32 = FakeUser32(pc.desktop)

        self.addCleanup(mac.stop)
        self.addCleanup(link.close)
        self.addCleanup(left_sock.close)
        self.addCleanup(right_sock.close)
        return pc, mac, link, hooks, user32, mac_monitors

    def _pc_step(self, pc, hooks, user32, pc_monitors, dx, dy, clock, dt=0.01):
        cx, cy = pc.desktop.cursor
        nx, ny = _clamp_to_desktop(pc_monitors, cx + dx, cy + dy)
        swallowed = _send_mouse_move(hooks, user32, nx, ny, dx=dx, dy=dy, sender=pc.sender)
        pc.flush()
        clock.advance(dt)
        return swallowed

    def _drive_mac_and_return(self, pc, mac, link, hooks, user32, pc_monitors, mac_monitors,
                              *, direction, through_mac2, fast_flick, clock):
        push_dir = -1 if direction == "pc2_to_pc1" else 1
        step_dx = push_dir * (180 if fast_flick else 8)
        for _ in range(120):
            if pc.sender.redirecting:
                break
            self._pc_step(pc, hooks, user32, pc_monitors, step_dx, 0, clock)
        self.assertTrue(pc.sender.redirecting)

        focus = pc.sent(HERE, protocol.MSG_FOCUS)[-1]
        mac.responder._on_focus(link, focus)
        _bind_clock(mac.responder._armed, clock, reset_arrival=True)
        pc.links.caps_of[HERE] = frozenset(CAPS)
        pc.links._link = lambda peer: SimpleNamespace(live=lambda: True, caps=CAPS, _own_caps=CAPS)
        accept = next(m for m in reversed(link.outbox) if m["type"] == protocol.MSG_ACCEPT)
        pc.inbound(HERE, accept)
        subs = pc.sent(HERE, protocol.MSG_CROSSING_HOLD)
        if subs:
            mac.responder._on_crossing_hold(link, subs[-1])
            res = next(m for m in reversed(link.outbox) if m["type"] == protocol.MSG_CROSSING_HOLD_RESULT)
            pc.inbound(HERE, res)

        self._pc_step(pc, hooks, user32, pc_monitors, push_dir * 12, 0, clock)

        seq = 1
        mac1, mac2 = mac_monitors

        def feed_mac(dx, dy, dt=0.01):
            nonlocal seq
            mac.responder._on_input(link, protocol.mousemove_msg(dx, dy, seq=seq))
            seq += 1
            clock.advance(dt)

        clock.advance(0.5)
        if through_mac2:
            target_x = mac2.x + mac2.width // 2
            while abs(mac.desktop.cursor[0] - target_x) > 120:
                delta = max(-120, min(120, target_x - mac.desktop.cursor[0]))
                feed_mac(delta, 0)
            feed_mac(target_x - mac.desktop.cursor[0], 0)
            target_y = mac2.y + mac2.height // 2
            while mac.desktop.cursor[1] < target_y:
                feed_mac(0, min(120, target_y - mac.desktop.cursor[1]))
            self.assertTrue(
                mac2.x <= mac.desktop.cursor[0] <= mac2.right
                and mac2.y <= mac.desktop.cursor[1] <= mac2.bottom
            )
            feed_mac(-80, 0)
            feed_mac(80, 0)
            self.assertFalse(any(m["type"] == protocol.MSG_SWITCH for m in link.outbox))
            return_y = int(mac1.height * 0.4)
            while mac.desktop.cursor[1] > return_y:
                feed_mac(0, -min(120, mac.desktop.cursor[1] - return_y))
            self.assertTrue(mac1.y <= mac.desktop.cursor[1] <= mac1.bottom)

        target_edge_x = mac1.x if direction == "pc2_to_pc1" else mac1.right
        while mac.desktop.cursor[0] != target_edge_x:
            remaining = target_edge_x - mac.desktop.cursor[0]
            stride = 240 if fast_flick else 60
            delta = max(-stride, min(stride, remaining))
            feed_mac(delta, 0)
        if not (0.15 * mac1.height <= mac.desktop.cursor[1] <= 0.55 * mac1.height):
            delta_y = int(mac1.height * 0.4) - mac.desktop.cursor[1]
            feed_mac(0, delta_y)

        mac_exit_y = mac.desktop.cursor[1]
        exit_dx = push_dir * (180 if fast_flick else 10)
        for _ in range(80):
            if any(m["type"] == protocol.MSG_SWITCH for m in link.outbox):
                break
            feed_mac(exit_dx, 0)
        switches = [m for m in link.outbox if m["type"] == protocol.MSG_SWITCH]
        self.assertEqual(len(switches), 1)

        pc.inbound(HERE, switches[0])
        _bind_clock(pc.sender._models, clock, reset_arrival=True)
        self.assertFalse(pc.sender.redirecting)
        return switches[0], mac_exit_y

    def _assert_on_rect(self, point, rect):
        self.assertGreaterEqual(point[0], rect.x)
        self.assertLessEqual(point[0], rect.right)
        self.assertGreaterEqual(point[1], rect.y)
        self.assertLessEqual(point[1], rect.bottom)

    def test_both_directions_across_mac_sizes_and_windows_arrangements(self):
        for mac1_size in self.MAC1_SIZES:
            for arr_name, pc_monitors, pc1_key, pc2_key in self.PC_ARRANGEMENTS:
                pc1 = pc_monitors[int(pc1_key)]
                pc2 = pc_monitors[int(pc2_key)]
                for resistance_px in (0, return_edge.DEFAULT_RESISTANCE_PX):
                    for centre_on_leave in (False, True):
                        for direction in ("pc2_to_pc1", "pc1_to_pc2"):
                            with self.subTest(
                                mac1=mac1_size, arrangement=arr_name,
                                resistance=resistance_px, centre_on_leave=centre_on_leave,
                                direction=direction,
                            ):
                                clock = _FakeClock()
                                start = (pc2.x + 80, pc2.y + 400) if direction == "pc2_to_pc1" else (pc1.right - 80, pc1.y + 520)
                                dest = pc1 if direction == "pc2_to_pc1" else pc2
                                expected_x = pc1.right if direction == "pc2_to_pc1" else pc2.x
                                inward = -1 if direction == "pc2_to_pc1" else 1

                                pc, mac, link, hooks, user32, mac_monitors = self._build_session(
                                    mac1_size, pc_monitors, pc1_key, pc2_key,
                                    start=start, resistance_px=resistance_px,
                                    centre_on_leave=centre_on_leave, clock=clock,
                                )
                                _switch, _exit_y = self._drive_mac_and_return(
                                    pc, mac, link, hooks, user32, pc_monitors, mac_monitors,
                                    direction=direction, through_mac2=False, fast_flick=False, clock=clock,
                                )
                                landed = pc.desktop.cursor
                                self.assertEqual(landed[0], expected_x)
                                self._assert_on_rect(landed, dest)
                                self.assertEqual(hooks.pointer_position(), landed)

                                focus_count = len(pc.sent(HERE, protocol.MSG_FOCUS))
                                for step in (18, 22, 26, 20):
                                    swallowed = self._pc_step(pc, hooks, user32, pc_monitors, inward * step, 0, clock)
                                    self.assertFalse(swallowed)
                                    self.assertFalse(pc.sender.redirecting)
                                    self._assert_on_rect(pc.desktop.cursor, dest)
                                self.assertEqual(len(pc.sent(HERE, protocol.MSG_FOCUS)), focus_count)

    def test_through_mac2_slow_push_and_fast_flick_both_directions(self):
        pc_monitors = [Rect(0, 0, 1080, 1920), Rect(1080, 240, 1920, 1080)]
        pc1, pc2 = pc_monitors
        for mac1_size in self.MAC1_SIZES:
            for resistance_px in (0, return_edge.DEFAULT_RESISTANCE_PX):
                for fast_flick in (False, True):
                    for direction in ("pc2_to_pc1", "pc1_to_pc2"):
                        with self.subTest(
                            mac1=mac1_size, resistance=resistance_px,
                            fast_flick=fast_flick, direction=direction,
                        ):
                            clock = _FakeClock()
                            start = (pc2.x + 80, pc2.y + 400) if direction == "pc2_to_pc1" else (pc1.right - 80, pc1.y + 520)
                            dest = pc1 if direction == "pc2_to_pc1" else pc2
                            expected_x = pc1.right if direction == "pc2_to_pc1" else pc2.x
                            inward = -1 if direction == "pc2_to_pc1" else 1

                            pc, mac, link, hooks, user32, mac_monitors = self._build_session(
                                mac1_size, pc_monitors, "0", "1",
                                start=start, resistance_px=resistance_px,
                                centre_on_leave=True, clock=clock,
                            )
                            self._drive_mac_and_return(
                                pc, mac, link, hooks, user32, pc_monitors, mac_monitors,
                                direction=direction, through_mac2=True, fast_flick=fast_flick, clock=clock,
                            )
                            self.assertEqual(pc.desktop.cursor[0], expected_x)
                            self._assert_on_rect(pc.desktop.cursor, dest)
                            self.assertEqual(hooks.pointer_position(), pc.desktop.cursor)

                            follow_steps = (160, 140) if fast_flick else (6, 8, 10, 12)
                            for step in follow_steps:
                                swallowed = self._pc_step(pc, hooks, user32, pc_monitors, inward * step, 0, clock)
                                self.assertFalse(swallowed)
                                self.assertFalse(pc.sender.redirecting)
                                self._assert_on_rect(pc.desktop.cursor, dest)

    def test_landing_edge_pause_drift_small_back_and_real_recross(self):
        for arr_name, pc_monitors, pc1_key, pc2_key in self.PC_ARRANGEMENTS:
            pc1 = pc_monitors[int(pc1_key)]
            pc2 = pc_monitors[int(pc2_key)]
            for resistance_px in (0, return_edge.DEFAULT_RESISTANCE_PX):
                for centre_on_leave in (False, True):
                    for direction in ("pc2_to_pc1", "pc1_to_pc2"):
                        with self.subTest(
                            arrangement=arr_name, resistance=resistance_px,
                            centre_on_leave=centre_on_leave, direction=direction,
                        ):
                            clock = _FakeClock()
                            start = (pc2.x + 80, pc2.y + 400) if direction == "pc2_to_pc1" else (pc1.right - 80, pc1.y + 520)
                            dest = pc1 if direction == "pc2_to_pc1" else pc2
                            expected_x = pc1.right if direction == "pc2_to_pc1" else pc2.x
                            inward = -1 if direction == "pc2_to_pc1" else 1
                            outward = -inward

                            pc, mac, link, hooks, user32, mac_monitors = self._build_session(
                                (5120, 1440), pc_monitors, pc1_key, pc2_key,
                                start=start, resistance_px=resistance_px,
                                centre_on_leave=centre_on_leave, clock=clock,
                            )
                            self._drive_mac_and_return(
                                pc, mac, link, hooks, user32, pc_monitors, mac_monitors,
                                direction=direction, through_mac2=False, fast_flick=False, clock=clock,
                            )
                            landed = pc.desktop.cursor
                            self.assertEqual(landed[0], expected_x)
                            self._assert_on_rect(landed, dest)
                            focus_count = len(pc.sent(HERE, protocol.MSG_FOCUS))
                            pressure_count = len(pc.pressure)

                            clock.advance(1.0)
                            for delta in (outward * 1, inward * 1, outward * 2, inward * 2, outward * 1):
                                self._pc_step(pc, hooks, user32, pc_monitors, delta, 0, clock, dt=0.02)
                                self.assertFalse(pc.sender.redirecting)
                                self._assert_on_rect(pc.desktop.cursor, dest)
                                self.assertEqual(len(pc.sent(HERE, protocol.MSG_FOCUS)), focus_count)
                                self.assertEqual(len(pc.pressure), pressure_count)

                            self._pc_step(pc, hooks, user32, pc_monitors, outward * 2, 0, clock, dt=0.02)
                            self.assertFalse(pc.sender.redirecting)
                            self._assert_on_rect(pc.desktop.cursor, dest)
                            self.assertEqual(len(pc.pressure), pressure_count)

                            self._pc_step(pc, hooks, user32, pc_monitors, inward * 30, 0, clock, dt=0.02)
                            self.assertFalse(pc.sender.redirecting)
                            self._assert_on_rect(pc.desktop.cursor, dest)
                            self.assertEqual(len(pc.sent(HERE, protocol.MSG_FOCUS)), focus_count)

                            for _ in range(40):
                                if pc.sender.redirecting:
                                    break
                                self._pc_step(pc, hooks, user32, pc_monitors, outward * 20, 0, clock, dt=0.01)
                            self.assertTrue(pc.sender.redirecting)
                            self.assertEqual(len(pc.sent(HERE, protocol.MSG_FOCUS)), focus_count + 1)


if __name__ == "__main__":
    unittest.main()
