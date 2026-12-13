"""Per-screen custom monitor names: stable ID keying, persistence, profiles, and desk sync."""

import json
import unittest

from core import crossing_state, physical_displays, profiles, return_edge, screen_names, settings_sync, ways
from core.tests.test_profiles import A, B, raw


def upgraded(*, displays=None):
    base = raw()
    if displays is not None:
        base["layout"] = {
            A: {"x": 0, "y": 0, "w": 320, "h": 100, "displays": displays},
            B: {"x": 320, "y": 0, "w": 160, "h": 100,
                "displays": {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080, "stable_id": "win:monitor-b"}}},
        }
    saved, _notes = profiles.before_load(base, now=100)
    saved = profiles.after_load(saved, platform="mac", now=100)[0]
    return crossing_state.set_same_ways(saved, True, platform="mac", now=101)["settings"]


class ScreenNameTests(unittest.TestCase):
    def test_rename_uses_stable_display_id_and_survives_display_reindexing(self):
        displays = {
            "0": {"x": 0, "y": 0, "w": 2560, "h": 1440, "stable_id": "mac:11111111-1111-1111-1111-111111111111"},
            "1": {"x": 2560, "y": 0, "w": 1920, "h": 1080, "stable_id": "mac:22222222-2222-2222-2222-222222222222"},
        }
        saved = upgraded(displays=displays)
        pid = saved["crossing_desk"]["active"]["value"]

        out = crossing_state.set_screen_name(saved, A, "0", "  Studio Display  ", now=102)
        self.assertTrue(out["accepted"])
        self.assertIn(("screen_name", pid, A, "mac:11111111-1111-1111-1111-111111111111"), out["send_desk"])
        named = out["settings"]
        self.assertEqual(profiles.screen_name(named, A, "0"), "Studio Display")
        self.assertEqual(profiles.screen_label(named, A, "0"), "Studio Display")
        self.assertEqual(profiles.screen_name(named, A, "1"), "")
        self.assertEqual(profiles.screen_label(named, A, "1"), "Screen 2")
        self.assertEqual(profiles.screen_name(saved, A, "0"), "", "event must not mutate input")

        # Swap OS enumeration indices ("0" <-> "1") while keeping hardware stable_ids attached to each monitor.
        swapped = json.loads(json.dumps(named))
        swapped["layout"][A]["displays"] = {
            "0": {"x": 0, "y": 0, "w": 1920, "h": 1080, "stable_id": "mac:22222222-2222-2222-2222-222222222222"},
            "1": {"x": 1920, "y": 0, "w": 2560, "h": 1440, "stable_id": "mac:11111111-1111-1111-1111-111111111111"},
        }
        self.assertEqual(profiles.screen_label(swapped, A, "0"), "Screen 1")
        self.assertEqual(profiles.screen_label(swapped, A, "1"), "Studio Display")

    def test_empty_name_clears_back_to_screen_n(self):
        displays = {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080, "stable_id": "mac:abc"}}
        saved = upgraded(displays=displays)
        named = crossing_state.set_screen_name(saved, A, "0", "Desk Left", now=102)["settings"]
        self.assertEqual(profiles.screen_label(named, A, "0"), "Desk Left")

        cleared = crossing_state.set_screen_name(named, A, "0", "   ", now=103)
        self.assertTrue(cleared["accepted"])
        self.assertTrue(cleared["send_desk"])
        self.assertEqual(profiles.screen_name(cleared["settings"], A, "0"), "")
        self.assertEqual(profiles.screen_label(cleared["settings"], A, "0"), "Screen 1")

        # Clearing an already unnamed screen is a no-op.
        noop = crossing_state.set_screen_name(saved, A, "0", "", now=104)
        self.assertFalse(noop["changed"])
        self.assertEqual(noop["send_desk"], [])

    def test_invalid_inputs_are_refused(self):
        saved = upgraded()
        for args in (
            ("", "0", "Main"),
            ("é", "0", "Main"),
            (A, "x" * 129, "Main"),
            (A, "0", "A" * (screen_names.MAX_NAME_LENGTH + 1)),
            (A, "0", 123),
        ):
            with self.subTest(args=args):
                out = crossing_state.set_screen_name(saved, *args, now=102)
                self.assertFalse(out["accepted"])
                self.assertEqual(out["settings"], saved)

    def test_clearing_a_name_from_before_identification_also_clears_it_on_a_peer(self):
        saved = upgraded(displays={"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}})
        named = crossing_state.set_screen_name(saved, A, "0", "Desk Left", now=102)
        stale = profiles.desk_message(named["settings"], named["send_desk"])
        identified = json.loads(json.dumps(named["settings"]))
        identified["layout"][A]["displays"]["0"]["stable_id"] = "mac:studio"
        self.assertEqual(profiles.screen_name(identified, A, "0"), "Desk Left")

        cleared = crossing_state.set_screen_name(identified, A, "0", "  ", now=103)
        self.assertTrue(cleared["accepted"])
        self.assertTrue(cleared["changed"])
        self.assertEqual(profiles.screen_label(cleared["settings"], A, "0"), "Screen 1")
        self.assertEqual(profiles.screen_name(identified, A, "0"), "Desk Left")
        change = profiles.desk_message(cleared["settings"], cleared["send_desk"])
        peer = crossing_state.desk_arrived(named["settings"], change, source=B, platform="mac", now=104)
        self.assertEqual(profiles.screen_name(peer["settings"], A, "0"), "")
        replay = crossing_state.desk_arrived(cleared["settings"], stale, source=B, platform="mac", now=105)
        self.assertEqual(profiles.screen_name(replay["settings"], A, "0"), "")
        again = crossing_state.set_screen_name(replay["settings"], A, "0", "", now=106)
        self.assertFalse(again["changed"])
        self.assertEqual(again["send_desk"], [])

    def test_renaming_after_identification_retires_the_old_slot_on_both_computers(self):
        saved = upgraded(displays={"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}})
        saved = crossing_state.set_screen_name(saved, A, "0", "Old name", now=102)["settings"]
        saved["layout"][A]["displays"]["0"]["stable_id"] = "win:original"
        pid = saved["crossing_desk"]["active"]["value"]
        named = crossing_state.set_screen_name(saved, A, "0", "Studio", now=103)
        self.assertCountEqual(named["send_desk"], [("screen_name", pid, A, "win:original"),
                                                  ("screen_name", pid, A, "0")])
        update = profiles.desk_message(named["settings"], named["send_desk"])
        received = crossing_state.desk_arrived(saved, update, source=B, platform="windows", now=104)
        for state in (named["settings"], received["settings"]):
            screens = state["layout"][A]["displays"]
            screens["1"] = screens.pop("0")
            screens["0"] = {"x": 1920, "y": 0, "w": 1280, "h": 800, "stable_id": "win:new"}
            self.assertEqual(profiles.screen_name(state, A, "1"), "Studio")
            self.assertEqual(profiles.screen_name(state, A, "0"), "")

    def test_explicit_id_does_not_clear_the_fallback_for_a_different_display(self):
        saved = upgraded(displays={"0": {"x": 0, "y": 0, "w": 1920, "h": 1080}})
        saved = crossing_state.set_screen_name(saved, A, "0", "Spare", now=102)["settings"]
        saved["layout"][A]["displays"]["0"]["stable_id"] = "mac:spare"
        moved = crossing_state.set_screen_name(saved, A, "0", "Studio", stable_id="mac:studio", now=103)
        self.assertEqual(profiles.screen_name(moved["settings"], A, "0"), "Spare")
        self.assertEqual(len(moved["send_desk"]), 1)

    def test_an_open_rename_cannot_write_to_another_desk(self):
        saved = upgraded()
        stale = crossing_state.set_screen_name(saved, A, "0", "Desk", expected_profile_id="different", now=102)
        self.assertFalse(stale["accepted"])
        self.assertFalse(stale["changed"])
        self.assertEqual(stale["settings"], saved)
        self.assertEqual(stale["send_desk"], [])

    def test_screen_names_survive_save_load_and_new_profile(self):
        displays = {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080, "stable_id": "mac:studio"}}
        saved = crossing_state.set_screen_name(upgraded(displays=displays), A, "0", "LG Ultrafine", now=102)["settings"]
        loaded, _ = profiles.before_load(json.loads(json.dumps(saved)), now=103)
        loaded, _ = profiles.after_load(loaded, platform="mac", now=103)
        self.assertEqual(profiles.screen_label(loaded, A, "0"), "LG Ultrafine")

        first = loaded["crossing_desk"]["active"]["value"]
        clone = crossing_state.new_profile(loaded, "Travel", platform="mac", now=104)
        second = next(pid for pid in clone["settings"]["crossing_desk"]["profiles"] if pid != first)
        self.assertIn(("screen_name", second, A, "mac:studio"), clone["send_desk"])
        self.assertEqual(profiles.screen_name(clone["settings"], A, "0", second), "LG Ultrafine")

        switched = crossing_state.switch_profile(clone["settings"], second, platform="mac", now=105)["settings"]
        switched = crossing_state.set_screen_name(switched, A, "0", "Portable", now=106)["settings"]
        self.assertEqual(profiles.screen_name(switched, A, "0"), "Portable")
        self.assertEqual(profiles.screen_name(switched, A, "0", first), "LG Ultrafine")

    def test_screen_names_sync_to_peer_and_newer_register_wins(self):
        displays = {"0": {"x": 0, "y": 0, "w": 1920, "h": 1080, "stable_id": "mac:studio"}}
        base = upgraded(displays=displays)
        pid = base["crossing_desk"]["active"]["value"]

        renamed = crossing_state.set_screen_name(base, A, "0", "Studio Display", now=102)
        message = json.loads(json.dumps(profiles.desk_message(renamed["settings"], renamed["send_desk"])))
        self.assertEqual(message["profiles"][pid]["screen_name_registers"][A]["mac:studio"]["value"], "Studio Display")

        merged = crossing_state.desk_arrived(base, message, source=B, platform="mac", now=103)
        self.assertTrue(merged["accepted"])
        self.assertEqual(profiles.screen_name(merged["settings"], A, "0"), "Studio Display")

        # Newer clear beats older name and answers back to stale peer.
        cleared = crossing_state.set_screen_name(merged["settings"], A, "0", "", now=104)["settings"]
        stale = crossing_state.desk_arrived(cleared, message, source=B, platform="mac", now=105)
        self.assertEqual(profiles.screen_name(stale["settings"], A, "0"), "")
        self.assertIn(("screen_name", pid, A, "mac:studio"),
                      [tuple(path) for path, _reg in profiles._paths(stale["answer"])])

    def test_malformed_peer_screen_name_registers_are_dropped(self):
        base = upgraded()
        pid = base["crossing_desk"]["active"]["value"]
        good = {"value": "Studio", "set_at": 102, "by": A}
        for registers in (
            {A: {"0": dict(good, value=42)}},
            {A: {"0": dict(good, value="X" * 49)}},
            {"": {"0": good}},
            {A: {"x" * 129: good}},
            {A: {"0": dict(good, by="nobody")}},
        ):
            with self.subTest(registers=registers):
                message = {"profiles": {pid: {"screen_name_registers": registers}}}
                merged = crossing_state.desk_arrived(base, message, source=B, platform="mac", now=103)
                self.assertEqual(profiles.screen_name(merged["settings"], A, "0"), "")

    def test_stable_id_round_trips_through_refresh_displays_and_layout_sync(self):
        saved = upgraded()
        rects = {"0": return_edge.Rect(0, 0, 2560, 1440)}
        measured = physical_displays.measured_map(rects, {}, pixels={"0": (5120, 2880)},
                                                  stable_ids={"0": "mac:550e8400-e29b-41d4-a716-446655440000"})
        self.assertTrue(ways.refresh_displays(saved, measured, now=110))
        self.assertEqual(saved["layout"][A]["displays"]["0"]["stable_id"],
                         "mac:550e8400-e29b-41d4-a716-446655440000")

        envelope = settings_sync.message_data(False, 111, by=A)
        envelope["layout"] = {"set_at": 110, "by": A, "tiles": saved["layout"]}
        layout_msg = settings_sync.read_layout_state(envelope, now=111)
        self.assertIsNotNone(layout_msg)
        self.assertEqual(layout_msg["tiles"][A]["displays"]["0"]["stable_id"],
                         "mac:550e8400-e29b-41d4-a716-446655440000")


if __name__ == "__main__":
    unittest.main()
