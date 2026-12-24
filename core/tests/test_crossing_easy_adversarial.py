"""Adversarial Easy Crossing tests through the headless settings and layout events."""

import copy
import json
import unittest

from core import crossing_state, desk_zones, edge_segments, profiles, protocol, return_edge, settings_sync
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


A, B, C = (protocol.id_text(bytes([number]) * 16) for number in (1, 2, 3))
PLATFORM = "windows"
NORMAL_DISPLAY = {"0": return_edge.Rect(0, 0, 120, 90)}
STACKED_DISPLAYS = {**NORMAL_DISPLAY, "1": return_edge.Rect(0, 90, 120, 90)}


def _tile(x, y, width=120, height=90, *, displays=NORMAL_DISPLAY):
    return {"x": x, "y": y, "w": width, "h": height,
            "displays": {key: {"x": rect.x, "y": rect.y, "w": rect.width, "h": rect.height}
                         for key, rect in displays.items()}}


def _row_layout():
    return {A: _tile(-120, 0), B: _tile(0, 0), C: _tile(120, 0)}


def _stacked_layout():
    return {A: _tile(0, 0, height=180, displays=STACKED_DISPLAYS),
            B: _tile(120, 7, height=77), C: _tile(120, 100, height=70)}


def _settings(machine, layout, *, capable=None):
    names = {A: "A", B: "B", C: "C"}
    peers = [{"id": ident, "name": names[ident], "port": 24820, "linked": True,
              "send": True, "allow_drive": True, "side": ""}
             for ident in layout if ident != machine]
    raw = {"machine_id": machine, "name": names[machine], "peers": peers, "zones": [],
           "layout": copy.deepcopy(layout), "layout_set_at": 100, "layout_by": machine}
    loaded, _ = profiles.before_load(raw, now=100)
    return profiles.after_load(loaded, platform=PLATFORM, now=100,
                               capable=set(layout) if capable is None else capable)[0]


def _document(settings):
    desk = settings["crossing_desk"]
    return profiles.profile_zone_document(desk["profiles"][profiles.active_id(settings)])


def _routes(settings):
    return {(zone["peer"], zone.get("display"), zone["side"])
            for zone in settings["zones"] if zone.get("side") and zone.get("peer")}


def _actions(settings):
    return settings.get("virtual_desktops", {}).get("actions", [])


class EasyCrossingAdversarialTests(unittest.TestCase):
    def _apply(self, event, settings, *args, now, **kwargs):
        out = event(settings, *args, now=now, **kwargs)
        self.assertTrue(out["accepted"], out.get("reason"))
        return out["settings"]

    def _receive_desk(self, settings, sender, *, now, paths=None, capabilities=None):
        source = sender["machine_id"]
        caps = ({"settings", "profiles", profiles.ZONE_REGISTERS_CAPABILITY}
                if capabilities is None else capabilities)
        data = settings_sync.message_data(False, now, by=source)
        data["desk"] = profiles.desk_message(sender, paths)
        wire = json.loads(json.dumps(settings_sync.for_capabilities(data, caps)))
        incoming = profiles.read_desk_state(wire, now=now, capabilities=caps)
        self.assertIsNotNone(incoming)
        return self._apply(crossing_state.desk_arrived, settings, incoming,
                           source=source, now=now)

    def _shared_row(self):
        layout = _row_layout()
        a = self._apply(crossing_state.set_same_ways, _settings(A, layout), True, now=105)
        b = self._receive_desk(_settings(B, layout), a, now=106)
        self.assertTrue(profiles.same_ways_on(a))
        self.assertTrue(profiles.same_ways_on(b))
        return a, b

    def test_two_screen_paused_document_survives_reload_and_restores_exactly(self):
        settings = _settings(A, _stacked_layout())
        doc = desk_zones.paint(desk_zones.empty(), A, "0",
                               [{"side": "right", "span": [0.11, 0.59]},
                                {"side": "bottom", "span": [0.23, 0.71]}],
                               {"kind": "next"}, zone_id="upper-multi-side")
        doc = desk_zones.paint(doc, A, "1", [{"side": "right", "span": [0.17, 0.76]}],
                               {"kind": "cross", "target": B}, zone_id="lower-cross")
        doc = desk_zones.easy_set_corner(doc, A, "1", "top_left", {"kind": "previous"})
        advanced = self._apply(crossing_state.set_zone_document, settings, doc, now=110)
        self.assertTrue(profiles.advanced_edges_on(advanced))
        before = _document(advanced)
        self.assertCountEqual([(action["display"], action["action"]) for action in _actions(advanced)],
                              [("0", "next"), ("0", "next"), ("1", "previous")])
        easy = self._apply(crossing_state.set_advanced_edges, advanced, False, now=111)
        self.assertTrue(profiles.custom_zones_paused(easy))
        self.assertEqual(_document(easy), before)
        self.assertEqual(_routes(easy), {(B, "0", "right"), (C, "1", "right")})
        self.assertEqual([(action["display"], action["action"]) for action in _actions(easy)],
                         [("1", "previous")])

        loaded, notes = profiles.before_load(json.loads(json.dumps(easy)), now=112)
        self.assertEqual(notes, [])
        reloaded, _ = profiles.after_load(loaded, platform=PLATFORM, now=112)
        self.assertFalse(profiles.advanced_edges_on(reloaded))
        self.assertTrue(profiles.custom_zones_paused(reloaded))
        restored = self._apply(crossing_state.set_advanced_edges, reloaded, True, now=113)
        self.assertFalse(profiles.custom_zones_paused(restored))
        self.assertNotIn("paused_zones", restored["crossing_own"])
        expected_migrated, _ = edge_segments.migrate_painted_document(before)
        self.assertEqual(desk_zones.zone_values(_document(restored)),
                         desk_zones.zone_values(expected_migrated))
        self.assertEqual(restored["zones"], advanced["zones"])
        self.assertCountEqual(
            [(a["display"], a["action"], a.get("edge"), tuple(a.get("span", ()))) for a in _actions(restored)],
            [(a["display"], a["action"], a.get("edge"), tuple(a.get("span", ()))) for a in _actions(advanced)],
        )

    def test_editing_a_paused_span_does_not_activate_its_now_exact_third(self):
        settings = _settings(A, {A: _tile(0, 0), B: _tile(120, 0)})
        doc = desk_zones.paint(desk_zones.empty(), A, "0",
                               [{"side": "right", "span": [0.0, 0.82]}],
                               {"kind": "next"}, zone_id="painted-next")
        advanced = self._apply(crossing_state.set_zone_document, settings, doc, now=110)
        easy = self._apply(crossing_state.set_advanced_edges, advanced, False, now=111)
        self.assertEqual(_actions(easy), [])
        edited = self._apply(crossing_state.easy_set_edge, easy, "0", "right", "middle",
                             None, now=112)
        self.assertTrue(profiles.custom_zones_paused(edited))
        self.assertEqual(_actions(edited), [])

    def test_repeated_easy_selection_keeps_the_original_painted_span(self):
        settings = _settings(A, {A: _tile(0, 0), B: _tile(120, 0)})
        doc = desk_zones.paint(desk_zones.empty(), A, "0",
                               [{"side": "right", "span": [0.12, 0.85]}],
                               {"kind": "next"}, zone_id="original-span")
        advanced = self._apply(crossing_state.set_zone_document, settings, doc, now=110)
        easy = self._apply(crossing_state.set_advanced_edges, advanced, False, now=111)
        edited = self._apply(crossing_state.easy_set_edge, easy, "0", "right", "end",
                             None, now=112)
        selected_again = self._apply(crossing_state.set_advanced_edges, edited, False, now=113)
        restored = self._apply(crossing_state.set_advanced_edges, selected_again, True, now=114)
        saved = {zone["id"]: zone for zone in _document(restored)["zones"]}
        self.assertEqual(saved["original-span"], doc["zones"][0])

    def test_clearing_end_third_of_whole_override_keeps_other_thirds_in_easy(self):
        layout = {A: _tile(0, 0), B: _tile(120, 0)}
        settings = _settings(A, layout)
        held = self._apply(crossing_state.easy_set_edge, settings, "0", "right", "whole",
                           None, now=110)
        cleared = self._apply(crossing_state.easy_set_edge, held, "0", "right", "end",
                              clear=True, touching_peer=B, now=111)
        self.assertEqual(desk_zones.easy_part_job(_document(cleared), A, "0", "right", "start")["status"],
                         "override")
        self.assertEqual(desk_zones.easy_part_job(_document(cleared), A, "0", "right", "middle")["status"],
                         "override")
        self.assertEqual(desk_zones.easy_part_job(_document(cleared), A, "0", "right", "end")["status"],
                         "automatic")
        self.assertFalse(profiles.advanced_edges_on(cleared))

    def test_hold_on_middle_third_clips_both_sides_of_partial_contact(self):
        settings = _settings(A, {A: _tile(0, 0), B: _tile(120, 15)})
        held = self._apply(crossing_state.easy_set_edge, settings, "0", "right", "middle",
                           None, now=110)
        zones = sorted((zone for zone in held["zones"] if zone.get("side") == "right"),
                       key=lambda zone: zone["contact_span"])
        self.assertEqual(len(zones), 2)
        for zone in zones:
            self.assertEqual((zone["peer"], zone["display"], zone["target_display"], zone["target_side"]),
                             (B, "0", "0", "left"))
        for zone, source, target in zip(zones, [(1 / 6, 1 / 3), (2 / 3, 1)], [(0, 1 / 6), (1 / 2, 5 / 6)]):
            for actual, wanted in zip(zone["contact_span"], source):
                self.assertAlmostEqual(actual, wanted, places=4)
            for actual, wanted in zip(zone["target_span"], target):
                self.assertAlmostEqual(actual, wanted, places=4)

    def test_corner_only_touch_can_be_held_and_restored(self):
        settings = _settings(A, {A: _tile(0, 0), B: _tile(120, 90)})
        automatic = [{"peer": B, "kind": "corner", "display": "0", "side": "right",
                      "corner": "bottom_right", "edge": "right",
                      "target_display": "0", "target_side": "left"}]
        self.assertEqual(settings["zones"], automatic)
        held = self._apply(crossing_state.easy_set_corner, settings, "0", "bottom_right",
                           None, now=110)
        self.assertEqual(held["zones"], [])
        cleared = self._apply(crossing_state.easy_set_corner, held, "0", "bottom_right",
                              clear=True, now=111)
        self.assertEqual(cleared["zones"], automatic)

    def test_same_corner_on_two_monitors_links_each_monitor_to_its_neighbour(self):
        separated = {**NORMAL_DISPLAY, "1": return_edge.Rect(240, 0, 120, 90)}
        settings = _settings(A, {A: _tile(0, 0, width=360, displays=separated),
                                 B: _tile(120, -90, width=60), C: _tile(360, -90, width=60)})
        corners = {(zone["display"], zone["corner"], zone["peer"])
                   for zone in settings["zones"] if zone["kind"] == "corner"}
        self.assertEqual(corners, {("0", "top_right", B), ("1", "top_right", C)})

    def test_rotation_of_lower_monitor_recomputes_contact_for_each_display(self):
        layout = _stacked_layout()
        settings = _settings(A, layout)
        self.assertEqual(_routes(settings), {(B, "0", "right"), (C, "1", "right")})
        portrait = {**NORMAL_DISPLAY, "1": return_edge.Rect(0, 90, 90, 120)}
        rotated = self._apply(crossing_state.displays_changed, settings, own_displays=portrait,
                              platform=PLATFORM, capable=set(layout), now=110)
        self.assertEqual(_routes(rotated), {(B, "0", "right"), (C, "1", "right")})
        upper = next(zone for zone in rotated["zones"] if zone["peer"] == B)
        lower = next(zone for zone in rotated["zones"] if zone["peer"] == C)
        self.assertAlmostEqual(upper["contact_span"][0], 7 / 90)
        self.assertAlmostEqual(upper["contact_span"][1], 84 / 90)
        self.assertAlmostEqual(lower["contact_span"][0], 10 / 120)
        self.assertAlmostEqual(lower["contact_span"][1], 80 / 120)
        restored = self._apply(crossing_state.displays_changed, rotated,
                               own_displays=STACKED_DISPLAYS, platform=PLATFORM,
                               capable=set(layout), now=111)
        self.assertEqual(restored["zones"], settings["zones"])

    def test_three_in_a_row_only_link_to_immediate_neighbours(self):
        layout = _row_layout()
        expected = {A: {(B, "0", "right")}, B: {(A, "0", "left"), (C, "0", "right")},
                    C: {(B, "0", "left")}}
        for machine, routes in expected.items():
            with self.subTest(machine=machine):
                self.assertEqual(_routes(_settings(machine, layout)), routes)

    def test_l_shape_holding_one_arm_leaves_the_other_at_its_original_span(self):
        layout = {A: _tile(30, 90), B: _tile(0, 0), C: _tile(120, 0)}
        settings = _settings(B, layout)
        self.assertEqual(_routes(settings), {(A, "0", "bottom"), (C, "0", "right")})
        bottom, = [zone for zone in settings["zones"] if zone.get("side") == "bottom"]
        self.assertEqual(bottom["contact_span"], [0.25, 1.0])
        held = self._apply(crossing_state.easy_set_edge, settings, "0", "right", "whole",
                           None, now=110)
        self.assertEqual(held["zones"], [bottom])
        cleared = self._apply(crossing_state.easy_set_edge, held, "0", "right", "whole",
                              clear=True, touching_peer=C, now=111)
        self.assertEqual(cleared["zones"], settings["zones"])

    def test_automatic_neighbour_disappears_while_offline_then_relinks(self):
        layout = _row_layout()
        settings = _settings(B, layout)
        offline, _ = profiles.reconcile(settings, platform=PLATFORM, capable=set(layout),
                                        gone=lambda peer: peer == A, now=110)
        self.assertEqual(_routes(offline), {(C, "0", "right")})
        self.assertEqual(offline["layout"], settings["layout"])
        back = self._apply(crossing_state.link_up, offline, A, own_displays=NORMAL_DISPLAY,
                           platform=PLATFORM, capable=set(layout), now=111)
        self.assertEqual(back["zones"], settings["zones"])

    def test_manual_destination_is_dormant_while_offline_and_restores_on_relink(self):
        layout = _row_layout()
        settings = _settings(B, layout)
        manual = self._apply(crossing_state.easy_set_edge, settings, "0", "top", "whole",
                             {"kind": "cross", "target": A}, now=110)
        self.assertIn((A, "0", "top"), _routes(manual))
        offline, _ = profiles.reconcile(manual, platform=PLATFORM, capable=set(layout),
                                        gone=lambda peer: peer == A, now=111)
        self.assertEqual(_document(offline), _document(manual))
        back = self._apply(crossing_state.link_up, offline, A, own_displays=NORMAL_DISPLAY,
                           platform=PLATFORM, capable=set(layout), now=112)
        self.assertEqual(back["zones"], manual["zones"])
        self.assertEqual(_routes(offline), {(C, "0", "right")})

    def test_unplugged_screen_keeps_saved_override_and_drops_its_live_route(self):
        layout = _stacked_layout()
        settings = _settings(A, layout)
        manual = self._apply(crossing_state.easy_set_edge, settings, "1", "left", "middle",
                             {"kind": "cross", "target": C}, now=110)
        self.assertIn((C, "1", "left"), _routes(manual))
        unplugged = self._apply(crossing_state.displays_changed, manual, own_displays=NORMAL_DISPLAY,
                                platform=PLATFORM, capable=set(layout), now=111)
        self.assertEqual(_document(unplugged), _document(manual))
        self.assertEqual(set(unplugged["layout"][A]["displays"]), {"0"})
        back = self._apply(crossing_state.displays_changed, unplugged,
                           own_displays=STACKED_DISPLAYS, platform=PLATFORM,
                           capable=set(layout), now=112)
        self.assertEqual(back["zones"], manual["zones"])
        self.assertFalse(any(zone.get("display") == "1" for zone in unplugged["zones"]))

    def test_legacy_arrangement_updates_side_without_touching_paused_zones(self):
        layout = {A: _tile(0, 0), B: _tile(120, 0)}
        settings = _settings(A, layout, capable={A})
        doc = desk_zones.paint(desk_zones.empty(), A, "0", [{"side": "bottom", "span": [0.12, 0.58]}],
                               {"kind": "next"}, zone_id="local-paint")
        saved = self._apply(crossing_state.set_zone_document, settings, doc, now=110)
        easy = self._apply(crossing_state.set_advanced_edges, saved, False, now=111)
        legacy = {"edge": "right", "set_at": 120, "by": protocol.read_id(B)}
        arrived = self._apply(crossing_state.receive_arrangement, easy, B, legacy,
                              platform=PLATFORM, capable={A}, live=None, gone=None, now=120)
        self.assertEqual(arrived["peers"][0]["side"], "left")
        self.assertTrue(profiles.custom_zones_paused(arrived))
        self.assertEqual(_document(arrived), doc)
        self.assertEqual(_actions(arrived), [])

    def test_legacy_shared_row_arrives_without_resetting_local_easy_choice(self):
        a, b = self._shared_row()
        a = self._apply(crossing_state.set_advanced_edges, a, False, now=110)
        a = self._apply(crossing_state.easy_set_edge, a, "0", "top", "middle",
                        {"kind": "wrap"}, now=111)
        edited = self._apply(crossing_state.edit_other, b, A, B, edge=False, now=112)
        arrived = self._receive_desk(a, edited, now=113, capabilities={"settings", "profiles"},
                                    paths=[("row", profiles.active_id(edited), A)])
        self.assertFalse(profiles.in_force(arrived)[0][B]["ways"]["edge"])
        self.assertIs(arrived["crossing_own"]["advanced_edges"], False)
        self.assertEqual(_document(arrived), _document(a))
        self.assertEqual(_actions(arrived), _actions(a))

    def test_concurrent_distinct_shared_edits_survive_in_both_arrival_orders(self):
        a, b = self._shared_row()
        one = self._apply(crossing_state.easy_set_edge, a, "0", "right", "start",
                          None, now=120)
        two = self._apply(crossing_state.easy_set_corner, b, "0", "bottom_left",
                          {"kind": "previous"}, now=120)
        observer = _settings(C, _row_layout())
        first = self._receive_desk(self._receive_desk(observer, one, now=121), two, now=122)
        second = self._receive_desk(self._receive_desk(observer, two, now=121), one, now=122)
        self.assertEqual(_document(first), _document(second))
        self.assertEqual({(zone["computer"], zone["job"]["kind"] if zone["job"] else None)
                          for zone in _document(first)["zones"]}, {(A, None), (B, "previous")})

    def test_same_display_key_and_third_on_different_machines_survive_concurrent_edits(self):
        a, b = self._shared_row()
        one = self._apply(crossing_state.easy_set_edge, a, "0", "right", "middle",
                          None, now=120)
        two = self._apply(crossing_state.easy_set_edge, b, "0", "right", "middle",
                          {"kind": "wrap"}, now=120)
        merged_a = self._receive_desk(one, two, now=121)
        merged_b = self._receive_desk(two, one, now=121)
        self.assertEqual(_document(merged_a), _document(merged_b))
        self.assertEqual({(zone["computer"], zone["job"]["kind"] if zone["job"] else None)
                          for zone in _document(merged_a)["zones"]}, {(A, None), (B, "wrap")})


if __name__ == "__main__":
    unittest.main()
