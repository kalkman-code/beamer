"""VM routes use physical host seams and return to the original host display."""

import copy
import unittest

from core import crossing_state, protocol, receiver, return_edge, settings_sync, ways


HOST, VM, OTHER = [protocol.id_text(bytes([seed]) * 16) for seed in (31, 32, 33)]


def rect(x=0, y=0, w=100, h=100):
    return dict(x=x, y=y, w=w, h=h)


def settings():
    return {
        "machine_id": HOST,
        "peers": [{"id": VM, "port": 24820, "send": True, "caps": ["layout", "displays"]}],
        "layout": {
            HOST: {**rect(w=200), "displays": {"0": rect(), "1": rect(x=100)}},
            VM: {**rect(x=600), "displays": {"guest": rect(w=200, h=200)}},
        },
        "zones": [],
    }


class DisplayPeers(unittest.TestCase):
    def test_host_contacts_are_shared_without_requiring_a_peer(self):
        from core import display_peers
        screens = {"0": rect(), "1": rect(x=100, y=50)}
        self.assertEqual(display_peers.host_contacts(screens), [
            ("0", "1", "right", 50, 100), ("1", "0", "left", 50, 100)])
        for invalid in ({"0": rect(), "1": rect()},
                        {"0": rect(), "1": rect(x=99)},
                        {"0": rect(w=0)}, {}):
            self.assertEqual(display_peers.host_contacts(invalid), [])

    def assign(self, held=None, display="1", peer=VM, target="guest"):
        self.assertTrue(hasattr(crossing_state, "assign_display_peer"),
                        "crossing state has no host-display assignment event")
        return crossing_state.assign_display_peer(
            settings() if held is None else held, display, peer, target_display=target)

    def compile(self, held, **kwargs):
        from core import display_peers
        kwargs.setdefault("platform", "mac")
        kwargs.setdefault("live", lambda _: True)
        return display_peers.compile_routes(held, **kwargs)

    def assigned(self, held=None):
        out = self.assign(held)
        self.assertTrue(out["accepted"], out["reason"])
        return out["settings"]

    def test_assign_and_clear_are_local_pure_events(self):
        held = settings()
        original = copy.deepcopy(held)
        out = self.assign(held)
        self.assertTrue(out["accepted"])
        self.assertTrue(out["changed"])
        self.assertEqual(held, original)
        self.assertEqual(out["settings"]["layout"], held["layout"])
        self.assertEqual(out["settings"]["zones"], [])
        self.assertFalse(out["send_picture"])
        self.assertEqual(out["tell"], [])
        self.assertEqual(out["send_desk"], [])
        self.assertFalse(self.assign(out["settings"])["changed"])
        cleared = self.assign(out["settings"], peer=None, target=None)
        self.assertTrue(cleared["accepted"])
        self.assertNotIn("display_peers", cleared["settings"])
        self.assertEqual(cleared["settings"], original)
        self.assertFalse(self.assign(original, peer=None, target=None)["changed"])

    def test_route_uses_physical_seam_even_when_canvas_is_elsewhere(self):
        held = settings()
        held["layout"][HOST]["display_offsets"] = {"1": {"x": 900, "y": 0}}
        bound = self.assigned(held)
        original = copy.deepcopy(bound)
        result = self.compile(bound)
        self.assertEqual(result["inactive"], {})
        self.assertEqual(result["routes"], [{
            "host_display": "1",
            "zone": {"peer": VM, "kind": "edge", "display": "0", "side": "right",
                     "target_display": "guest", "target_side": "left",
                     "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]},
            "return_zone": {"peer": HOST, "kind": "edge", "display": "guest", "side": "left",
                            "target_display": "0", "target_side": "right",
                            "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]},
        }])
        self.assertEqual(bound, original)

    def test_partial_contact_maps_forward_and_return_through_existing_engine(self):
        held = settings()
        held["layout"][HOST]["displays"]["1"] = rect(x=100, y=50, h=200)
        routes = self.compile(self.assigned(held))["routes"]
        self.assertEqual(len(routes), 1)
        zone = routes[0]["zone"]
        self.assertEqual(zone["contact_span"], [0.5, 1.0])
        self.assertEqual(zone["target_span"], [0.0, 0.25])
        display_map = {"0": return_edge.Rect(0, 0, 100, 100),
                       "1": return_edge.Rect(100, 50, 100, 200)}
        model = receiver.zone_models([zone], held["peers"], {protocol.read_id(VM)}, 10)[0][1]
        self.assertEqual(model.feed(list(display_map.values()), (99, 20), 20, 0,
                                    display_map).action, return_edge.PASS)
        outward = model.feed(list(display_map.values()), (99, 75), 20, 0, display_map)
        self.assertEqual(outward.action, return_edge.CROSS)
        self.assertEqual((outward.display, outward.side), ("guest", "left"))
        self.assertAlmostEqual(outward.offset, 0.125)
        back = receiver.zone_models([routes[0]["return_zone"]],
                                    [{"id": HOST, "port": 24820}], {protocol.read_id(HOST)}, 10)[0][1]
        guest = return_edge.Rect(0, 0, 200, 200)
        returned = back.feed([guest], (0, 25), -20, 0, {"guest": guest})
        self.assertEqual(returned.action, return_edge.CROSS)
        self.assertEqual((returned.display, returned.side), ("0", "right"))
        self.assertAlmostEqual(returned.offset, 0.75)

    def test_four_directions_with_negative_origins(self):
        for target, side, opposite in ((rect(x=100), "right", "left"),
                                       (rect(x=-100), "left", "right"),
                                       (rect(y=100), "bottom", "top"),
                                       (rect(y=-100), "top", "bottom")):
            with self.subTest(side=side):
                held = settings()
                held["layout"][HOST]["displays"]["1"] = target
                route = self.compile(self.assigned(held))["routes"][0]
                self.assertEqual(route["zone"]["side"], side)
                self.assertEqual(route["return_zone"]["side"], opposite)
                self.assertEqual(route["return_zone"]["target_side"], side)

    def test_small_contact_is_not_lost_to_canvas_thirds(self):
        held = settings()
        held["layout"][HOST]["displays"]["1"] = rect(x=100, y=99)
        zone = self.compile(self.assigned(held))["routes"][0]["zone"]
        self.assertEqual(zone["contact_span"], [0.99, 1.0])
        self.assertEqual(zone["target_span"], [0.0, 0.01])

    def test_two_adjacent_sources_get_distinct_return_spans(self):
        held = settings()
        held["layout"][HOST]["displays"] = {
            "0": rect(), "1": rect(x=100, h=200), "2": rect(y=100)}
        routes = self.compile(self.assigned(held))["routes"]
        self.assertEqual([route["zone"]["display"] for route in routes], ["0", "2"])
        self.assertEqual([route["return_zone"]["contact_span"] for route in routes],
                         [[0.0, 0.5], [0.5, 1.0]])

    def test_gap_and_corner_do_not_create_routes(self):
        for target in (rect(x=101), rect(x=100, y=100)):
            held = settings()
            held["layout"][HOST]["displays"]["1"] = target
            result = self.compile(self.assigned(held))
            self.assertEqual(result["routes"], [])
            self.assertEqual(result["inactive"], {"1": "no_host_contact"})

    def test_unassigned_settings_have_no_routes_or_mutation(self):
        held = settings()
        before = copy.deepcopy(held)
        self.assertEqual(self.compile(held), {"routes": [], "inactive": {}})
        self.assertEqual(held, before)

    def test_pause_offline_and_unsupported_platforms_disarm(self):
        held = self.assigned()
        for kwargs, reason in (({"paused": True}, "paused"),
                               ({"live": lambda _: False}, "peer_offline"),
                               ({"platform": "wayland"}, "platform_unsupported"),
                               ({"platform": "unknown"}, "platform_unsupported")):
            result = self.compile(held, **kwargs)
            self.assertEqual(result, {"routes": [], "inactive": {"1": reason}})
        for platform in ("mac", "windows", "x11"):
            self.assertEqual(len(self.compile(held, platform=platform)["routes"]), 1)

    def test_peer_eligibility_is_rechecked_after_assignment(self):
        for patch, reason in (({"send": False}, "send_disabled"),
                              ({"left_out": True}, "peer_inactive"),
                              ({"in_use": False}, "peer_inactive"),
                              ({"dormant": True}, "peer_inactive"),
                              ({"caps": ["layout"]}, "displays_unsupported"),
                              ({"port": 0}, "not_desktop")):
            held = self.assigned()
            held["peers"][0].update(patch)
            self.assertEqual(self.compile(held), {"routes": [], "inactive": {"1": reason}})
            self.assertFalse(self.assign(held)["accepted"])
        held = self.assigned()
        held["peers"] = []
        self.assertEqual(self.compile(held)["inactive"], {"1": "peer_missing"})

    def test_changed_or_missing_topology_needs_explicit_reassignment(self):
        for peer, display in ((HOST, "0"), (HOST, "1"), (VM, "guest")):
            for remove in (False, True):
                with self.subTest(peer=peer, remove=remove):
                    held = self.assigned()
                    if remove:
                        del held["layout"][peer]["displays"][display]
                    else:
                        held["layout"][peer]["displays"][display]["w"] += 1
                    self.assertEqual(self.compile(held)["routes"], [])
                    self.assertTrue(self.compile(held)["inactive"])
        held = self.assigned()
        held["layout"][VM]["displays"]["guest"]["w"] = 300
        self.assertEqual(len(self.compile(self.assigned(held))["routes"]), 1)

    def test_invalid_assignment_is_rejected_without_partial_changes(self):
        for display, peer, target in (("missing", VM, "guest"), ("1", HOST, "0"),
                                      ("1", OTHER, "guest"), ("1", VM, "missing"),
                                      ([], VM, "guest"), ("1", [], "guest")):
            held = settings()
            original = copy.deepcopy(held)
            out = self.assign(held, display, peer, target)
            self.assertFalse(out["accepted"])
            self.assertFalse(out["changed"])
            self.assertEqual(out["settings"], original)
            self.assertEqual(held, original)

    def test_single_or_mirrored_display_cannot_be_assigned(self):
        for displays in ({"1": rect()}, {"0": rect(), "1": rect()},
                         {"0": rect(), "1": rect(x=99)}):
            held = settings()
            held["layout"][HOST]["displays"] = displays
            self.assertFalse(self.assign(held)["accepted"])

    def test_one_host_display_must_remain_and_guest_target_cannot_be_reused(self):
        held = self.assigned()
        self.assertFalse(self.assign(held, "0")["accepted"])
        held = settings()
        held["layout"][HOST]["displays"]["2"] = rect(y=100)
        held = self.assigned(held)
        self.assertEqual(self.assign(held, "2")["reason"], "target_already_assigned")

    def test_assigned_displays_never_become_host_sources(self):
        held = settings()
        held["layout"][HOST]["displays"]["2"] = rect(x=200)
        held["peers"].append({"id": OTHER, "port": 24820, "send": True, "caps": ["displays"]})
        held["layout"][OTHER] = {**rect(x=900), "displays": {"other": rect()}}
        held = self.assigned(held)
        held = self.assign(held, "2", OTHER, "other")["settings"]
        result = self.compile(held)
        self.assertEqual(len(result["routes"]), 1)
        self.assertEqual(result["routes"][0]["zone"]["display"], "0")
        self.assertEqual(result["inactive"], {"2": "no_host_contact"})

    def test_malformed_saved_data_never_arms_a_route(self):
        for value in (None, [], "bad", {}, {"assignments": []},
                      {"assignments": {"1": None}},
                      {"assignments": {"1": {"peer": []}}}):
            held = settings()
            held["display_peers"] = value
            self.assertEqual(self.compile(held)["routes"], [])

    def test_malformed_peer_collection_is_a_refusal_not_an_exception(self):
        for peers in (None, 7, "bad", {}):
            held = self.assigned()
            held["peers"] = peers
            self.assertEqual(self.assign(held)["reason"], "invalid_peers")
            self.assertEqual(self.compile(held), {"routes": [], "inactive": {"1": "invalid_peers"}})

    def test_offline_assignment_becomes_host_source_for_a_ready_neighbour(self):
        held = settings()
        held["layout"][HOST]["displays"]["2"] = rect(x=200)
        held["peers"].append({"id": OTHER, "port": 24820, "send": True, "caps": ["displays"]})
        held["layout"][OTHER] = {**rect(x=900), "displays": {"other": rect()}}
        held = self.assigned(held)
        held = self.assign(held, "2", OTHER, "other")["settings"]
        result = self.compile(held, live=lambda peer: peer == OTHER)
        self.assertEqual(result["inactive"], {"1": "peer_offline"})
        self.assertEqual(len(result["routes"]), 1)
        self.assertEqual(result["routes"][0]["zone"]["peer"], OTHER)
        self.assertEqual(result["routes"][0]["zone"]["display"], "1")
        self.assertEqual(result["routes"][0]["return_zone"]["target_display"], "1")

    def test_local_assignment_does_not_enter_shared_settings_or_picture_zones(self):
        held = self.assigned()
        ordinary = ways.compile_layout(held, held["layout"])
        self.assertEqual(ordinary["settings"]["zones"], [])
        data = settings_sync.message_data(True, 7, {"display_peers": held["display_peers"]})
        self.assertNotIn("display_peers", data)
        self.assertNotIn("display_peers", data.get("crossing", {}))
        self.assertNotIn("display_peers", data.get("design", {}))


if __name__ == "__main__":
    unittest.main()
