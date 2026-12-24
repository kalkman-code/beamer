"""The sender on a desktop where input leaves only across an edge (Wayland's InputCapture): the
shortcut and the tray cannot send input away while the desktop has not captured it, an edge push
still can, and the capture reads the zone models it puts barriers on."""

import os
import sys
import unittest
from unittest import mock

sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import capture_portal
import capture_win
import desktop_portal
import portal
from core import protocol, return_edge
from links_rig import B, HERE, Rig
from portal_fakes import FakeBus, FakeDevice, FakeEi, vardict, wait_for, only_a_wake_ends_the_wait


class _FrozenClock:
    def __init__(self, now=10.0):
        self.now = now

    def __call__(self):
        return self.now


class WaylandSenderTest(unittest.TestCase):
    def test_the_shortcut_cannot_send_input_away_while_the_desktop_holds_none(self):
        rig = Rig()
        rig.sender.input_held = lambda: False
        self.assertFalse(rig.sender.set_redirecting(True))
        self.assertFalse(rig.sender.redirecting)
        self.assertEqual(rig.sent(B, protocol.MSG_FOCUS), [])
        self.assertTrue(any("edge" in alert for alert in rig.alerts), rig.alerts)

    def test_an_edge_push_still_sends_it_while_the_desktop_holds_input(self):
        rig = Rig()
        held = [False]
        rig.sender.input_held = lambda: held[0]
        held[0] = True  # the barrier captured the pointer
        rig.push(times=6)
        self.assertTrue(rig.sender.redirecting)
        self.assertEqual(len(rig.sent(B, protocol.MSG_FOCUS)), 1)

    def test_the_shortcut_works_as_before_where_input_can_always_be_held(self):
        rig = Rig()
        self.assertTrue(rig.sender.set_redirecting(True))
        self.assertTrue(rig.sender.redirecting)

    def test_the_zone_models_are_read_for_the_barriers_and_are_empty_while_crossing_is_paused(self):
        rig = Rig()
        models = rig.sender.zone_models()
        self.assertEqual(len(models), 1)
        self.assertIsInstance(models[0], return_edge.ReturnEdge)
        self.assertEqual(models[0].edge, "left")
        rig.sender.crossing_paused = True
        self.assertEqual(rig.sender.zone_models(), [])

    def test_the_first_click_of_the_next_visit_arrives_after_coming_home_with_the_button_held(self):
        rig = Rig()

        def on_mouse(message, _x, _y, data):
            event = capture_win.mouse_event(message, data)
            return rig.sender.on_button(event[1], event[2])

        hooks = capture_portal.Hooks(rig.sender.on_key, on_mouse, rig.sender.on_motion)
        hooks._session = mock.Mock()
        hooks._zones, hooks._walls = [return_edge.Rect(0, 0, 1920, 1080)], {1: "left"}
        for activation in (1, 2):
            hooks._activated({"activation_id": activation, "cursor_position": (0.0, 500.0), "barrier_id": 1})
            self.assertTrue(rig.sender.go(B))
            rig.accept_take(B)
            rig.links.sent.clear()
            hooks._button(0x110, True)
            self.assertEqual(len(rig.sent(B, protocol.MSG_MOUSEDOWN)), 1, f"visit {activation}")
            rig.sender.set_redirecting(False)
            hooks._let_go((10, 500))

    def test_sender_notifies_capture_away_after_landing_cursor_on_edge_return(self):
        events = []
        rig = Rig(crossing_resistance_px=0)
        orig_set = rig.desktop.set_cursor_position

        def record_cursor(x, y):
            events.append(("cursor", (x, y)))
            return orig_set(x, y)

        rig.desktop.set_cursor_position = record_cursor
        rig.sender.capture_away_notify = lambda away: events.append(("away", away))
        rig.push(times=2)
        rig.accept_take(B)
        self.assertEqual(events, [("away", True)])
        events.clear()

        rig.inbound(B, protocol.switch_v6(rig.sender._owner.route, HERE, edge="left", offset=0.25))
        self.assertEqual([kind for kind, _ in events], ["cursor", "away"])
        self.assertEqual(events[1], ("away", False))

    @unittest.skipIf(sys.platform == "win32", "the Wayland back ends select on pipes, which Windows cannot")
    def test_wayland_return_crossing_releases_capture_immediately_at_landed_edge(self):
        desktop_portal._position = None
        desktop_portal._zones = []
        desktop_portal._regions = []
        desktop_portal._captured = False
        session_handle = "/org/freedesktop/portal/desktop/session/1_42/test_gh98"
        bus = FakeBus(versions={capture_portal.INTERFACE: 1})
        bus.answers["CreateSession"] = (0, {"session_handle": session_handle, "capabilities": 3})
        bus.answers["GetZones"] = (0, {"zones": [(1920, 1080, 0, 0)], "zone_set": 1})
        bus.answers["SetPointerBarriers"] = (0, {"failed_barriers": []})
        bus.returns["ConnectToEIS"] = (99,)
        ei = FakeEi()
        pointer = FakeDevice("captured relative pointer", {1, 16, 32})
        clock = _FrozenClock()

        rig = Rig(crossing_resistance_px=0)
        rig.sender._desktop = desktop_portal
        hooks = capture_portal.Hooks(
            lambda *args: False,
            lambda *args: False,
            rig.sender.on_motion,
            connect=lambda: bus,
            ei=lambda fd: ei,
            clock=clock,
        )
        hooks.grab_while(lambda: rig.sender.redirecting)
        hooks.barriers_from(rig.sender.zone_models)
        rig.sender.input_held = lambda: hooks.holding
        rig.sender.capture_away_notify = hooks.notify_away
        self.addCleanup(hooks.stop)

        hooks.start()
        wait_for(lambda: bus.made("Enable"), what="session to be enabled")
        ei.feed(("start", pointer, 5))
        bus.emit(portal.OBJECT_PATH, capture_portal.INTERFACE, "Activated",
                 (session_handle, vardict({"activation_id": 5, "cursor_position": (0.0, 500.0), "barrier_id": 1})))
        wait_for(lambda: hooks.holding, what="capture activation")
        ei.feed(("motion", pointer, -10.0, 0.0), ("motion", pointer, -10.0, 0.0))
        wait_for(lambda: rig.sender.redirecting and hooks._away, what="outbound crossing")
        rig.accept_take(B)

        # Return from peer at offset 0.25 on left edge while clock is frozen (LANDING_SECONDS never elapses).
        with only_a_wake_ends_the_wait(capture_portal):
            rig.inbound(B, protocol.switch_v6(rig.sender._owner.route, HERE, edge="left", offset=0.25))
            wait_for(lambda: bus.made("Release") and not hooks.holding, what="immediate Release on edge return")
        releases = [(body[1]["activation_id"][1], body[1]["cursor_position"][1]) for body in bus.made("Release")]
        expected_x, expected_y = return_edge.arrival_position([return_edge.Rect(0, 0, 1920, 1080)], "left", 0.25)
        self.assertEqual(releases, [(5, (float(expected_x), float(expected_y)))])
        self.assertFalse(hooks.holding)

        for _peer, model in rig.sender._models:
            model._arrival_at = None
        hooks.barriers_from(rig.sender.zone_models)
        clock.now += 5.0
        ei.feed(("start", pointer, 6))
        bus.emit(portal.OBJECT_PATH, capture_portal.INTERFACE, "Activated",
                 (session_handle, vardict({"activation_id": 6, "cursor_position": (0.0, 500.0), "barrier_id": 1})))
        wait_for(lambda: hooks.holding, what="second capture activation")
        ei.feed(("motion", pointer, -10.0, 0.0), ("motion", pointer, -10.0, 0.0))
        wait_for(lambda: rig.sender.redirecting, what="second outbound crossing")

    @unittest.skipIf(sys.platform == "win32", "the Wayland back ends select on pipes, which Windows cannot")
    def test_wayland_shortcut_return_releases_capture_immediately_without_cursor_move(self):
        desktop_portal._position = None
        desktop_portal._zones = []
        desktop_portal._regions = []
        desktop_portal._captured = False
        session_handle = "/org/freedesktop/portal/desktop/session/1_42/test_gh98_shortcut"
        bus = FakeBus(versions={capture_portal.INTERFACE: 1})
        bus.answers["CreateSession"] = (0, {"session_handle": session_handle, "capabilities": 3})
        bus.answers["GetZones"] = (0, {"zones": [(1920, 1080, 0, 0)], "zone_set": 1})
        bus.answers["SetPointerBarriers"] = (0, {"failed_barriers": []})
        bus.returns["ConnectToEIS"] = (99,)
        ei = FakeEi()
        pointer = FakeDevice("captured relative pointer", {1, 16, 32})
        clock = _FrozenClock()

        rig = Rig(crossing_resistance_px=0)
        rig.sender._desktop = desktop_portal
        hooks = capture_portal.Hooks(
            lambda *args: False,
            lambda *args: False,
            rig.sender.on_motion,
            connect=lambda: bus,
            ei=lambda fd: ei,
            clock=clock,
        )
        hooks.grab_while(lambda: rig.sender.redirecting)
        hooks.barriers_from(rig.sender.zone_models)
        rig.sender.input_held = lambda: hooks.holding
        rig.sender.capture_away_notify = hooks.notify_away
        self.addCleanup(hooks.stop)

        hooks.start()
        wait_for(lambda: bus.made("Enable"), what="session to be enabled")
        ei.feed(("start", pointer, 9))
        bus.emit(portal.OBJECT_PATH, capture_portal.INTERFACE, "Activated",
                 (session_handle, vardict({"activation_id": 9, "cursor_position": (0.0, 500.0), "barrier_id": 1})))
        wait_for(lambda: hooks.holding, what="capture activation")
        ei.feed(("motion", pointer, -10.0, 0.0), ("motion", pointer, -10.0, 0.0))
        wait_for(lambda: rig.sender.redirecting and hooks._away, what="outbound crossing")
        rig.accept_take(B)

        with only_a_wake_ends_the_wait(capture_portal):
            rig.sender.set_redirecting(False)
            wait_for(lambda: bus.made("Release") and not hooks.holding, what="immediate Release on shortcut return")
        releases = [(body[1]["activation_id"][1], body[1]["cursor_position"][1]) for body in bus.made("Release")]
        self.assertEqual(releases, [(9, (0.0, 500.0))])
        self.assertFalse(hooks.holding)


if __name__ == "__main__":
    unittest.main()
