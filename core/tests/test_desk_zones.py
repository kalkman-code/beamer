import unittest
from unittest.mock import patch

from core import desk_zones, virtual_desktops


def shell_window():
    return dict(platform="mac", app="com.apple.Terminal", pid=42, started="123",
                window="7", session="synthetic-session", title="Work shell")


class DeskZoneTests(unittest.TestCase):
    def test_corner_paint_trims_only_touching_endpoints_and_replaces_its_action(self):
        document = desk_zones.paint(desk_zones.empty(), "mac", "0", [
            {"side": "top", "span": [.2, 1]}, {"side": "right", "span": [0, .6]},
            {"side": "bottom", "span": [.1, .9]}], {"kind": "wrap"}, zone_id="perimeter")
        for ident, job in (("corner-on", {"kind": "next"}), ("corner-held", None)):
            document = desk_zones.paint_corner(document, "mac", "0", "top_right", job, zone_id=ident)
            self.assertTrue(desk_zones.validate(document))
            self.assertEqual(next(zone for zone in document['zones'] if zone.get('corner') == 'top_right')['job'], job)
            self.assertEqual(next(zone for zone in document['zones'] if zone['id'] == 'perimeter')['path'], [
                {"side": "top", "span": [.2, .9999]}, {"side": "right", "span": [.0001, .6]},
                {"side": "bottom", "span": [.1, .9]}])

    def test_shell_job_survives_paint_reload_and_compiles_every_path_piece(self):
        import json
        target = shell_window()
        document = desk_zones.paint(desk_zones.empty(), "mac", "screen", [
            {"side": "left", "span": [0.2, 0.8]},
            {"side": "top", "span": [0.3, 0.7]},
        ], {"kind": "shell", "shell": target}, zone_id="terminal")
        reloaded = desk_zones.normalise(json.loads(json.dumps(document)))
        self.assertEqual(reloaded, document)
        self.assertTrue(desk_zones.validate(reloaded))
        compiled = desk_zones.compile_runtime(reloaded, "mac")
        self.assertEqual(compiled, {"zones": [], "actions": [
            dict(id="terminal-piece-1", display="screen", action="shell", enabled=True,
                 shape="edge", edge="left", span=[0.2, 0.8], shell=target),
            dict(id="terminal-piece-2", display="screen", action="shell", enabled=True,
                 shape="edge", edge="top", span=[0.3, 0.7], shell=target),
        ]})
        self.assertEqual(virtual_desktops.normalise(compiled)["actions"], compiled["actions"])
        compiled["actions"][0]["shell"]["window"] = "changed"
        self.assertEqual(document["zones"][0]["job"]["shell"]["window"], "7")

    def test_shell_job_rejects_commands_remote_scope_and_incomplete_identity(self):
        target = shell_window()
        jobs = [
            {"kind": "shell"}, {"kind": "shell", "shell": "pwd"},
            {"kind": "shell", "shell": {**target, "command": "pwd"}},
            {"kind": "shell", "shell": {key: value for key, value in target.items() if key != "session"}},
        ] + [{"kind": "shell", "shell": target, key: value} for key, value in (
            ("command", "pwd"), ("argv", ["sh", "-c", "pwd"]),
            ("peer", "AgICAgICAgICAgICAgICAg"), ("continuation", "peer"), ("push_count", 1))]
        for job in jobs:
            with self.subTest(job=job):
                with self.assertRaises(ValueError):
                    desk_zones.paint(desk_zones.empty(), "mac", "screen", [
                        {"side": "left", "span": [0.2, 0.8]}], job, zone_id="terminal")

    def test_shell_corner_migrates_and_compiles_without_becoming_a_peer_route(self):
        target = shell_window()
        row = dict(id="terminal", display="screen", action="shell", enabled=True,
                   shape="corner", corner="bottom_left", edge="left", shell=target)
        document = desk_zones.migrate("mac", [], {"actions": [row]})
        self.assertEqual(document["zones"], [dict(
            id="terminal", computer="mac", display="screen", shape="corner",
            corner="bottom_left", edge="left", path=[], job={"kind": "shell", "shell": target})])
        self.assertEqual(desk_zones.compile_runtime(document, "mac"), {"zones": [], "actions": [row]})
        self.assertEqual(desk_zones.compile_runtime(document, "pc"), {"zones": [], "actions": []})

    def test_shell_edge_migration_and_shortcut_mode_keep_the_saved_identity(self):
        target = shell_window()
        row = dict(id="terminal", display="screen", action="shell", enabled=True,
                   shape="edge", edge="left", span=[0.2, 0.8], shell=target)
        document = desk_zones.migrate("mac", [], {"actions": [row]})
        self.assertEqual(len(document["zones"]), 1)
        with patch("core.profiles.crossing_mode", return_value="shortcut"):
            runtime_document = desk_zones.runtime_document(document, {"crossing_desk": {"on": {"value": True}}})
        self.assertEqual(desk_zones.compile_runtime(runtime_document, "mac"), {"zones": [], "actions": [row]})

    def test_notch_stays_limited_to_crossings_and_blocking(self):
        with self.assertRaises(ValueError):
            desk_zones.set_notch(desk_zones.empty(), "mac", "screen",
                                 {"kind": "shell", "shell": shell_window()})
    def test_reset_display_removes_exact_and_wildcard_zones_and_notches(self):
        wildcard = {"id": "all", "computer": "mac", "display": None,
                    "path": [{"side": "left", "span": [0.1, 0.9]}], "job": {"kind": "wrap"}}
        exact = {"id": "exact", "computer": "mac", "display": "0",
                 "path": [{"side": "top", "span": [0.2, 0.6]}], "job": {"kind": "next"}}
        foreign = {**exact, "id": "foreign", "computer": "pc"}
        document = {"version": 1, "zones": [wildcard, exact, foreign], "notches": [
            {"computer": "mac", "display": None, "job": {"kind": "cross", "target": "pc"}},
            {"computer": "mac", "display": "0", "job": {"kind": "blocked"}},
            {"computer": "pc", "display": None, "job": None}]}
        out = desk_zones.reset_display(document, "mac", "0", ["0", "1", "2"])
        self.assertTrue(desk_zones.validate(out))
        self.assertIn(foreign, out["zones"])
        local = [row for row in out["zones"] if row["computer"] == "mac"]
        self.assertEqual({row["display"] for row in local}, {"1", "2"})
        self.assertTrue(all(row["job"] == wildcard["job"] and row["path"] == wildcard["path"]
                            for row in local))
        self.assertEqual(out["notches"], [{"computer": "pc", "display": None, "job": None},
            {"computer": "mac", "display": "1", "job": {"kind": "cross", "target": "pc"}},
            {"computer": "mac", "display": "2", "job": {"kind": "cross", "target": "pc"}}])
        self.assertEqual(desk_zones.compile_runtime(out, "mac")["zones"], [
            {"peer": "pc", "kind": "notch", "display": "1"},
            {"peer": "pc", "kind": "notch", "display": "2"}])

    def test_reset_display_keeps_specific_overrides_and_unique_valid_ids(self):
        wildcard_id = "w" * 128
        document = {"version": 1, "zones": [
            {"id": wildcard_id, "computer": "mac", "display": None,
             "path": [{"side": "left", "span": [0.0, 1.0]}], "job": {"kind": "wrap"}},
            {"id": "specific", "computer": "mac", "display": "1",
             "path": [{"side": "left", "span": [0.3, 0.6]}], "job": None},
            {"id": "corner", "computer": "mac", "display": "1", "shape": "corner",
             "corner": "top_left", "edge": "top", "path": [], "job": {"kind": "next"}},
        ], "notches": [
            {"computer": "mac", "display": None, "job": {"kind": "cross", "target": "pc"}},
            {"computer": "mac", "display": "1", "job": None}]}
        out = desk_zones.reset_display(document, "mac", "0", ["0", "1", "2", "2"])
        self.assertTrue(desk_zones.validate(out))
        self.assertIn(document["zones"][1], out["zones"])
        self.assertIn(document["zones"][2], out["zones"])
        materialised = [row for row in out["zones"] if row["job"] == {"kind": "wrap"}]
        on_one = next(row for row in materialised if row["display"] == "1")
        self.assertGreater(on_one["path"][0]["span"][0], 0)
        self.assertEqual(on_one["path"][0]["span"][1], .3)
        self.assertEqual(on_one["path"][1]["span"], [.6, 1.0])
        identities = [row["id"] for row in out["zones"]]
        self.assertEqual(len(identities), len(set(identities)))
        self.assertTrue(all(len(identity) <= 128 for identity in identities))
        self.assertIn({"computer": "mac", "display": "1", "job": None}, out["notches"])
        self.assertEqual(sum(row["display"] == "1" for row in out["notches"]), 1)
        self.assertEqual(desk_zones.reset_display(out, "mac", "0", ["0", "1", "2"]), out)

    def test_reset_only_display_removes_all_wildcard_intent_without_affecting_other_computers(self):
        document = {"version": 1, "zones": [{"id": "all", "computer": "mac", "display": None,
            "path": [{"side": "left", "span": [0.1, .9]}], "job": {"kind": "wrap"}}],
            "notches": [{"computer": "mac", "display": None, "job": None}]}
        self.assertEqual(desk_zones.reset_display(document, "mac", "0", ["0"]), desk_zones.empty())

    def test_reset_preserves_exact_boundaries_and_avoids_existing_materialised_id(self):
        document = {"version": 1, "zones": [
            {"id": "all", "computer": "mac", "display": None,
             "path": [{"side": "left", "span": [.1, .9]}], "job": {"kind": "wrap"}},
            {"id": "all-reset-1", "computer": "mac", "display": "1",
             "path": [{"side": "left", "span": [.30001, .60001]}], "job": None},
        ], "notches": []}
        out = desk_zones.reset_display(document, "mac", "0", ["0", "1"])
        self.assertTrue(desk_zones.validate(out))
        copied = next(row for row in out["zones"] if row["job"] == {"kind": "wrap"})
        self.assertEqual(copied["id"], "all-reset-2")
        self.assertEqual(copied["path"], [{"side": "left", "span": [.1, .30001]},
                                        {"side": "left", "span": [.60001, .9]}])

    def test_unshared_shortcut_profile_keeps_crossing_document(self):
        document = {"version": 1, "zones": [{"id": "cross", "computer": "mac", "display": "0",
            "path": [{"side": "right", "span": [0.1, 0.4]}],
            "job": {"kind": "cross", "target": "pc"}}], "notches": []}
        with patch("core.profiles.crossing_mode", return_value="shortcut"):
            self.assertEqual(desk_zones.runtime_document(document, {"crossing_desk": {}}), document)

    def test_local_wrap_preserves_occupied_spans_and_notch_clearance(self):
        document = desk_zones.paint(desk_zones.empty(), "mac", "0",
            [{"side": "top", "span": [0.1, 0.3]}], None, zone_id="hold")
        updated = desk_zones.local_wrap_document(document, "mac", "0", "vertical", True,
            zone_id="wrap", notch_span=[0.45, 0.55], display_width_px=1000)

        self.assertTrue(desk_zones.validate(updated))
        self.assertEqual(next(zone for zone in updated["zones"] if zone["id"] == "hold"),
                         document["zones"][0])
        top_spans = [piece["span"] for zone in updated["zones"] if zone["job"] == {"kind": "wrap"}
                     for piece in zone["path"] if piece["side"] == "top"]
        self.assertEqual(top_spans, [[0.0, 0.1], [0.3, 0.446], [0.554, 1.0]])
        disabled = desk_zones.local_wrap_document(updated, "mac", "0", "vertical", False,
                                                  zone_id="wrap")
        self.assertEqual(disabled, document)

    def test_paint_trims_overlapping_paths_and_keeps_jobs_and_other_displays(self):
        held = desk_zones.normalise({"zones": [
            {"id": "old", "computer": "mac", "display": "0", "path": [
                {"side": "top", "span": [0.1, 0.9]}], "job": {"kind": "wrap"}},
            {"id": "other", "computer": "mac", "display": "1", "path": [
                {"side": "top", "span": [0.1, 0.9]}], "job": {"kind": "next"}},
        ]})

        out = desk_zones.paint(held, "mac", "0", [
            {"side": "top", "span": [0.4, 0.6]}], {"kind": "cross", "target": "pc"}, zone_id="new")

        zones = {row["id"]: row for row in out["zones"]}
        self.assertEqual(zones["old"]["path"], [
            {"side": "top", "span": [0.1, 0.4]}, {"side": "top", "span": [0.6, 0.9]}])
        self.assertEqual(zones["old"]["job"], {"kind": "wrap"})
        self.assertEqual(zones["other"]["path"][0]["span"], [0.1, 0.9])
        self.assertEqual(zones["new"]["job"], {"kind": "cross", "target": "pc"})

    def test_local_wrap_keeps_corner_jobs_and_skips_a_notch_only_free_span(self):
        corner = {"id": "corner", "computer": "mac", "display": "0", "shape": "corner",
                  "corner": "top_left", "edge": "left", "path": [],
                  "job": {"kind": "desktop", "number": 2}}
        document = {"version": 1, "zones": [corner], "notches": []}
        wrapped = desk_zones.local_wrap_document(document, "mac", "0", "horizontal", True,
                                                 zone_id="wrap")
        self.assertIn(corner, wrapped["zones"])
        self.assertTrue(desk_zones.validate(wrapped))

        document = desk_zones.empty()
        for index, span in enumerate(([0.0, 0.4], [0.6, 1.0])):
            document = desk_zones.paint(document, "mac", "0", [{"side": "top", "span": span}],
                                        None, zone_id=f"hold-{index}")
        wrapped = desk_zones.local_wrap_document(document, "mac", "0", "vertical", True,
            zone_id="wrap", notch_span=[0.4, 0.6], display_width_px=1000)
        self.assertTrue(desk_zones.validate(wrapped))
        self.assertEqual([zone for zone in wrapped["zones"] if zone["job"] is None], document["zones"])
        self.assertFalse(any(piece["side"] == "top" for zone in wrapped["zones"]
                             if zone["job"] == {"kind": "wrap"} for piece in zone["path"]))

    def test_notch_cuts_top_stroke_with_four_pixel_clearance_and_keeps_one_zone(self):
        out = desk_zones.paint(desk_zones.empty(), "mac", "0", [
            {"side": "top", "span": [0.0, 1.0]}], None, zone_id="hold",
            notch_span=[0.45, 0.55], display_width_px=1000)

        self.assertEqual(out["zones"][0]["path"], [
            {"side": "top", "span": [0.0, 0.446]},
            {"side": "top", "span": [0.554, 1.0]},
        ])
        self.assertIsNone(out["zones"][0]["job"])

    def test_notch_marker_is_separate_from_painted_geometry(self):
        out = desk_zones.set_notch({"version": 1, "zones": [{
            "id": "top", "computer": "mac", "display": "0", "path": [
                {"side": "top", "span": [0.0, 0.4]}], "job": None,
        }], "notches": []}, "mac", "0", {"kind": "cross", "target": "pc"})

        self.assertTrue(desk_zones.validate(out))
        self.assertEqual(len(out["zones"]), 1)
        self.assertEqual(out["notches"], [{"computer": "mac", "display": "0",
                                          "job": {"kind": "cross", "target": "pc"}}])
        blocked = desk_zones.set_notch(out, "mac", "0", {"kind": "blocked"})
        self.assertEqual(blocked["notches"][0]["job"], {"kind": "blocked"})

    def test_validation_rejects_overlap_bad_jobs_and_malformed_notches(self):
        bad = {"zones": [
            {"id": "a", "computer": "mac", "display": "0", "path": [
                {"side": "top", "span": [0.1, 0.7]}], "job": {"kind": "wrap"}},
            {"id": "b", "computer": "mac", "display": "0", "path": [
                {"side": "top", "span": [0.6, 0.8]}], "job": {"kind": "next"}},
            {"id": "c", "computer": "mac", "display": "0", "path": [
                {"side": "left", "span": [0.1, 0.8]}], "job": {"kind": "cross", "target": ""}},
        ], "notches": [{"computer": "mac", "display": "0", "job": {"kind": "wrap"}}]}

        checked = desk_zones.normalise(bad)
        self.assertFalse(desk_zones.validate(bad))
        self.assertEqual([zone["id"] for zone in checked["zones"]], ["a"])
        self.assertEqual(checked["notches"], [])

    def test_bottom_corner_claims_the_matching_endpoint(self):
        left = {"id": "corner", "computer": "mac", "display": "0", "shape": "corner",
                "corner": "bottom_left", "edge": "left", "path": [], "job": None}
        self.assertTrue(desk_zones._conflicts(left, {"computer": "mac", "display": "0", "path": [
            {"side": "bottom", "span": [0.0, 0.1]}]}))
        self.assertFalse(desk_zones._conflicts(left, {"computer": "mac", "display": "0", "path": [
            {"side": "bottom", "span": [0.9, 1.0]}]}))
        right = dict(left, corner="bottom_right", edge="right")
        self.assertTrue(desk_zones._conflicts(right, {"computer": "mac", "display": "0", "path": [
            {"side": "bottom", "span": [0.9, 1.0]}]}))
        self.assertFalse(desk_zones._conflicts(right, {"computer": "mac", "display": "0", "path": [
            {"side": "bottom", "span": [0.0, 0.1]}]}))

    def test_painted_jobs_mask_automatic_crossings_and_explicit_notches_override_legacy(self):
        document = {"version": 1, "zones": [
            {"id": "hold", "computer": "mac", "display": "0",
             "path": [{"side": "right", "span": [0.4, 0.6]}], "job": None},
            {"id": "local", "computer": "mac", "display": "0",
             "path": [{"side": "right", "span": [0.7, 0.8]}], "job": {"kind": "wrap"}},
        ],
            "notches": [{"computer": "mac", "display": "0", "job": None}]}
        automatic = [
            {"peer": "pc", "kind": "edge", "side": "right", "display": "0",
             "contact_span": [0.0, 1.0]},
            {"peer": "pc", "kind": "notch", "display": "0"},
            {"peer": "pc", "kind": "notch", "display": "1"},
        ]

        out = desk_zones.mask_automatic_zones(automatic, document, "mac")

        self.assertEqual(out, [
            {"peer": "pc", "kind": "edge", "side": "right", "display": "0",
             "contact_span": [0.0, 0.4]},
            {"peer": "pc", "kind": "edge", "side": "right", "display": "0",
             "contact_span": [0.6, 0.7]},
            {"peer": "pc", "kind": "edge", "side": "right", "display": "0",
             "contact_span": [0.8, 1.0]},
            {"peer": "pc", "kind": "notch", "display": "1"},
        ])

    def test_migrated_draw_keeps_partial_coverage_when_masking_legacy_parts(self):
        document = desk_zones.migrate("mac", [{"id": "pc", "drawn": {"display": "0", "path": [
            {"side": "right", "span": [0.1, 0.2]}]}}], {})

        self.assertEqual(desk_zones.compile_runtime(document, "mac")["zones"], [{
            "peer": "pc", "kind": "edge", "drawn": True, "side": "right",
            "contact_span": [0.1, 0.2], "display": "0"}])

        out = desk_zones.mask_automatic_zones([{"peer": "old", "kind": "part", "side": "right",
            "display": "0", "parts": ["start"]}], document, "mac")

        self.assertEqual(out, [
            {"peer": "old", "kind": "part", "side": "right", "display": "0",
             "parts": ["start"], "contact_span": [0.0, 0.1]},
            {"peer": "old", "kind": "part", "side": "right", "display": "0",
             "parts": ["start"], "contact_span": [0.2, 0.3333333333333333]},
        ])

    def test_path_claim_masks_corner_route_using_corner_conflict_rule(self):
        document = {"version": 1, "zones": [{"id": "draw", "computer": "mac", "display": "0",
            "path": [{"side": "bottom", "span": [0.0, 0.1]}],
            "job": {"kind": "cross", "target": "pc"}}], "notches": []}

        out = desk_zones.mask_automatic_zones([{"peer": "old", "kind": "corner", "corner": "bottom_left",
            "edge": "left", "display": "0"}], document, "mac")

        self.assertEqual(out, [])

    def test_migration_preserves_remote_desktop_action_metadata(self):
        peer = "AgICAgICAgICAgICAgICAg"
        actions = {"actions": [
            {"id": "remote-next", "display": "0", "action": "next", "shape": "edge",
             "edge": "right", "span": [0.1, 0.4], "enabled": True,
             "continuation": peer, "push_count": 3},
            {"id": "remote-desktop", "display": "0", "action": "desktop", "desktop": 2,
             "shape": "edge", "edge": "left", "span": [0.6, 0.9], "enabled": True,
             "peer": peer},
        ]}

        migrated = desk_zones.migrate("mac", [], actions)
        compiled = desk_zones.compile_runtime(migrated, "mac")

        next_action = next(action for action in compiled["actions"] if action["id"] == "remote-next")
        desktop_action = next(action for action in compiled["actions"] if action["id"] == "remote-desktop")
        self.assertEqual(next_action["continuation"], peer)
        self.assertEqual(next_action["push_count"], 3)
        self.assertEqual(desktop_action["peer"], peer)

    def test_partial_paint_splits_legacy_part_and_keeps_parts_on_each_span(self):
        document = {"version": 1, "zones": [{"id": "draw", "computer": "mac", "display": "0",
            "path": [{"side": "right", "span": [0.1, 0.2]}],
            "job": {"kind": "cross", "target": "pc"}}], "notches": []}

        out = desk_zones.mask_automatic_zones([{"peer": "old", "kind": "part", "side": "right",
            "display": "0", "parts": ["start"]}], document, "mac")

        self.assertEqual(out, [
            {"peer": "old", "kind": "part", "side": "right", "display": "0",
             "parts": ["start"], "contact_span": [0.0, 0.1]},
            {"peer": "old", "kind": "part", "side": "right", "display": "0",
             "parts": ["start"], "contact_span": [0.2, 0.3333333333333333]},
        ])

    def test_path_claim_masks_corner_route_using_corner_conflict_rule(self):
        document = {"version": 1, "zones": [{"id": "draw", "computer": "mac", "display": "0",
            "path": [{"side": "bottom", "span": [0.0, 0.1]}],
            "job": {"kind": "cross", "target": "pc"}}], "notches": []}

        out = desk_zones.mask_automatic_zones([{"peer": "old", "kind": "corner", "corner": "bottom_left",
            "edge": "left", "display": "0"}], document, "mac")

        self.assertEqual(out, [])

    def test_migration_preserves_remote_desktop_action_metadata(self):
        peer = "AgICAgICAgICAgICAgICAg"
        actions = {"actions": [
            {"id": "remote-next", "display": "0", "action": "next", "shape": "edge",
             "edge": "right", "span": [0.1, 0.4], "enabled": True,
             "continuation": peer, "push_count": 3},
            {"id": "remote-desktop", "display": "0", "action": "desktop", "desktop": 2,
             "shape": "edge", "edge": "left", "span": [0.6, 0.9], "enabled": True,
             "peer": peer},
        ]}

        migrated = desk_zones.migrate("mac", [], actions)
        compiled = desk_zones.compile_runtime(migrated, "mac")

        next_action = next(action for action in compiled["actions"] if action["id"] == "remote-next")
        desktop_action = next(action for action in compiled["actions"] if action["id"] == "remote-desktop")
        self.assertEqual(next_action["continuation"], peer)
        self.assertEqual(next_action["push_count"], 3)
        self.assertEqual(desktop_action["peer"], peer)

    def test_migration_moves_crossings_and_enabled_edge_actions_and_keeps_notch_separate(self):
        legacy_peers = [{"id": "pc", "drawn": {"display": "2", "path": [
            {"side": "right", "span": [0.2, 1.0]}]}}]
        actions = {"actions": [
            {"id": "wrap-id", "display": "2", "action": "wrap", "shape": "edge",
             "edge": "left", "span": [0.0, 0.5], "enabled": True},
            {"id": "escape-id", "display": "2", "action": "escape", "shape": "edge",
             "edge": "top", "enabled": True},
            {"id": "disabled-id", "display": "2", "action": "next", "shape": "edge",
             "edge": "bottom", "enabled": False},
        ]}

        out = desk_zones.migrate("mac", legacy_peers, actions, notch_target="pc")

        self.assertEqual(out["zones"], [
            {"id": "legacy-cross-pc", "computer": "mac", "display": "2",
             "path": [{"side": "right", "span": [0.2, 1.0]}],
             "job": {"kind": "cross", "target": "pc"}},
            {"id": "wrap-id", "computer": "mac", "display": "2",
             "path": [{"side": "left", "span": [0.0, 0.5]}], "job": {"kind": "wrap"}},
        ])
        self.assertEqual(out["notches"], [{"computer": "mac", "display": "0",
                                           "job": {"kind": "cross", "target": "pc"}}])

    def test_migration_preserves_legacy_unkeyed_display(self):
        out = desk_zones.migrate("mac", [{"id": "pc", "drawn": {
            "display": None, "path": [{"side": "left", "span": [0.2, 0.8]}]}}], {})

        self.assertIsNone(out["zones"][0]["display"])

    def test_corner_actions_keep_corner_geometry_and_desktop_job(self):
        out = desk_zones.migrate("pc", [], {"actions": [
            {"id": "desktop-id", "display": "D1", "action": "desktop", "desktop": 3,
             "shape": "corner", "edge": "top", "corner": "top_left", "enabled": True},
        ]})

        self.assertEqual(out["zones"], [{
            "id": "desktop-id", "computer": "pc", "display": "D1", "shape": "corner",
            "corner": "top_left", "edge": "top", "path": [], "job": {"kind": "desktop", "number": 3},
        }])

    def test_shortcut_only_runtime_disables_crossings_but_keeps_local_jobs(self):
        document = {"version": 1, "zones": [
            {"id": "cross", "computer": "mac", "display": "0", "path": [
                {"side": "right", "span": [0.1, 0.4]}], "job": {"kind": "cross", "target": "pc"}},
            {"id": "wrap", "computer": "mac", "display": "0", "path": [
                {"side": "left", "span": [0.1, 0.4]}], "job": {"kind": "wrap"}},
            {"id": "desktop", "computer": "mac", "display": "0", "path": [
                {"side": "bottom", "span": [0.1, 0.4]}], "job": {"kind": "desktop", "number": 2}},
            {"id": "hold", "computer": "mac", "display": "0", "path": [
                {"side": "top", "span": [0.1, 0.4]}], "job": None},
        ], "notches": []}

        with patch("core.profiles.crossing_mode", create=True, return_value="shortcut"):
            out = desk_zones.runtime_document(document, {"crossing_desk": {"on": {"value": True}}})

        self.assertEqual([zone["id"] for zone in out["zones"]], ["wrap", "desktop", "hold"])
        self.assertTrue(desk_zones.validate(out))

    def test_compile_runtime_targets_crossing_displays_and_preserves_local_wrap_and_desktop_jobs(self):
        document = {"version": 1, "zones": [
            {"id": "crossing", "computer": "mac", "display": "left", "path": [
                {"side": "right", "span": [0.2, 0.8]}, {"side": "top", "span": [0.4, 0.6]}],
             "job": {"kind": "cross", "target": "pc"}},
            {"id": "wrap", "computer": "mac", "display": "left", "path": [
                {"side": "left", "span": [0.1, 0.4]}], "job": {"kind": "wrap"}},
            {"id": "desktop", "computer": "mac", "display": "left", "shape": "corner",
             "corner": "top_left", "edge": "top", "path": [], "job": {"kind": "desktop", "number": 3}},
            {"id": "corner-cross", "computer": "mac", "display": "left", "shape": "corner",
             "corner": "top_right", "edge": "right", "path": [], "job": {"kind": "cross", "target": "pc"}},
            {"id": "foreign", "computer": "pc", "display": "right", "path": [
                {"side": "left", "span": [0.0, 1.0]}], "job": {"kind": "cross", "target": "mac"}},
        ], "notches": [{"computer": "mac", "display": "left", "job": {"kind": "cross", "target": "pc"}}]}

        compiled = desk_zones.compile_runtime(document, "mac", display_targets={
            ("pc", "left", "right"): "right-monitor",
        })

        self.assertEqual(compiled["zones"], [
            {"peer": "pc", "kind": "edge", "drawn": True, "side": "right", "contact_span": [0.2, 0.8],
             "display": "left", "target_display": "right-monitor", "target_side": "left"},
            {"peer": "pc", "kind": "edge", "drawn": True, "side": "top", "contact_span": [0.4, 0.6],
             "display": "left"},
            {"peer": "pc", "kind": "corner", "corner": "top_right", "edge": "right",
             "display": "left", "target_display": "right-monitor", "target_side": "left"},
            {"peer": "pc", "kind": "notch", "display": "left"},
        ])
        self.assertEqual(compiled["actions"], [
            {"id": "wrap", "display": "left", "action": "wrap", "shape": "edge", "enabled": True,
             "edge": "left", "span": [0.1, 0.4]},
            {"id": "desktop", "display": "left", "action": "desktop", "shape": "corner", "enabled": True,
             "edge": "top", "corner": "top_left", "desktop": 3},
        ])
        self.assertEqual(virtual_desktops.normalise({"actions": compiled["actions"]})["actions"],
                         compiled["actions"])

    def test_compile_runtime_filters_unavailable_crossing_targets(self):
        document = {"version": 1, "zones": [{"id": "join", "computer": "mac", "display": "0",
            "path": [{"side": "right", "span": [0.1, 0.5]}],
            "job": {"kind": "cross", "target": "pc"}}],
            "notches": [{"computer": "mac", "display": "0",
                         "job": {"kind": "cross", "target": "pc"}}]}
        self.assertEqual(desk_zones.compile_runtime(document, "mac", unavailable_targets={"pc"}),
                         {"zones": [], "actions": []})

    def test_holding_every_third_and_corner_leaves_no_crossing_on_that_edge(self):
        # Right 0-0% and 100-100% stay Cross On after Keep pointer here.
        document, third = desk_zones.empty(), 1 / 3
        for index in range(3):
            document = desk_zones.paint(document, "mac", "0",
                [{"side": "right", "span": [index * third, (index + 1) * third]}], None,
                zone_id=f"hold-{index}")
        for corner in ("top_right", "bottom_right"):
            document = desk_zones.paint_corner(document, "mac", "0", corner, None, zone_id=corner)
        automatic = [{"peer": "pc", "kind": "edge", "side": "right", "display": "0"},
                     {"peer": "pc", "kind": "part", "side": "right", "display": "0",
                      "parts": ["start", "middle", "end"]}]

        self.assertEqual(desk_zones.mask_automatic_zones(automatic, document, "mac"), [])

    def test_a_rounded_third_boundary_leaves_no_crossing_sliver(self):
        # The 33-33% leftover: a keyboard-nudged hold stops a hair short of the next hold's third.
        document = desk_zones.paint(desk_zones.empty(), "mac", "0",
            [{"side": "right", "span": [0.0, 0.3332]}], None, zone_id="hold-top")
        document = desk_zones.paint(document, "mac", "0",
            [{"side": "right", "span": [1 / 3, 1.0]}], None, zone_id="hold-rest")

        self.assertEqual(desk_zones.mask_automatic_zones(
            [{"peer": "pc", "kind": "edge", "side": "right", "display": "0"}], document, "mac"), [])

    def test_saved_slivers_are_dropped_on_read_and_never_compile(self):
        document = {"version": 1, "notches": [], "zones": [
            {"id": "old-cross", "computer": "mac", "display": "0",
             "path": [{"side": "right", "span": [0.0, 0.0001]},
                      {"side": "right", "span": [0.3333, 0.333333]},
                      {"side": "right", "span": [0.9999, 1.0]}],
             "job": {"kind": "cross", "target": "pc"}},
            {"id": "kept", "computer": "mac", "display": "0",
             "path": [{"side": "left", "span": [0.0, 0.0001]}, {"side": "left", "span": [0.2, 0.4]}],
             "job": {"kind": "cross", "target": "pc"}}]}

        self.assertEqual(desk_zones.normalise(document)["zones"], [
            {"id": "kept", "computer": "mac", "display": "0",
             "path": [{"side": "left", "span": [0.2, 0.4]}], "job": {"kind": "cross", "target": "pc"}}])
        self.assertEqual([zone["contact_span"] for zone in
                          desk_zones.compile_runtime(document, "mac")["zones"]], [[0.2, 0.4]])


if __name__ == "__main__":
    unittest.main()
