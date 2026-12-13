"""Core Easy Crossing mode: compatibility, pause/resume preservation, easy edits, and badge rules."""

import copy
import unittest

from core import crossing_state, desk_zones, identify_screens, profiles, protocol
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


HERE = protocol.id_text(b"\x01" * 16)
PEER_B = protocol.id_text(b"\x02" * 16)
PEER_C = protocol.id_text(b"\x03" * 16)


def _settings(*, same_ways=False, displays=None, extra_peer=False):
    own_displays = displays or {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}
    peers = [
        {"id": PEER_B, "name": "MacBook", "port": 24820, "side": "right", "send": True, "allow_drive": True, "linked": True},
    ]
    layout = {
        HERE: {"x": 0, "y": 0, "w": 160, "h": 100, "displays": own_displays},
        PEER_B: {"x": 160, "y": 0, "w": 160, "h": 100,
                 "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}},
    }
    if extra_peer:
        peers.append({"id": PEER_C, "name": "Mac mini", "port": 24820, "side": "left", "send": True, "allow_drive": True, "linked": True})
        layout[PEER_C] = {"x": -220, "y": 0, "w": 160, "h": 100,
                          "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}}
    raw = {"machine_id": HERE, "peers": peers, "layout": layout, "zones": []}
    loaded, _ = profiles.before_load(raw, now=100)
    loaded.pop(profiles.UPGRADE_PENDING, None)
    reconciled, _ = profiles.reconcile(loaded, platform="windows", now=100)
    if same_ways:
        out = crossing_state.set_same_ways(reconciled, True, platform="windows", now=101)
        reconciled = out["settings"]
    return reconciled


class EasyCrossingCoreTests(unittest.TestCase):
    def test_badge_numbers_hides_single_screen_unless_identifying(self):
        one_screen = {"x": 0, "y": 0, "w": 160, "h": 100,
                      "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}}}
        two_screens = {"x": 0, "y": 0, "w": 320, "h": 100,
                       "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080},
                                    "1": {"x": 1920, "y": 0, "w": 1920, "h": 1080}}}
        self.assertEqual(identify_screens.display_numbers(one_screen), {"0": 1})
        self.assertEqual(identify_screens.badge_numbers(one_screen), {})
        self.assertEqual(identify_screens.badge_numbers(one_screen, identifying=True), {"0": 1})
        self.assertEqual(identify_screens.badge_numbers({}), {})
        self.assertEqual(identify_screens.badge_numbers({}, identifying=True), {"0": 1})
        self.assertEqual(identify_screens.badge_numbers(two_screens), {"0": 1, "1": 2})

    def test_is_easy_compatible_accepts_whole_thirds_corners_and_notches(self):
        doc = desk_zones.empty()
        doc = desk_zones.easy_set_edge(doc, HERE, "0", "right", "start", {"kind": "next"})
        doc = desk_zones.easy_set_edge(doc, HERE, "0", "right", "middle", None)
        doc = desk_zones.easy_set_edge(doc, HERE, "0", "right", "end", {"kind": "cross", "target": PEER_C})
        doc = desk_zones.easy_set_edge(doc, HERE, "0", "left", "whole", {"kind": "wrap"})
        doc = desk_zones.easy_set_corner(doc, HERE, "0", "top_right", {"kind": "desktop", "number": 2})
        doc = desk_zones.easy_set_notch(doc, HERE, "0", {"kind": "cross", "target": PEER_B})
        self.assertTrue(desk_zones.validate(doc))
        self.assertTrue(desk_zones.is_easy_compatible(doc, HERE))
        self.assertEqual(desk_zones.custom_zones(doc, HERE), [])

    def test_is_easy_compatible_rejects_custom_spans_and_multiside_paths(self):
        custom_span = desk_zones.paint(
            desk_zones.empty(), HERE, "0",
            [{"side": "right", "span": [0.12, 0.58]}],
            {"kind": "cross", "target": PEER_B}, zone_id="custom-1")
        self.assertFalse(desk_zones.is_easy_compatible(custom_span, HERE))
        self.assertEqual([z["id"] for z in desk_zones.custom_zones(custom_span, HERE)], ["custom-1"])

        multiside = desk_zones.paint(
            desk_zones.empty(), HERE, "0",
            [{"side": "right", "span": [0.0, 1.0]}, {"side": "top", "span": [0.0, 1.0]}],
            {"kind": "cross", "target": PEER_B}, zone_id="multi-1")
        self.assertFalse(desk_zones.is_easy_compatible(multiside, HERE))

    def test_easy_set_edge_hold_swap_wrap_desktop_and_clear_to_automatic(self):
        settings = _settings(extra_peer=True)
        # Initially right edge automatically crosses to PEER_B
        self.assertTrue(any(z.get("peer") == PEER_B and z.get("side") == "right" for z in settings["zones"]))

        # Hold whole right edge -> masks automatic crossing to PEER_B
        out = crossing_state.easy_set_edge(settings, "0", "right", "whole", None, platform="windows", now=110)
        self.assertTrue(out["accepted"])
        held = out["settings"]
        self.assertFalse(any(z.get("side") == "right" for z in held["zones"]))
        doc = profiles.effective_zone_document(held)
        self.assertEqual(desk_zones.easy_part_job(doc, HERE, "0", "right", "whole")["status"], "override")
        self.assertIsNone(desk_zones.easy_part_job(doc, HERE, "0", "right", "whole")["job"])

        # Swap middle third to PEER_C (even though PEER_C is not touching right edge)
        out = crossing_state.easy_set_edge(held, "0", "right", "middle",
                                           {"kind": "cross", "target": PEER_C}, platform="windows", now=111)
        self.assertTrue(out["accepted"])
        swapped = out["settings"]
        self.assertTrue(any(z.get("peer") == PEER_C and z.get("side") == "right" for z in swapped["zones"]))
        doc = profiles.effective_zone_document(swapped)
        self.assertTrue(desk_zones.is_easy_compatible(doc, HERE))
        self.assertEqual(desk_zones.easy_part_job(doc, HERE, "0", "right", "whole")["status"], "mixed")
        self.assertEqual(desk_zones.easy_part_job(doc, HERE, "0", "right", "middle")["job"],
                         {"kind": "cross", "target": PEER_C})

        # Set top third to Next desktop
        out = crossing_state.easy_set_edge(swapped, "0", "right", "start",
                                           {"kind": "next"}, platform="windows", now=112)
        self.assertTrue(out["accepted"])
        with_action = out["settings"]
        self.assertTrue(any(a.get("action") == "next" and a.get("edge") == "right"
                            for a in with_action.get("virtual_desktops", {}).get("actions", [])))

        # Clear whole right edge -> automatic touching crossing to PEER_B returns!
        out = crossing_state.easy_set_edge(with_action, "0", "right", "whole", clear=True,
                                           touching_peer=PEER_B, platform="windows", now=113)
        self.assertTrue(out["accepted"])
        cleared = out["settings"]
        self.assertTrue(any(z.get("peer") == PEER_B and z.get("side") == "right" for z in cleared["zones"]))
        self.assertEqual(desk_zones.easy_part_job(profiles.effective_zone_document(cleared),
                                                  HERE, "0", "right", "whole")["status"], "automatic")

    def test_easy_set_edge_preserves_existing_corner_zones(self):
        doc = desk_zones.easy_set_corner(desk_zones.empty(), HERE, "0", "top_right", {"kind": "next"})
        doc = desk_zones.easy_set_edge(doc, HERE, "0", "right", "whole", {"kind": "wrap"})
        self.assertTrue(desk_zones.validate(doc))
        self.assertTrue(desk_zones.is_easy_compatible(doc, HERE))
        self.assertEqual(desk_zones.easy_corner_job(doc, HERE, "0", "top_right")["job"], {"kind": "next"})
        self.assertEqual(desk_zones.easy_part_job(doc, HERE, "0", "right", "whole")["job"], {"kind": "wrap"})

    def test_easy_set_corner_and_notch_overrides_and_clear(self):
        settings = _settings()
        out = crossing_state.easy_set_corner(settings, "0", "top_left", {"kind": "previous"},
                                             platform="mac", now=110)
        self.assertTrue(out["accepted"])
        doc = profiles.effective_zone_document(out["settings"])
        self.assertEqual(desk_zones.easy_corner_job(doc, HERE, "0", "top_left")["job"], {"kind": "previous"})

        out = crossing_state.easy_set_notch(out["settings"], "0", {"kind": "cross", "target": PEER_B},
                                            platform="mac", now=111)
        self.assertTrue(out["accepted"])
        self.assertTrue(any(z.get("kind") == "notch" and z.get("peer") == PEER_B for z in out["settings"]["zones"]))

        out = crossing_state.easy_set_notch(out["settings"], "0", clear=True, platform="mac", now=112)
        self.assertTrue(out["accepted"])
        self.assertEqual(desk_zones.easy_notch_job(profiles.effective_zone_document(out["settings"]),
                                                   HERE, "0")["status"], "automatic")

        out = crossing_state.easy_set_corner(out["settings"], "0", "top_left", clear=True,
                                             platform="mac", now=113)
        self.assertTrue(out["accepted"])
        self.assertEqual(desk_zones.easy_corner_job(profiles.effective_zone_document(out["settings"]),
                                                    HERE, "0", "top_left")["status"], "automatic")

    def test_upgrade_opens_in_easy_when_empty_or_easy_compatible(self):
        settings = _settings()
        self.assertFalse(profiles.advanced_edges_on(settings))
        self.assertFalse(profiles.show_advanced_upgrade_notice(settings))

        # Add Easy-compatible overrides (whole edge + third + corner) -> still opens in Easy!
        doc = desk_zones.easy_set_edge(desk_zones.empty(), HERE, "0", "right", "start", {"kind": "next"})
        doc = desk_zones.easy_set_corner(doc, HERE, "0", "bottom_right", None)
        out = crossing_state.set_zone_document(settings, doc, now=110)
        self.assertTrue(out["accepted"])
        self.assertFalse(profiles.advanced_edges_on(out["settings"]))
        self.assertFalse(profiles.show_advanced_upgrade_notice(out["settings"]))

    def test_upgrade_opens_in_advanced_for_custom_spans_vm_or_custom_ledger(self):
        # 1. Custom painted span 12-58%
        settings = _settings()
        custom = desk_zones.paint(
            desk_zones.empty(), HERE, "0",
            [{"side": "right", "span": [0.12, 0.58]}],
            None, zone_id="custom-hold")
        s_custom = crossing_state.set_zone_document(settings, custom, now=110)["settings"]
        self.assertTrue(profiles.advanced_edges_on(s_custom))
        self.assertTrue(profiles.show_advanced_upgrade_notice(s_custom))
        dismissed = crossing_state.dismiss_advanced_upgrade_notice(s_custom, now=111)["settings"]
        self.assertFalse(profiles.show_advanced_upgrade_notice(dismissed))
        self.assertTrue(profiles.advanced_edges_on(dismissed))

        # 2. Active VM screen assignment
        s_vm = copy.deepcopy(settings)
        s_vm["display_peers"] = {"host_displays": {}, "assignments": {"1": {"peer": PEER_B, "target_display": "0"}}}
        self.assertTrue(profiles.advanced_edges_on(s_vm))

        # 3. Custom ledger setup (e.g. wrap edge ticked)
        s_ledger = copy.deepcopy(settings)
        s_ledger["peers"][0]["ways"] = {"edge": True, "thirds": ["start", "middle", "end"],
                                        "edges": ["left"], "corner": False, "corner_at": "top_left",
                                        "corners": [], "notch": False}
        self.assertTrue(profiles.advanced_edges_on(s_ledger))

    def test_painted_zones_open_crossing_on_map_with_advanced_edges_active(self):
        settings = _settings()
        self.assertFalse(profiles.opens_in_advanced_edges(settings))
        # Advanced switched on by hand keeps Crossing on the map.
        manual = crossing_state.set_advanced_edges(settings, True, platform="windows", now=105)["settings"]
        self.assertTrue(profiles.advanced_edges_on(manual))
        self.assertFalse(profiles.opens_in_advanced_edges(manual))
        # Easy-compatible overrides stay in Easy mode on the map.
        easy_doc = desk_zones.easy_set_edge(desk_zones.empty(), HERE, "0", "right", "start", {"kind": "next"})
        easy = crossing_state.set_zone_document(settings, easy_doc, now=110)["settings"]
        self.assertFalse(profiles.opens_in_advanced_edges(easy))
        # Custom zones stay directly on the Crossing map (no legacy Paint deck redirect) with Advanced edges on.
        custom = desk_zones.paint(
            desk_zones.empty(), HERE, "0",
            [{"side": "right", "span": [0.12, 0.58]}],
            None, zone_id="custom-hold")
        painted = crossing_state.set_zone_document(settings, custom, now=111)["settings"]
        self.assertTrue(profiles.advanced_edges_on(painted))
        self.assertFalse(profiles.opens_in_advanced_edges(painted))
        # Switching to Easy pauses them without deleting them.
        paused = crossing_state.set_advanced_edges(painted, False, platform="windows", now=112)["settings"]
        self.assertTrue(profiles.custom_zones_paused(paused))
        self.assertFalse(profiles.opens_in_advanced_edges(paused))

    def test_switching_advanced_to_easy_pauses_without_deleting_and_restores(self):
        settings = _settings(extra_peer=True)
        # Paint a custom 12-58% zone to PEER_C + a custom 70-90% desktop action
        doc = desk_zones.paint(
            desk_zones.empty(), HERE, "0",
            [{"side": "right", "span": [0.12, 0.58]}],
            {"kind": "cross", "target": PEER_C}, zone_id="custom-cross")
        doc = desk_zones.paint(
            doc, HERE, "0",
            [{"side": "right", "span": [0.7, 0.9]}],
            {"kind": "next"}, zone_id="custom-next")
        adv = crossing_state.set_zone_document(settings, doc, now=110)["settings"]
        self.assertTrue(profiles.advanced_edges_on(adv))
        self.assertTrue(any(z.get("peer") == PEER_C for z in adv["zones"]))
        self.assertTrue(any(a.get("id") == "custom-next"
                            for a in adv.get("virtual_desktops", {}).get("actions", [])))

        # Switch back to Easy -> pauses custom zones without deleting them
        out = crossing_state.set_advanced_edges(adv, False, platform="windows", now=111)
        self.assertTrue(out["accepted"])
        self.assertEqual(out["send_desk"], [])  # local-only switch!
        easy = out["settings"]
        self.assertFalse(profiles.advanced_edges_on(easy))
        self.assertTrue(profiles.custom_zones_paused(easy))
        self.assertTrue(profiles.has_own_custom_zones(easy))
        # Runtime drops custom zones and restores full automatic right-edge crossing to PEER_B
        self.assertFalse(any(z.get("peer") == PEER_C for z in easy["zones"]))
        self.assertFalse(any(a.get("id") == "custom-next"
                             for a in easy.get("virtual_desktops", {}).get("actions", [])))
        self.assertTrue(any(z.get("peer") == PEER_B and z.get("side") == "right" and z.get("contact_span") == [0.0, 1.0]
                            for z in easy["zones"]))
        # Underlying saved zones are still intact in profile
        raw_doc = profiles.profile_zone_document(profiles._active_profile(easy))
        self.assertEqual({z["id"] for z in raw_doc["zones"]}, {"custom-cross", "custom-next"})

        # Even if user edits the right edge in Easy mode while paused...
        easy_edited = crossing_state.easy_set_edge(easy, "0", "right", "whole", None,
                                                   platform="windows", now=112)["settings"]
        self.assertFalse(any(z.get("side") == "right" for z in easy_edited["zones"]))

        # Turning Advanced back on restores the original custom zones!
        out_back = crossing_state.set_advanced_edges(easy_edited, True, platform="windows", now=113)
        self.assertTrue(out_back["accepted"])
        restored = out_back["settings"]
        self.assertTrue(profiles.advanced_edges_on(restored))
        self.assertFalse(profiles.custom_zones_paused(restored))
        self.assertTrue(any(z.get("peer") == PEER_C and z.get("contact_span") == [0.12, 0.58]
                            for z in restored["zones"]))
        self.assertTrue(any(a.get("id") == "custom-next"
                            for a in restored.get("virtual_desktops", {}).get("actions", [])))

    def test_reset_custom_zones_permanently_deletes_custom_zones_only(self):
        settings = _settings(extra_peer=True)
        doc = desk_zones.easy_set_edge(desk_zones.empty(), HERE, "0", "left", "whole", {"kind": "wrap"})
        doc = desk_zones.paint(doc, HERE, "0", [{"side": "right", "span": [0.12, 0.58]}],
                               {"kind": "cross", "target": PEER_C}, zone_id="custom-1")
        adv = crossing_state.set_zone_document(settings, doc, now=110)["settings"]
        paused = crossing_state.set_advanced_edges(adv, False, platform="windows", now=111)["settings"]
        out = crossing_state.reset_custom_zones(paused, platform="windows", now=112)
        self.assertTrue(out["accepted"])
        cleaned = out["settings"]
        self.assertFalse(profiles.has_own_custom_zones(cleaned))
        self.assertFalse(profiles.custom_zones_paused(cleaned))
        remaining = profiles.profile_zone_document(profiles._active_profile(cleaned))["zones"]
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["job"], {"kind": "wrap"})

    def test_shared_desk_honours_remote_custom_zones_in_easy_mode(self):
        settings = _settings(same_ways=True, extra_peer=True)
        # Put this machine explicitly in Easy mode
        easy = crossing_state.set_advanced_edges(settings, False, platform="windows", now=110)["settings"]
        self.assertFalse(profiles.advanced_edges_on(easy))
        self.assertFalse(profiles.shared_desk_has_custom_zones(easy))

        # Remote peer PEER_B saves a custom painted zone for HERE on the shared desk
        peer_b = copy.deepcopy(easy)
        peer_b["machine_id"] = PEER_B
        remote_doc = desk_zones.paint(
            desk_zones.empty(), HERE, "0",
            [{"side": "right", "span": [0.15, 0.65]}],
            {"kind": "cross", "target": PEER_C}, zone_id="remote-custom")
        peer_b_out = crossing_state.set_zone_document(peer_b, remote_doc, now=200)
        self.assertTrue(peer_b_out["accepted"])
        incoming = profiles.desk_message(peer_b_out["settings"])
        arrived = crossing_state.desk_arrived(easy, incoming, source=PEER_B, platform="windows", now=201)
        self.assertTrue(arrived["accepted"], arrived.get("reason"))
        merged = arrived["settings"]
        # Machine stays in Easy mode locally, honours the remote custom route, and shows the notice
        self.assertFalse(profiles.advanced_edges_on(merged))
        self.assertTrue(profiles.shared_desk_has_custom_zones(merged))
        self.assertTrue(any(z.get("peer") == PEER_C and z.get("contact_span") == [0.15, 0.65]
                            for z in merged["zones"]))

    def test_advanced_edges_switch_is_local_and_never_in_desk_message(self):
        settings = _settings(same_ways=True)
        out = crossing_state.set_advanced_edges(settings, True, platform="windows", now=110)
        self.assertEqual(out["send_desk"], [])
        msg = profiles.desk_message(out["settings"])
        self.assertNotIn("advanced_edges", str(msg))
        self.assertNotIn("custom_zones_paused", str(msg))
        self.assertNotIn("paused_zones", str(msg))

    def test_reconciled_fast_path_and_before_load_hold_with_paused_zones(self):
        settings = _settings(extra_peer=True)
        doc = desk_zones.paint(desk_zones.empty(), HERE, "0",
                               [{"side": "right", "span": [0.12, 0.58]}],
                               {"kind": "cross", "target": PEER_C}, zone_id="custom-1")
        adv = crossing_state.set_zone_document(settings, doc, now=110)["settings"]
        easy = crossing_state.set_advanced_edges(adv, False, platform="windows", now=111)["settings"]
        self.assertTrue(profiles.reconciled(easy, platform="windows"))
        re_rec, paths = profiles.reconcile(easy, platform="windows", now=112)
        self.assertEqual(re_rec, easy)
        self.assertEqual(paths, [])

        # Survives before_load without triggering unreadable quarantine
        loaded, notes = profiles.before_load(easy, now=113)
        self.assertEqual(notes, [])
        self.assertNotIn("crossing_own_unreadable", loaded)
        self.assertFalse(profiles.advanced_edges_on(loaded))
        self.assertTrue(profiles.custom_zones_paused(loaded))


if __name__ == "__main__":
    unittest.main()
