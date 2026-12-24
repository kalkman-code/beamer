"""A visit keeps its layout-facing way home, independently of the arrival method."""

import unittest
from unittest import mock

from core import protocol, return_edge
from core.tests import made_up_time
from core.tests.responder_harness import B, C, HERE, Machine, entry, reset_receiver_cursor
from mac_app.crossing import CrossingEngine


@made_up_time.each_test
class LayoutReturn(unittest.TestCase):
    def take(self, side, fields, *, zones=None, independent=False, inputs="both", extra_peers=(),
             notch_span=None, driver_way_back=None):
        peer = protocol.id_text(B)
        if zones is None:
            zones = [{"peer": peer, "kind": "edge", "display": "0",
                      "side": return_edge.OPPOSITE[side]}]
        driver = entry(B, "Driver", side=side)
        if isinstance(driver_way_back, bool):
            driver["way_back"] = driver_way_back
        machine = Machine([driver, *extra_peers], zones, notch_span=notch_span)
        responder = machine.responder
        responder._independent_mode = independent
        link = mock.Mock(peer_id=B, own_id=HERE, route=1, name="Driver", held={},
                         key_route_held=set(), pointer_gesture=[],
                         category_held={"keyboard": {}, "mouse": {}})
        reset_receiver_cursor(link)
        message = protocol.focus_v6(1, HERE, **fields)
        if inputs != "both":
            message["data"]["inputs"] = inputs
        focus = protocol.read_focus(message, HERE)
        responder._own_locked(link, focus, machine.settings.data["peers"], zones)
        return machine, link

    def assert_returns(self, machine, link, side, pointer, delta, arrival=None):
        machine.desktop.cursor = pointer
        link.post.reset_mock()
        with mock.patch.object(return_edge, "ARRIVAL_GRACE_SECONDS", 0.0):
            consumed = machine.responder._zones_locked(
                link, {"dx": delta[0], "dy": delta[1]}, [])
        self.assertTrue(consumed, f"{side} return stayed a wall after {arrival}")
        message = link.post.call_args.args[0]
        self.assertEqual(message["type"], protocol.MSG_SWITCH)
        self.assertEqual(message["data"]["next"], protocol.id_text(B))
        self.assertEqual(message["data"]["edge"], return_edge.OPPOSITE[side])

    def test_layout_edge_returns_after_each_arrival_on_both_desktops(self):
        for desktop, side, pointer, delta in (
                ("desk", "left", (0, 540), (-200, 0)),
                ("Mac", "right", (1919, 540), (200, 0))):
            entries = {
                "notch": {"edge": "bottom", "offset": 0.5},
                "edge": {"edge": side, "offset": 0.5, "display": "0", "side": side},
                "corner": {"edge": side, "offset": 0.0, "display": "0", "side": side},
                "shortcut": {},
            }
            for method, fields in entries.items():
                for independent in (False, True):
                    for inputs in ("both", "mouse"):
                        with self.subTest(desktop=desktop, method=method,
                                          independent=independent, inputs=inputs):
                            machine, link = self.take(side, fields, independent=independent, inputs=inputs)
                            self.assert_returns(machine, link, side, pointer, delta, method)

    def test_notch_only_departure_still_has_a_layout_edge_home(self):
        machine, link = self.take("left", {"edge": "bottom", "offset": 0.5}, zones=[])
        self.assert_returns(machine, link, "left", (0, 540), (-200, 0), "notch only")

    def test_shortcut_and_notch_keep_a_layout_return_when_driver_has_no_route(self):
        for method, fields in (("shortcut", {}), ("notch", {"edge": "bottom", "offset": 0.5})):
            with self.subTest(method=method):
                machine, link = self.take("left", fields, zones=[], driver_way_back=False)
                self.assert_returns(machine, link, "left", (0, 540), (-200, 0), method)

    def test_actual_mac_notch_step_can_return_through_the_rig_layout_edge(self):
        step = CrossingEngine(methods=("notch",), resistance_px=0).feed(
            860, 0, 0, -40, (0, 0, 1728, 1117), 1.0, notch_range=(770, 960))
        self.assertTrue(step.crossed)
        self.assertEqual((step.via, step.edge, step.display, step.side), ("notch", "bottom", None, None))
        machine, link = self.take("left", {"edge": step.edge, "offset": step.offset,
                                           "display": step.display, "side": step.side})
        self.assert_returns(machine, link, "left", (0, 540), (-200, 0), "Mac notch step")

    def test_stacked_layout_returns_through_its_facing_edge(self):
        for side, pointer, delta in (("top", (960, 0), (0, -200)),
                                     ("bottom", (960, 1079), (0, 200))):
            with self.subTest(side=side):
                machine, link = self.take(side, {})
                self.assert_returns(machine, link, side, pointer, delta, "shortcut")

    def test_left_out_peer_keeps_layout_return_after_shortcut_and_notch(self):
        for way_back in (True, False, None):
            for method, fields in (("shortcut", {}), ("notch", {"edge": "bottom", "offset": 0.5})):
                with self.subTest(way_back=way_back, method=method):
                    peer_entry = entry(B, "Driver", side="right", left_out=True)
                    if way_back is not None:
                        peer_entry["way_back"] = way_back
                    peers = [peer_entry]
                    machine = Machine(peers, [])
                    link = mock.Mock(peer_id=B, own_id=HERE, route=1, name="Driver", held={},
                                     key_route_held=set(), pointer_gesture=[],
                                     category_held={"keyboard": {}, "mouse": {}})
                    reset_receiver_cursor(link)
                    focus = protocol.read_focus(protocol.focus_v6(1, HERE, **fields), HERE)
                    machine.responder._own_locked(link, focus, peers, [])
                    self.assert_returns(machine, link, "right", (1919, 540), (200, 0),
                                        f"left_out {method} (way_back={way_back})")

    def test_mac_notch_region_and_layout_edge_both_remain_available(self):
        for side, pointer, delta in (("top", (960, 0), (0, -200)),
                                     ("right", (1919, 540), (200, 0))):
            with self.subTest(return_side=side):
                machine, link = self.take("right", {"edge": "left", "offset": 0.5},
                                          zones=[{"peer": protocol.id_text(B), "kind": "notch"}],
                                          notch_span=lambda: (900, 1000))
                self.assert_returns(machine, link, side, pointer, delta, "rig to Mac")

    def test_rearm_keeps_layout_edge_and_end_of_visit_removes_it(self):
        machine, link = self.take("left", {"edge": "bottom", "offset": 0.5})
        machine.responder.rearm()
        self.assert_returns(machine, link, "left", (0, 540), (-200, 0), "rearm")
        machine.responder._end_locked(link)
        self.assertEqual(machine.responder._armed, [])

    def test_keyboard_only_visit_has_no_pointer_return(self):
        for independent in (False, True):
            with self.subTest(independent=independent):
                machine, _ = self.take("left", {}, independent=independent, inputs="keyboard")
                self.assertEqual(machine.responder._armed, [])

    def test_configured_partial_contact_keeps_its_chosen_third(self):
        zone = {"peer": protocol.id_text(B), "kind": "part", "display": "0",
                "side": "left", "parts": ["middle"]}
        machine, link = self.take("left", {"edge": "bottom", "offset": 0.5}, zones=[zone])
        machine.desktop.cursor = (0, 100)
        with mock.patch.object(return_edge, "ARRIVAL_GRACE_SECONDS", 0.0):
            self.assertFalse(machine.responder._zones_locked(link, {"dx": -200, "dy": 0}, []))
        self.assert_returns(machine, link, "left", (0, 540), (-200, 0), "partial contact")

    def test_reachable_peer_cannot_intercept_the_missing_layout_return(self):
        for kind, pointer, delta, detail in (
                ("edge", (0, 540), (-200, 0), {}),
                ("part", (0, 540), (-200, 0), {"parts": ["middle"]}),
                ("corner", (0, 0), (-200, -200), {"corner": "top_left", "edge": "left"})):
            zones = [{"peer": protocol.id_text(C), "kind": kind, "side": "left", **detail}]
            for fields in ({"edge": "bottom", "offset": 0.5, "reach": [C]}, {"reach": [C]}):
                with self.subTest(kind=kind, fields=fields):
                    machine, link = self.take("left", fields, zones=zones,
                                              extra_peers=[entry(C, "Other", side="left")])
                    self.assert_returns(machine, link, "left", pointer, delta, "competing peer")

    def test_removed_display_does_not_suppress_layout_return_on_rearm(self):
        zone = {"peer": protocol.id_text(B), "kind": "edge", "side": "left", "display": "0"}
        machine, link = self.take("left", {"edge": "bottom", "offset": 0.5}, zones=[zone])
        machine.desktop.display_map = lambda: {"replacement": machine.desktop.monitors()[0]}
        machine.responder.rearm()
        self.assert_returns(machine, link, "left", (0, 540), (-200, 0), "display replaced")

    def test_switching_between_fallback_and_configured_edge_keeps_arrival_grace(self):
        zone = {"peer": protocol.id_text(B), "kind": "edge", "side": "left", "display": "0"}
        for change in ("display removed", "edge enabled"):
            with self.subTest(change=change):
                machine, link = self.take("left", {"edge": "bottom", "offset": 0.5},
                                          zones=[zone] if change == "display removed" else [])
                now = [100.0]
                for _, model in machine.responder._armed:
                    model._clock = lambda: now[0]
                    model.start_grace()
                if change == "display removed":
                    machine.desktop.display_map = lambda: {"replacement": machine.desktop.monitors()[0]}
                else:
                    machine.settings.data["zones"] = [zone]
                now[0] += 0.1
                machine.responder.rearm()
                for _, model in machine.responder._armed:
                    model._clock = lambda: now[0]
                machine.desktop.cursor = (0, 540)
                self.assertTrue(machine.responder._zones_locked(link, {"dx": -200, "dy": 0}, []))
                self.assertFalse(link.post.called, "rearming must not end the landing grace")
                now[0] = 100.31
                self.assertTrue(machine.responder._zones_locked(link, {"dx": -200, "dy": 0}, []))
                self.assertEqual(link.post.call_args.args[0]["data"]["next"], protocol.id_text(B))


if __name__ == "__main__":
    unittest.main()
