"""Per-seam edits and removals survive relay, reconnect and settings persistence."""

import json
import unittest

from core import crossing_designs as cd, peerlist, settings_sync
from core.tests.test_settings_sync import mac_raw, pc_config


ME = "AAAAAAAAAAAAAAAAAAAAAA"
PEER = "BBBBBBBBBBBBBBBBBBBBBA"
OTHER = "CCCCCCCCCCCCCCCCCCCCCA"
DEFAULT = {"glow_style": "glow", "glow_colour": "colourful"}


class SeamVersionTests(unittest.TestCase):
    def test_last_reset_survives_relay_and_older_reconnect(self):
        original = cd.with_override({}, PEER, "edge:right", {"glow_style": "beam"})
        old_message = cd.export(original, ME)
        receiver = cd.merge_incoming({}, old_message, PEER)
        reset = cd.without_override(original, PEER, "edge:right")
        receiver = cd.merge_incoming(receiver, cd.export(reset, ME), PEER)
        third = cd.merge_incoming({}, cd.export(receiver, PEER), OTHER)
        third = cd.merge_incoming(third, old_message, OTHER)
        self.assertEqual(cd.resolve_arrival(DEFAULT, third, ME, PEER, "edge:right"), DEFAULT)
        self.assertEqual(third, cd.merge_incoming(third, old_message, OTHER))
        self.assertFalse(cd.overridden(reset, PEER, "edge:right"))

    def test_independent_seams_are_not_deleted_by_a_partial_relay(self):
        first = cd.with_override({}, PEER, "edge:right", {"glow_style": "beam"})
        both = cd.with_override(first, PEER, "notch", {"glow_style": "two_portals"})
        receiver = cd.merge_incoming({}, cd.export(both, ME), PEER)
        receiver = cd.merge_incoming(receiver, cd.export(first, ME), PEER)
        self.assertEqual(cd.resolve_arrival(DEFAULT, receiver, ME, PEER, "notch")["glow_style"], "two_portals")

    def test_legacy_relay_cannot_resurrect_a_versioned_reset(self):
        key = cd.directed_key(ME, PEER, "notch")
        held = cd.merge_incoming({}, cd.export(cd.without_override(
            cd.with_override({}, PEER, "notch", {"glow_style": "beam"}), PEER, "notch"), ME), PEER)
        merged = cd.merge_incoming(held, {key: {"glow_style": "beam"}}, PEER)
        self.assertEqual(cd.resolve_arrival(DEFAULT, merged, ME, PEER, "notch"), DEFAULT)

    def test_recustomising_a_reset_creates_a_later_version(self):
        first = cd.with_override({}, PEER, "notch", {"glow_style": "beam"})
        reset = cd.without_override(first, PEER, "notch")
        again = cd.with_override(reset, PEER, "notch", {"glow_style": "two_portals"})
        receiver = cd.merge_incoming({}, cd.export(again, ME), PEER)
        receiver = cd.merge_incoming(receiver, cd.export(reset, ME), PEER)
        self.assertEqual(cd.resolve_arrival(DEFAULT, receiver, ME, PEER, "notch")["glow_style"], "two_portals")

    def test_same_version_conflicts_converge_and_reset_wins(self):
        key = cd.directed_key(ME, PEER, "notch")
        a = {key: {"glow_style": "beam", "_revision": 12}}
        b = {key: {"glow_style": "two_portals", "_revision": 12}}
        self.assertEqual(cd.merge_incoming(a, b, PEER), cd.merge_incoming(b, a, PEER))
        reset = {key: {"_revision": 12, "_deleted": True}}
        for held, incoming in ((a, reset), (reset, a)):
            merged = cd.merge_incoming(held, incoming, PEER)
            self.assertEqual(cd.resolve_arrival(DEFAULT, merged, ME, PEER, "notch"), DEFAULT)

    def test_tombstones_and_metadata_never_become_effect_options(self):
        versioned = {f"{PEER}:edge:right": {"glow_style": "beam", "_revision": 3}}
        self.assertEqual(cd.resolve(DEFAULT, versioned, PEER, "edge:right"),
                         {"glow_style": "beam", "glow_colour": "colourful"})
        reset = {f"{PEER}:notch": {"_revision": 4, "_deleted": True}}
        self.assertEqual(cd.resolve(DEFAULT, reset, PEER, "notch"), DEFAULT)
        directed = cd.export(reset, ME)
        self.assertEqual(cd.arrival_way(directed, ME, PEER, "left", 0.5, notch=True), "notch")
        directed[cd.directed_key(ME, PEER, "edge:right")] = {"glow_style": "beam", "_revision": 2}
        self.assertEqual(cd.resolve_arrival(DEFAULT, directed, ME, PEER, ("notch", "edge:right"))["glow_style"], "beam")

    def test_bad_version_and_tombstone_shapes_are_rejected(self):
        key = cd.directed_key(ME, PEER, "notch")
        for entry in ({"_revision": True, "_deleted": True}, {"_revision": -1, "_deleted": True},
                      {"_revision": 2**53, "_deleted": True}, {"_deleted": True},
                      {"_revision": 2}, {"_revision": "2", "glow_style": "beam"}):
            with self.subTest(entry=entry):
                self.assertEqual(cd.clean({key: entry}), {})

    def test_cap_does_not_delete_held_seams_missing_from_a_truncated_snapshot(self):
        key = cd.directed_key(ME, PEER, "zzzz")
        held = {key: {"glow_style": "two_portals"}}
        incoming = {cd.directed_key(ME, PEER, f"edge:{n}"): {"glow_style": "beam"}
                    for n in range(cd.MAX_OVERRIDES + 1)}
        with self.assertLogs("core.crossing_designs", level="WARNING"):
            merged = cd.merge_incoming(held, incoming, PEER)
        self.assertEqual(merged[key], {"glow_style": "two_portals"})

    def test_mac_and_qt_adapters_relay_reset_after_json_reload(self):
        created = cd.with_override({}, PEER, "notch", {"glow_style": "beam"})
        raw = mac_raw(crossing_designs=created)
        raw["machine_id"] = ME
        pc = pc_config(machine_id=PEER, crossing_designs={})
        settings_sync.apply_pc(pc, settings_sync.mac_values(raw))
        raw["crossing"]["crossing_designs"] = cd.without_override(created, PEER, "notch")
        raw = json.loads(json.dumps(raw))
        raw["crossing"]["crossing_designs"] = cd.migrated(raw["crossing"]["crossing_designs"])
        settings_sync.apply_pc(pc, settings_sync.mac_values(raw))
        third = mac_raw()
        third["machine_id"] = OTHER
        third = settings_sync.apply_mac(third, settings_sync.pc_values(pc))
        third = settings_sync.apply_mac(third, {"crossing_designs": cd.export(created, ME)})
        self.assertEqual(cd.resolve_arrival(DEFAULT, third["crossing"]["crossing_designs"], ME, PEER, "notch"), DEFAULT)
        self.assertEqual(cd.resolve(DEFAULT, raw["crossing"]["crossing_designs"], PEER, "notch"), DEFAULT)

    def test_old_peer_cleaning_accepts_active_values_and_ignores_tombstones(self):
        # This is the pre-version protocol reader, retained as a compatibility fixture.
        def legacy_clean(designs):
            result = {}
            for key, entry in designs.items():
                values = {name: entry[name] for name in cd.OVERRIDE_KEYS
                          if name in entry and cd.valid_override(name, entry[name])}
                if values:
                    result[key] = values
            return result

        key = cd.directed_key(ME, PEER, "notch")
        original = cd.with_override({}, PEER, "notch", {"glow_style": "beam"})
        self.assertEqual(legacy_clean(cd.export(original, ME)), {key: {"glow_style": "beam"}})
        reset = cd.without_override(original, PEER, "notch")
        self.assertEqual(legacy_clean(cd.export(reset, ME)), {})
        # The old author-snapshot merge cannot infer a reset from that empty response.
        # Complete group convergence therefore requires upgraded peers, as the module states.
        legacy_held = legacy_clean(cd.export(original, ME))
        legacy_sent = legacy_clean(cd.export(reset, ME))
        authors = {cd.split_key(name)[0] for name in legacy_sent}
        legacy_merged = {name: value for name, value in legacy_held.items()
                         if cd.split_key(name)[0] not in authors}
        legacy_merged.update(legacy_sent)
        self.assertEqual(legacy_merged, {key: {"glow_style": "beam"}})
        held = cd.merge_incoming({}, cd.export(reset, ME), PEER)
        self.assertEqual(cd.merge_incoming(held, legacy_clean(cd.export(original, ME)), PEER), held)

    def test_reset_part_falls_back_to_the_edge_override(self):
        designs = cd.with_override({}, PEER, "edge:right", {"glow_style": "beam"})
        designs = cd.with_override(designs, PEER, "part:right:start", {"glow_style": "two_portals"})
        designs = cd.without_override(designs, PEER, "part:right:start")
        self.assertEqual(cd.resolve(DEFAULT, designs, PEER, "part:right:start")["glow_style"], "beam")


    def test_aggregate_version_records_migrate_to_canonical_revisions(self):
        local = cd.way_key(PEER, "notch")
        remote = cd.directed_key(OTHER, ME, "edge:left")
        legacy = {local: {"glow_style": "beam", "_version": 3},
                  remote: {"_version": 2**53 - 1, "_deleted": True}}
        expected = {local: {"glow_style": "beam", "_revision": 3},
                    remote: {"_revision": 2**53 - 1, "_deleted": True}}
        reloaded = json.loads(json.dumps(legacy))
        self.assertEqual(cd.clean(reloaded), expected)
        self.assertEqual(cd.migrated(reloaded), expected)
        self.assertEqual(cd.export(reloaded, ME),
                         {cd.directed_key(ME, PEER, "notch"): expected[local],
                          remote: expected[remote]})
        self.assertEqual(cd.merge_incoming({}, {remote: legacy[remote]}, PEER),
                         {remote: expected[remote]})
        stale = {remote: {"glow_style": "beam", "_revision": 2**53 - 2}}
        self.assertEqual(cd.merge_incoming({remote: legacy[remote]}, stale, PEER),
                         {remote: expected[remote]})

    def test_invalid_aggregate_version_records_are_rejected_during_migration(self):
        key = cd.way_key(PEER, "notch")
        for version in (True, -1, 2**53, "3"):
            with self.subTest(version=version):
                for entry in ({"glow_style": "beam", "_version": version},
                              {"_version": version, "_deleted": True}):
                    self.assertEqual(cd.clean({key: entry}), {})
                    self.assertEqual(cd.migrated({key: entry}), {})


A, B, C = ME, PEER, OTHER


class VersionedSeamTests(unittest.TestCase):
    def test_removing_last_seam_survives_stale_relay_in_both_orders(self):
        local = cd.with_override({}, B, "notch", {"glow_style": "beam"})
        stale = cd.export(local, A)
        deleted = cd.export(cd.without_override(local, B, "notch"), A)
        for messages in ((stale, deleted), (deleted, stale)):
            held = {}
            for message in messages:
                held = cd.merge_incoming(held, message, C)
            self.assertEqual(cd.resolve_arrival({"glow_style": "glow"}, held, A, B, "notch"),
                             {"glow_style": "glow"})
            self.assertTrue(held[cd.directed_key(A, B, "notch")]["_deleted"])

    def test_local_deletion_is_not_custom_and_can_be_recreated(self):
        created = cd.with_override({}, B, "notch", {"glow_style": "beam"})
        deleted = cd.without_override(created, B, "notch")
        self.assertFalse(cd.overridden(deleted, B, "notch"))
        self.assertEqual(cd.resolve({"glow_style": "glow"}, deleted, B, "notch"), {"glow_style": "glow"})
        recreated = cd.with_override(deleted, B, "notch", {"glow_style": "glow"})
        self.assertGreater(recreated[cd.way_key(B, "notch")]["_revision"],
                           deleted[cd.way_key(B, "notch")]["_revision"])
        self.assertEqual(cd.resolve({}, recreated, B, "notch"), {"glow_style": "glow"})

    def test_owner_local_state_never_accepts_a_relay_claim_even_at_max_revision(self):
        local = cd.with_override({}, B, "notch", {"glow_style": "beam"})
        forged = {cd.directed_key(A, B, "notch"): {"_revision": cd.MAX_REVISION,
                                                  "_deleted": True}}
        self.assertEqual(cd.merge_incoming(local, forged, A), local)

    def test_more_than_legacy_cap_converges_without_losing_unmentioned_or_deleted_seams(self):
        keys = [cd.directed_key(A, B, f"edge:{n}") for n in range(cd.MAX_OVERRIDES + 20)]
        initial = {key: {"glow_style": "beam", "_revision": 1} for key in keys}
        changed = {keys[-1]: {"_revision": 2, "_deleted": True}}
        states = []
        for messages in ((initial, changed), (dict(reversed(list(initial.items()))), changed),
                         (changed, initial)):
            held = {}
            for message in messages:
                held = cd.merge_incoming(held, message, C)
            states.append(held)
        self.assertEqual(states[0], states[1])
        self.assertEqual(states[0], states[2])
        self.assertEqual(len(states[0]), len(keys))
        self.assertTrue(states[0][keys[-1]]["_deleted"])

    def test_oversize_versioned_message_is_rejected_whole(self):
        held = {cd.directed_key(A, B, "notch"): {"glow_style": "beam", "_revision": 1}}
        oversized = {cd.directed_key(A, B, f"edge:{n}"): {"glow_style": "glow", "_revision": 1}
                     for n in range(cd.MAX_SYNC_OVERRIDES + 1)}
        with self.assertLogs("core.crossing_designs", level="WARNING"):
            self.assertEqual(cd.merge_incoming(held, oversized, C), held)

    def test_invalid_revisions_and_unversioned_deletions_are_not_records(self):
        key = cd.directed_key(A, B, "notch")
        for revision in (-1, True, cd.MAX_REVISION + 1, "3"):
            self.assertEqual(cd.clean({key: {"glow_style": "beam", "_revision": revision}}), {})
        self.assertEqual(cd.clean({key: {"_deleted": True}}), {})

    def test_stale_outer_stamp_can_carry_a_new_seam_without_relay_loop(self):
        key = cd.directed_key(A, B, "notch")
        held = {key: {"glow_style": "beam", "_revision": 1}}
        newer = {key: {"_revision": 2, "_deleted": True}}
        data = settings_sync.message_data(True, 50, {"crossing_designs": newer}, by=A,
                                          groups=["design"], stamps={"crossing_designs": (50, A)})
        merged = settings_sync.merge(data, {"crossing_designs": [100, B]}, 100, (),
                                     by_here=B, on_here=True, current_groups=["design"],
                                     designs_here=held, own_id=C)
        self.assertEqual(merged["values"]["crossing_designs"], newer)
        self.assertEqual(merged["stamps"]["crossing_designs"], (100, B))
        config = pc_config(machine_id=C, crossing_designs=held)
        settings_sync.apply_pc(config, merged["values"])
        repeated = settings_sync.merge(data, {"crossing_designs": [100, B]}, 100, (),
                                       by_here=B, on_here=True, current_groups=["design"],
                                       designs_here=config.crossing_designs, own_id=C)
        self.assertNotIn("crossing_designs", repeated["values"])

    def test_removing_a_peer_prunes_both_desktop_settings_shapes_and_preserves_local_deletion(self):
        live = cd.with_override({}, B, "notch", {"glow_style": "beam"})
        live[cd.directed_key(B, C, "edge:left")] = {"glow_style": "glow", "_revision": 1}
        live[cd.directed_key(C, A, "edge:top")] = {"glow_style": "beam", "_revision": 1}
        for nested in (False, True):
            settings = {"peers": [{"id": B, "token": "synthetic"}], "zones": []}
            target = settings.setdefault("crossing", {}) if nested else settings
            target["crossing_designs"] = live
            peerlist.remove_peer(settings, "synthetic")
            pruned = target["crossing_designs"]
            self.assertFalse(cd.overridden(pruned, B, "notch"))
            self.assertTrue(pruned[cd.way_key(B, "notch")]["_deleted"])
            self.assertNotIn(cd.directed_key(B, C, "edge:left"), pruned)
            self.assertIn(cd.directed_key(C, A, "edge:top"), pruned)

    def test_byte_budget_rejection_preserves_all_held_records(self):
        key = cd.directed_key(A, B, "notch")
        incoming = {key: {"glow_style": "beam", "_revision": 1}}
        from unittest.mock import patch
        with patch.object(cd, "MAX_SYNC_BYTES", 1), self.assertLogs("core.crossing_designs", level="WARNING"):
            self.assertEqual(cd.merge_incoming({}, incoming, C), {})

    def test_older_or_equal_outer_stamp_repairs_stale_peer_then_stops_answering(self):
        created = cd.with_override({}, B, "notch", {"glow_style": "beam"})
        deleted = cd.without_override(created, B, "notch")
        stale = cd.merge_incoming({}, cd.export(created, A), B)
        for outer_stamp in (50, 100):
            def receive(incoming, current, own_id):
                data = settings_sync.message_data(True, outer_stamp,
                    {"crossing_designs": cd.export(incoming, B if own_id == A else A)},
                    by=C, groups=["design"], stamps={"crossing_designs": (outer_stamp, C)})
                return settings_sync.merge(data, {"crossing_designs": [100, C]}, 100, (),
                    by_here=C, on_here=True, current_groups=["design"], designs_here=current, own_id=own_id)
            correction = receive(stale, deleted, A)
            self.assertTrue(correction["answer"])
            self.assertNotIn("crossing_designs", correction["values"])
            repaired = receive(deleted, stale, B)
            self.assertIn("crossing_designs", repaired["values"])
            config = pc_config(machine_id=B, crossing_designs=stale)
            settings_sync.apply_pc(config, repaired["values"])
            settled = receive(config.crossing_designs, deleted, A)
            self.assertFalse(settled["answer"])
            self.assertNotIn("crossing_designs", settled["values"])


if __name__ == "__main__":
    unittest.main()
