import unittest
from types import SimpleNamespace

from core import crossing_designs as cd
from core import settings_sync
from core.tests.test_settings_sync import mac_raw, pc_config

ME = "AAAAAAAAAAAAAAAAAAAAAA"
PEER = "BBBBBBBBBBBBBBBBBBBBBA"
OTHER = "CCCCCCCCCCCCCCCCCCCCCA"
DEFAULT = {"glow_style": "glow", "glow_colour": "colourful", "effect_pace": 1.0, "effect_size_fraction": 0.045}


class ResolveTests(unittest.TestCase):
    def test_no_override_is_the_default_so_old_files_keep_their_look(self):
        self.assertEqual(cd.resolve(DEFAULT, {}, PEER, "edge:right"), DEFAULT)
        self.assertEqual(cd.resolve(DEFAULT, cd.migrated(None), PEER, "edge:right"), DEFAULT)

    def test_override_lays_over_the_default_for_that_peer_and_way_only(self):
        designs = {f"{PEER}:edge:right": {"glow_style": "two_portals"}}
        self.assertEqual(cd.resolve(DEFAULT, designs, PEER, "edge:right")["glow_style"], "two_portals")
        self.assertEqual(cd.resolve(DEFAULT, designs, PEER, "notch"), DEFAULT)
        self.assertEqual(cd.resolve(DEFAULT, designs, OTHER, "edge:right"), DEFAULT)

    def test_set_and_clear(self):
        designs = cd.with_override({}, PEER, "notch", {"glow_style": "beam", "frame_rate": "half"})
        self.assertEqual(designs, {f"{PEER}:notch": {"glow_style": "beam", "_revision": 1}})
        self.assertEqual(cd.resolve(DEFAULT, designs, PEER, "notch")["glow_style"], "beam")
        self.assertTrue(cd.overridden(designs, PEER, "notch"))
        deleted = {f"{PEER}:notch": {"_revision": 2, "_deleted": True}}
        for reset in (cd.without_override(designs, PEER, "notch"),
                      cd.with_override(designs, PEER, "notch", {})):
            self.assertEqual(reset, deleted)
            self.assertFalse(cd.overridden(reset, PEER, "notch"))
            self.assertEqual(cd.resolve(DEFAULT, reset, PEER, "notch"), DEFAULT)

    def test_clean_drops_invalid_values_and_keys(self):
        raw = {f"{PEER}:notch": {"glow_style": "not-a-style", "effect_pace": 1.5, "frame_rate": "half"},
               "no-way": {"glow_style": "beam"}, f"{PEER}:x": "oops"}
        self.assertEqual(cd.clean(raw), {f"{PEER}:notch": {"effect_pace": 1.5}})
        self.assertEqual(cd.clean(None), {})


class SeamTests(unittest.TestCase):
    def test_export_directs_own_departures_and_relays_held_seams(self):
        held = {f"{PEER}:edge:right": {"glow_style": "beam"},
                cd.directed_key(PEER, OTHER, "notch"): {"glow_style": "glow"}}
        sent = cd.export(held, ME)
        self.assertEqual(sent, {cd.directed_key(ME, PEER, "edge:right"): {"glow_style": "beam", "_revision": 0},
                                cd.directed_key(PEER, OTHER, "notch"): {"glow_style": "glow", "_revision": 0}})

    def test_merge_takes_other_machines_seams_but_never_replaces_own_departures(self):
        own = {f"{PEER}:edge:right": {"glow_style": "beam"}}
        incoming = {cd.directed_key(PEER, ME, "edge:left"): {"glow_style": "two_portals"},
                    cd.directed_key(ME, PEER, "edge:right"): {"glow_style": "glow"},
                    f"{PEER}:edge:right": {"glow_style": "glow"}}
        merged = cd.merge_incoming(own, incoming, ME)
        self.assertEqual(merged[f"{PEER}:edge:right"], {"glow_style": "beam"})
        self.assertEqual(merged[cd.directed_key(PEER, ME, "edge:left")], {"glow_style": "two_portals"})
        self.assertNotIn(cd.directed_key(ME, PEER, "edge:right"), merged)

    def test_merge_replaces_the_senders_stale_seams_when_it_sends_others(self):
        held = {cd.directed_key(PEER, ME, "edge:left"): {"glow_style": "beam"},
                cd.directed_key(PEER, ME, "notch"): {"glow_style": "glow"}}
        incoming = {cd.directed_key(PEER, ME, "notch"): {"glow_style": "two_portals"}}
        self.assertEqual(cd.merge_incoming(held, incoming, ME),
                         {cd.directed_key(PEER, ME, "notch"): {"glow_style": "two_portals"}})

    def test_merge_keeps_a_third_machines_seams_the_payload_does_not_carry(self):
        """A group of three: a sync from PEER, which has not yet merged OTHER's seam, must not
        drop OTHER's arrival override held here."""
        held = {cd.directed_key(OTHER, ME, "edge:top"): {"glow_style": "beam"},
                cd.directed_key(PEER, ME, "edge:left"): {"glow_style": "glow"}}
        incoming = {cd.directed_key(PEER, ME, "edge:left"): {"glow_style": "two_portals"}}
        merged = cd.merge_incoming(held, incoming, ME)
        self.assertEqual(merged[cd.directed_key(OTHER, ME, "edge:top")], {"glow_style": "beam"})
        self.assertEqual(merged[cd.directed_key(PEER, ME, "edge:left")], {"glow_style": "two_portals"})

    def test_a_received_dict_is_bounded_but_stored_designs_are_never_cut(self):
        many = {f"{PEER}:edge:{n}": {"glow_style": "beam"} for n in range(cd.MAX_OVERRIDES + 20)}
        self.assertEqual(len(cd.migrated(many)), len(many))
        self.assertEqual(len(cd.clean(many)), len(many))
        incoming = {cd.directed_key(PEER, ME, f"edge:{n}"): {"glow_style": "beam"} for n in range(cd.MAX_OVERRIDES + 20)}
        with self.assertLogs("core.crossing_designs", level="WARNING"):
            merged = cd.merge_incoming({}, incoming, ME)
        self.assertEqual(len(merged), cd.MAX_OVERRIDES)

    def test_the_cap_keeps_the_same_seams_whatever_order_they_arrive_in(self):
        keys = [cd.directed_key(PEER, ME, f"edge:{n}") for n in range(cd.MAX_OVERRIDES + 20)]
        forward = {key: {"glow_style": "beam"} for key in keys}
        backward = {key: {"glow_style": "beam"} for key in reversed(keys)}
        with self.assertLogs("core.crossing_designs", level="WARNING"):
            first = cd.merge_incoming({}, forward, ME)
        with self.assertLogs("core.crossing_designs", level="WARNING"):
            second = cd.merge_incoming({}, backward, ME)
        self.assertEqual(set(first), set(second))

    def test_stored_designs_beyond_the_old_cap_survive_a_round_trip_through_the_local_cleaner(self):
        held = {f"{peer}:edge:right": {"glow_style": "beam"} for peer in (f"{n:022d}" for n in range(70))}
        self.assertEqual(cd.clean(held), held)

    def test_arrival_plays_the_senders_seam(self):
        designs = {cd.directed_key(PEER, ME, "edge:left"): {"glow_style": "two_portals"}}
        self.assertEqual(cd.resolve_arrival(DEFAULT, designs, PEER, ME, "edge:left")["glow_style"], "two_portals")
        self.assertEqual(cd.resolve_arrival(DEFAULT, designs, PEER, ME, "notch"), DEFAULT)

    def test_arrival_ways_and_way_resolve_notch_corner_part_and_edge(self):
        self.assertEqual(cd.arrival_ways("left", 0.0), ("corner:top_right", "part:right:start", "edge:right"))
        self.assertEqual(cd.arrival_ways("left", 0.5), ("part:right:middle", "edge:right"))
        self.assertEqual(cd.arrival_ways("bottom", 0.99, notch=True),
                         ("notch", "corner:top_right", "part:top:end", "edge:top"))
        designs = {
            cd.directed_key(PEER, ME, "corner:top_right"): {"glow_style": "beam"},
            cd.directed_key(PEER, ME, "part:right:middle"): {"glow_style": "aperture"},
            cd.directed_key(PEER, ME, "edge:right"): {"glow_style": "glow"},
            cd.directed_key(PEER, ME, "notch"): {"glow_style": "two_portals"},
        }
        self.assertEqual(cd.arrival_way(designs, PEER, ME, "left", 0.01), "corner:top_right")
        self.assertEqual(cd.arrival_way(designs, PEER, ME, "left", 0.5), "part:right:middle")
        self.assertEqual(cd.arrival_way(designs, PEER, ME, "left", 0.85), "edge:right")
        self.assertEqual(cd.arrival_way(designs, PEER, ME, "bottom", 0.5, notch=True), "notch")
        self.assertEqual(
            cd.resolve_arrival(DEFAULT, designs, PEER, ME, cd.arrival_ways("left", 0.01))["glow_style"],
            "beam",
        )


class SyncTests(unittest.TestCase):
    def test_crossing_designs_is_a_shared_design_key(self):
        self.assertIn("crossing_designs", settings_sync.DESIGN_KEYS)
        self.assertTrue(settings_sync._valid("crossing_designs", {}, ()))
        self.assertFalse(settings_sync._valid("crossing_designs", [], ()))

    def test_pc_round_trip_between_two_machines(self):
        mine = pc_config(machine_id=ME, crossing_designs={f"{PEER}:edge:right": {"glow_style": "two_portals"}})
        theirs = pc_config(machine_id=PEER, crossing_designs={f"{ME}:edge:left": {"glow_style": "beam"}})
        settings_sync.apply_pc(theirs, {"crossing_designs": settings_sync.pc_values(mine)["crossing_designs"]})
        self.assertEqual(theirs.crossing_designs[f"{ME}:edge:left"], {"glow_style": "beam"})
        self.assertEqual(theirs.crossing_designs[cd.directed_key(ME, PEER, "edge:right")],
                         {"glow_style": "two_portals", "_revision": 0})
        settings_sync.apply_pc(mine, {"crossing_designs": settings_sync.pc_values(theirs)["crossing_designs"]})
        self.assertEqual(set(mine.crossing_designs), {f"{PEER}:edge:right", cd.directed_key(PEER, ME, "edge:left")})

    def test_mac_adapter_reads_and_writes_the_crossing_section(self):
        raw = mac_raw(crossing_designs={f"{PEER}:notch": {"glow_style": "beam"}})
        raw["machine_id"] = ME
        values = settings_sync.mac_values(raw)
        self.assertEqual(values["crossing_designs"],
                         {cd.directed_key(ME, PEER, "notch"): {"glow_style": "beam", "_revision": 0}})
        applied = settings_sync.apply_mac(raw, {"crossing_designs": {cd.directed_key(PEER, ME, "edge:left"): {"glow_style": "glow"}}})
        self.assertEqual(set(applied["crossing"]["crossing_designs"]), {f"{PEER}:notch", cd.directed_key(PEER, ME, "edge:left")})

    def test_message_carries_it_with_the_design_group_only(self):
        values = {"glow_style": "glow", "crossing_designs": {cd.directed_key(ME, PEER, "notch"): {"glow_style": "beam"}}}
        with_design = settings_sync.message_data(True, 5, values, by=ME, groups=["design"])
        self.assertIn("crossing_designs", with_design["design"])
        without = settings_sync.message_data(True, 5, values, by=ME, groups=["crossing"])
        self.assertNotIn("crossing_designs", without["design"])


if __name__ == "__main__":
    unittest.main()
