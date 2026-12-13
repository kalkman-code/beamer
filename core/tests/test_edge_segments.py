"""Core granular edge segments: split, resize, merge, types, feature flag, migration, and desk sync."""

import copy
import json
import unittest
from unittest import mock

from core import crossing_state, desk_zones, edge_segments, feature_flags, profiles, protocol, settings_sync
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401

HERE = protocol.id_text(b"\x11" * 16)
PEER_B = protocol.id_text(b"\x12" * 16)
PEER_C = protocol.id_text(b"\x13" * 16)


def _settings(*, same_ways=False, extra_peer=True, displays=None):
    own_displays = displays or {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}
    peers = [
        {"id": PEER_B, "name": "Studio PC", "port": 24820, "side": "right",
         "send": True, "allow_drive": True, "linked": True},
    ]
    layout = {
        HERE: {"x": 0, "y": 0, "w": 160, "h": 100, "displays": own_displays},
        PEER_B: {"x": 160, "y": 0, "w": 160, "h": 100,
                 "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}},
    }
    if extra_peer:
        peers.append({"id": PEER_C, "name": "Linux Box", "port": 24820, "side": "left",
                      "send": True, "allow_drive": True, "linked": True})
        layout[PEER_C] = {"x": -160, "y": 0, "w": 160, "h": 100,
                          "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}}
    raw = {"machine_id": HERE, "name": "This Mac", "peers": peers, "layout": layout, "zones": []}
    loaded, _ = profiles.before_load(raw, now=100)
    loaded.pop(profiles.UPGRADE_PENDING, None)
    reconciled, _ = profiles.reconcile(loaded, platform="mac", now=100)
    if same_ways:
        reconciled = crossing_state.set_same_ways(reconciled, True, platform="mac", now=101)["settings"]
    return reconciled


class EdgeSegmentsTests(unittest.TestCase):
    def test_advanced_edges_off_by_default_and_toggles_cleanly(self):
        settings = _settings()
        self.assertFalse(profiles.advanced_edges_on(settings))
        self.assertFalse(profiles.opens_in_advanced_edges(settings))

        on = crossing_state.set_advanced_edges(settings, True, platform="mac", now=110)["settings"]
        self.assertTrue(profiles.advanced_edges_on(on))
        self.assertFalse(profiles.opens_in_advanced_edges(on))

        off = crossing_state.set_advanced_edges(on, False, platform="mac", now=111)["settings"]
        self.assertFalse(profiles.advanced_edges_on(off))

    def test_split_resize_configure_and_merge_segments(self):
        settings = crossing_state.set_advanced_edges(_settings(), True, platform="mac", now=105)["settings"]
        touching = edge_segments.touching_spans_for_edge(settings["layout"], HERE, "0", "right")
        self.assertEqual(touching, [([0.0, 1.0], PEER_B)])

        # Initially 1 whole automatic segment crossing to PEER_B.
        doc = profiles.effective_zone_document(settings)
        segs = edge_segments.segments_for_edge(doc, HERE, "0", "right", touching=touching)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]["span"], [0.0, 1.0])
        self.assertEqual(segs[0]["kind"], "cross")
        self.assertEqual(segs[0]["target"], PEER_B)

        # Split at 0.35 -> 2 segments [0.0, 0.35] and [0.35, 1.0].
        out = crossing_state.split_edge_segment(settings, "0", "right", 0.35, touching=touching,
                                                platform="mac", now=110)
        self.assertTrue(out["accepted"])
        s1 = out["settings"]
        segs = edge_segments.segments_for_edge(profiles.effective_zone_document(s1), HERE, "0", "right", touching=touching)
        self.assertEqual([s["span"] for s in segs], [[0.0, 0.35], [0.35, 1.0]])

        # Split segment 1 at midpoint -> 3 segments: [0.0, 0.35], [0.35, 0.675], [0.675, 1.0].
        s2 = crossing_state.split_edge_segment(s1, "0", "right", segment_index=1, touching=touching,
                                               platform="mac", now=111)["settings"]
        segs = edge_segments.segments_for_edge(profiles.effective_zone_document(s2), HERE, "0", "right", touching=touching)
        self.assertEqual([s["span"] for s in segs], [[0.0, 0.35], [0.35, 0.675], [0.675, 1.0]])

        # Resize boundary 1 to 0.70.
        s3 = crossing_state.resize_edge_boundary(s2, "0", "right", 1, 0.70, touching=touching,
                                                 platform="mac", now=112)["settings"]
        segs = edge_segments.segments_for_edge(profiles.effective_zone_document(s3), HERE, "0", "right", touching=touching)
        self.assertEqual([s["span"] for s in segs], [[0.0, 0.35], [0.35, 0.7], [0.7, 1.0]])

        # Set segment 0 = Crosses (PEER_B), segment 1 = Action (next desktop), segment 2 = Blocked (None).
        s4 = crossing_state.set_edge_segment(s3, "0", "right", 0, {"kind": "cross", "target": PEER_B},
                                             touching=touching, platform="mac", now=113)["settings"]
        s5 = crossing_state.set_edge_segment(s4, "0", "right", 1, {"kind": "next"},
                                             touching=touching, platform="mac", now=114)["settings"]
        s6 = crossing_state.set_edge_segment(s5, "0", "right", 2, None,
                                             touching=touching, platform="mac", now=115)["settings"]
        segs = edge_segments.segments_for_edge(profiles.effective_zone_document(s6), HERE, "0", "right", touching=touching)
        self.assertEqual([s["kind"] for s in segs], ["cross", "action", "blocked"])
        self.assertEqual(segs[0]["target"], PEER_B)
        self.assertEqual(segs[1]["job"], {"kind": "next"})
        self.assertIsNone(segs[2]["job"])

        # Runtime compiles exact crossing span [0.0, 0.35] and action span [0.35, 0.7], and blocks [0.7, 1.0].
        right_zones = [z for z in s6["zones"] if z.get("side") == "right"]
        self.assertEqual(len(right_zones), 1)
        self.assertEqual(right_zones[0]["peer"], PEER_B)
        self.assertEqual(right_zones[0]["contact_span"], [0.0, 0.35])
        actions = [a for a in s6.get("virtual_desktops", {}).get("actions", []) if a.get("edge") == "right"]
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["action"], "next")
        self.assertEqual(actions[0]["span"], [0.35, 0.7])

        # Merge boundary 1 (keep left -> Action expands to [0.35, 1.0]).
        s7 = crossing_state.merge_edge_boundary(s6, "0", "right", 1, keep="left", touching=touching,
                                                platform="mac", now=116)["settings"]
        segs = edge_segments.segments_for_edge(profiles.effective_zone_document(s7), HERE, "0", "right", touching=touching)
        self.assertEqual([s["span"] for s in segs], [[0.0, 0.35], [0.35, 1.0]])
        self.assertEqual([s["kind"] for s in segs], ["cross", "action"])

        # Reset edge -> back to 1 automatic segment crossing to PEER_B.
        s8 = crossing_state.reset_edge_segments(s7, "0", "right", touching_peer=PEER_B,
                                                platform="mac", now=117)["settings"]
        segs = edge_segments.segments_for_edge(profiles.effective_zone_document(s8), HERE, "0", "right", touching=touching)
        self.assertEqual(len(segs), 1)
        self.assertTrue(segs[0]["automatic"])
        self.assertEqual(segs[0]["kind"], "cross")

    def test_action_segment_respects_edge_actions_feature_flag(self):
        settings = crossing_state.set_advanced_edges(_settings(), True, platform="mac", now=105)["settings"]
        touching = edge_segments.touching_spans_for_edge(settings["layout"], HERE, "0", "right")
        s1 = crossing_state.split_edge_segment(settings, "0", "right", 0.5, touching=touching,
                                               platform="mac", now=110)["settings"]
        with mock.patch.object(feature_flags, "EDGE_ACTIONS_ENABLED", True):
            s2 = crossing_state.set_edge_segment(s1, "0", "right", 1, {"kind": "desktop", "number": 3},
                                                 touching=touching, platform="mac", now=111)["settings"]
            actions = s2.get("virtual_desktops", {}).get("actions", [])
            self.assertTrue(any(a.get("action") == "desktop" and a.get("desktop") == 3 and a.get("span") == [0.5, 1.0]
                                for a in actions))

        # When flag is OFF, saved segment stays intact in profile, but runtime arms no edge actions.
        with mock.patch.object(feature_flags, "EDGE_ACTIONS_ENABLED", False):
            reconciled, _ = profiles.reconcile(s2, platform="mac", now=112)
            self.assertEqual(reconciled.get("virtual_desktops", {}).get("actions", []), [])
            segs = edge_segments.segments_for_edge(profiles.effective_zone_document(reconciled), HERE, "0", "right")
            self.assertEqual(segs[1]["job"], {"kind": "desktop", "number": 3})

        # Turning flag back ON restores the runtime action cleanly.
        with mock.patch.object(feature_flags, "EDGE_ACTIONS_ENABLED", True):
            restored, _ = profiles.reconcile(reconciled, platform="mac", now=113)
            self.assertTrue(any(a.get("action") == "desktop" and a.get("desktop") == 3
                                for a in restored.get("virtual_desktops", {}).get("actions", [])))

    def test_existing_painted_zones_migrate_into_per_edge_segments(self):
        # Multi-side painted zone wrapping round right + bottom, plus a corner and a single-side zone.
        doc = desk_zones.paint(
            desk_zones.empty(), HERE, "0",
            [{"side": "right", "span": [0.15, 0.65]}, {"side": "bottom", "span": [0.2, 0.8]}],
            {"kind": "cross", "target": PEER_C}, zone_id="painted-wrap",
        )
        doc = desk_zones.paint(
            doc, HERE, "0",
            [{"side": "left", "span": [0.1, 0.4]}],
            {"kind": "next"}, zone_id="painted-single",
        )
        doc = desk_zones.paint_corner(doc, HERE, "0", "top_left", {"kind": "previous"}, zone_id="painted-corner")
        doc = desk_zones.set_notch(doc, HERE, "0", {"kind": "cross", "target": PEER_B})

        self.assertTrue(edge_segments.needs_migration(doc))
        migrated, changed = edge_segments.migrate_painted_document(doc)
        self.assertTrue(changed)
        self.assertTrue(desk_zones.validate(migrated))
        self.assertFalse(edge_segments.needs_migration(migrated))

        # Every path zone is now a single-side segment; corner and notch survive untouched.
        for zone in migrated["zones"]:
            if zone.get("shape") != "corner":
                self.assertEqual(len(zone["path"]), 1)
        self.assertEqual(migrated["notches"], doc["notches"])
        self.assertEqual(desk_zones.easy_corner_job(migrated, HERE, "0", "top_left")["job"], {"kind": "previous"})

        # Exact segment spans are preserved on every edge.
        right_segs = edge_segments.segments_for_edge(migrated, HERE, "0", "right")
        self.assertEqual([s["span"] for s in right_segs], [[0.0, 0.15], [0.15, 0.65], [0.65, 1.0]])
        self.assertEqual(right_segs[1]["job"], {"kind": "cross", "target": PEER_C})

        bottom_segs = edge_segments.segments_for_edge(migrated, HERE, "0", "bottom")
        self.assertEqual([s["span"] for s in bottom_segs], [[0.0, 0.2], [0.2, 0.8], [0.8, 1.0]])
        self.assertEqual(bottom_segs[1]["job"], {"kind": "cross", "target": PEER_C})

        # Runtime compilation before and after migration produces identical crossing zones and actions.
        before_rt = desk_zones.compile_runtime(doc, HERE)
        after_rt = desk_zones.compile_runtime(migrated, HERE)
        self.assertEqual(sorted((z["side"], tuple(z["contact_span"]), z["peer"]) for z in before_rt["zones"] if z["kind"] == "edge"),
                         sorted((z["side"], tuple(z["contact_span"]), z["peer"]) for z in after_rt["zones"] if z["kind"] == "edge"))
        self.assertEqual(sorted((a["action"], a.get("edge"), tuple(a.get("span", ()))) for a in before_rt["actions"]),
                         sorted((a["action"], a.get("edge"), tuple(a.get("span", ()))) for a in after_rt["actions"]))

        # before_load automatically migrates saved profiles holding legacy painted zones.
        settings = _settings()
        with_painted = crossing_state.set_zone_document(settings, doc, now=110)["settings"]
        reloaded, _ = profiles.before_load(json.loads(json.dumps(with_painted)), now=120)
        reloaded_doc = profiles.profile_zone_document(profiles._active_profile(reloaded))
        self.assertFalse(edge_segments.needs_migration(reloaded_doc))
        self.assertEqual(len([z for z in reloaded_doc["zones"] if z.get("shape") != "corner"]), 3)

    def test_migrating_a_blocked_edge_keeps_its_corner_clearance_after_reload(self):
        from core.tests.test_zerozone import screenshot_document
        original = screenshot_document(HERE, "0")
        stored = crossing_state.set_zone_document(_settings(), original, now=110)["settings"]
        loaded, _ = profiles.before_load(json.loads(json.dumps(stored)), now=120)
        document = profiles.effective_zone_document(loaded)
        self.assertTrue(desk_zones.validate(document))
        self.assertEqual({z["corner"] for z in document["zones"] if z.get("shape") == "corner"},
                         set(desk_zones.CORNERS))
        self.assertCountEqual([piece for z in document["zones"] for piece in z["path"]],
                              original["zones"][0]["path"])
        self.assertEqual(edge_segments.migrate_painted_document(document), (document, False))

    def test_migration_never_discards_zones_to_fit_the_document_limit(self):
        original = desk_zones.paint(desk_zones.empty(), HERE, "0", [
            {"side": "right", "span": [0.1, 0.5]}, {"side": "left", "span": [0.2, 0.9]}],
            None, zone_id="blocked")
        with mock.patch.object(desk_zones, "MAX_ZONES", 1):
            self.assertEqual(edge_segments.migrate_painted_document(original), (original, False))

    def test_snap_position_and_limits(self):
        self.assertAlmostEqual(edge_segments.snap_position(0.33), round(1 / 3, 4))
        self.assertAlmostEqual(edge_segments.snap_position(0.67), round(2 / 3, 4))
        self.assertEqual(edge_segments.snap_position(0.48), 0.5)
        self.assertEqual(edge_segments.snap_position(0.483, free=True), 0.48)
        self.assertEqual(edge_segments.snap_position(0.01, low_bound=0.1, high_bound=0.9), 0.1)

        # Enforce minimum segment span on resize.
        doc = edge_segments.split_edge(desk_zones.empty(), HERE, "0", "right", 0.5)
        resized = edge_segments.resize_boundary(doc, HERE, "0", "right", 0, 0.01)
        segs = edge_segments.segments_for_edge(resized, HERE, "0", "right")
        self.assertEqual(segs[0]["span"], [0.0, edge_segments.MIN_SEGMENT_SPAN])

        # Enforce MAX_SEGMENTS cap.
        cur = desk_zones.empty()
        for _ in range(edge_segments.MAX_SEGMENTS - 1):
            cur = edge_segments.split_edge(cur, HERE, "0", "right")
        self.assertEqual(len(edge_segments.segments_for_edge(cur, HERE, "0", "right")),
                         edge_segments.MAX_SEGMENTS)
        with self.assertRaises(ValueError):
            edge_segments.split_edge(cur, HERE, "0", "right")

    def test_segments_preserve_corners_and_top_notch(self):
        doc = desk_zones.easy_set_corner(desk_zones.empty(), HERE, "0", "top_right", {"kind": "next"})
        doc = edge_segments.split_edge(doc, HERE, "0", "top", 0.3,
                                       notch_span=(0.45, 0.55), display_width_px=1512)
        self.assertTrue(desk_zones.validate(doc))
        self.assertEqual(desk_zones.easy_corner_job(doc, HERE, "0", "top_right")["job"], {"kind": "next"})
        segs = edge_segments.segments_for_edge(doc, HERE, "0", "top",
                                               notch_span=(0.45, 0.55), display_width_px=1512)
        self.assertEqual([s["span"] for s in segs], [[0.0, 0.3], [0.3, 1.0]])

    def test_segments_sync_to_peer_through_desk_registers(self):
        sender = _settings(same_ways=True)
        sender = crossing_state.set_advanced_edges(sender, True, platform="mac", now=105)["settings"]
        touching = edge_segments.touching_spans_for_edge(sender["layout"], HERE, "0", "right")
        out = crossing_state.split_edge_segment(sender, "0", "right", 0.4, touching=touching,
                                                platform="mac", now=110)
        self.assertTrue(out["accepted"])
        sender = out["settings"]
        out2 = crossing_state.set_edge_segment(sender, "0", "right", 1, None, touching=touching,
                                               platform="mac", now=111)
        sender = out2["settings"]

        receiver = _settings(same_ways=True)
        receiver["machine_id"] = PEER_B
        receiver["peers"] = [{"id": HERE, "name": "This Mac", "port": 24820, "side": "left",
                              "send": True, "allow_drive": True, "linked": True}]
        caps = {"settings", "profiles", profiles.ZONE_REGISTERS_CAPABILITY}
        data = settings_sync.message_data(False, 112, by=HERE)
        data["desk"] = profiles.desk_message(sender)
        wire = json.loads(json.dumps(settings_sync.for_capabilities(data, caps)))
        incoming = profiles.read_desk_state(wire, now=112, capabilities=caps)
        arrived = crossing_state.desk_arrived(receiver, incoming, source=HERE, platform="windows", now=112)
        self.assertTrue(arrived["accepted"])
        synced_doc = profiles.profile_zone_document(profiles._active_profile(arrived["settings"]))
        segs = edge_segments.segments_for_edge(synced_doc, HERE, "0", "right")
        self.assertEqual([s["span"] for s in segs], [[0.0, 0.4], [0.4, 1.0]])
        self.assertEqual([s["kind"] for s in segs], ["cross", "blocked"])


if __name__ == "__main__":
    unittest.main()
