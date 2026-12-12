"""Per-screen Map padlocks: profile registers, save and load, and desk sync. Synthetic settings only."""

import copy
import json
import unittest

from core import crossing_state, profiles
from core.tests.test_profiles import A, B, raw


def upgraded():
    saved, _notes = profiles.before_load(raw(), now=100)
    saved = profiles.after_load(saved, platform="mac", now=100)[0]
    return crossing_state.set_same_ways(saved, True, platform="mac", now=101)["settings"]


class ScreenLockTests(unittest.TestCase):
    def test_locking_one_screen_leaves_the_others_editable(self):
        saved = upgraded()
        pid = saved["crossing_desk"]["active"]["value"]
        out = crossing_state.set_screen_lock(saved, A, "1", True, now=102)
        self.assertTrue(out["accepted"])
        self.assertIn(("lock", pid, A, "1"), out["send_desk"])
        locked = out["settings"]
        self.assertTrue(profiles.screen_locked(locked, A, "1"))
        self.assertFalse(profiles.screen_locked(locked, A, "2"))
        self.assertFalse(profiles.screen_locked(locked, B, "1"))
        self.assertFalse(profiles.screen_locked(saved, A, "1"), "the event must not write its argument")

        unlocked = crossing_state.set_screen_lock(locked, A, "1", False, now=103)
        self.assertIn(("lock", pid, A, "1"), unlocked["send_desk"])
        self.assertFalse(profiles.screen_locked(unlocked["settings"], A, "1"))

    def test_repeating_the_held_state_sends_nothing(self):
        saved = crossing_state.set_screen_lock(upgraded(), A, "1", True, now=102)["settings"]
        again = crossing_state.set_screen_lock(saved, A, "1", True, now=103)
        self.assertFalse(again["changed"])
        self.assertEqual(again["send_desk"], [])

    def test_a_display_with_no_id_uses_the_blank_key(self):
        saved = upgraded()
        pid = saved["crossing_desk"]["active"]["value"]
        out = crossing_state.set_screen_lock(saved, B, None, True, now=102)
        self.assertIn(("lock", pid, B, ""), out["send_desk"])
        self.assertTrue(profiles.screen_locked(out["settings"], B, None))
        self.assertTrue(profiles.screen_locked(out["settings"], B, ""))

    def test_bad_screens_are_refused(self):
        saved = upgraded()
        for args in (("", "1", True), (A, "1", "yes"), (A, 7, True), ("é", "1", True), (A, "x" * 129, True)):
            with self.subTest(args=args):
                out = crossing_state.set_screen_lock(saved, *args, now=102)
                self.assertFalse(out["accepted"])
                self.assertEqual(out["settings"], saved)

    def test_locks_survive_save_and_load(self):
        saved = crossing_state.set_screen_lock(upgraded(), A, "1", True, now=102)["settings"]
        saved = crossing_state.set_screen_lock(saved, B, "0", False, now=103)["settings"]
        written = json.loads(json.dumps(saved))
        loaded, _notes = profiles.before_load(written, now=104)
        loaded, _notes = profiles.after_load(loaded, platform="mac", now=104)
        self.assertTrue(profiles.screen_locked(loaded, A, "1"))
        self.assertFalse(profiles.screen_locked(loaded, B, "0"))
        self.assertFalse(profiles.screen_locked(loaded, A, "2"))
        pid = loaded["crossing_desk"]["active"]["value"]
        self.assertEqual(loaded["crossing_desk"]["profiles"][pid]["lock_registers"],
                         saved["crossing_desk"]["profiles"][pid]["lock_registers"])

    def test_locks_belong_to_their_profile_and_new_profiles_copy_them(self):
        saved = crossing_state.set_screen_lock(upgraded(), A, "1", True, now=102)["settings"]
        first = saved["crossing_desk"]["active"]["value"]
        clone = crossing_state.new_profile(saved, "Studio", platform="mac", now=103)
        second = next(pid for pid in clone["settings"]["crossing_desk"]["profiles"] if pid != first)
        self.assertIn(("lock", second, A, "1"), clone["send_desk"])
        self.assertTrue(profiles.screen_locked(clone["settings"], A, "1", second))

        switched = crossing_state.switch_profile(clone["settings"], second, platform="mac", now=104)["settings"]
        switched = crossing_state.set_screen_lock(switched, A, "1", False, now=105)["settings"]
        self.assertFalse(profiles.screen_locked(switched, A, "1"))
        self.assertTrue(profiles.screen_locked(switched, A, "1", first))

    def test_a_lock_syncs_to_a_peer_and_the_newer_register_wins(self):
        base = upgraded()
        pid = base["crossing_desk"]["active"]["value"]
        locked = crossing_state.set_screen_lock(base, A, "1", True, now=102)
        message = profiles.desk_message(locked["settings"], locked["send_desk"])
        self.assertEqual(message["profiles"][pid]["lock_registers"][A]["1"]["value"], True)
        # On the wire, through the same JSON every desk message takes.
        message = json.loads(json.dumps(message))
        merged = crossing_state.desk_arrived(base, message, source=B, platform="mac", now=103)
        self.assertTrue(merged["accepted"])
        self.assertTrue(profiles.screen_locked(merged["settings"], A, "1"))
        self.assertFalse(profiles.screen_locked(merged["settings"], A, "2"))

        newer = crossing_state.set_screen_lock(merged["settings"], A, "1", False, now=104)["settings"]
        stale = crossing_state.desk_arrived(newer, message, source=B, platform="mac", now=105)
        self.assertFalse(profiles.screen_locked(stale["settings"], A, "1"), "an older lock must not win")
        self.assertIn(("lock", pid, A, "1"),
                      [tuple(path) for path, _reg in profiles._paths(stale["answer"])])

    def test_malformed_lock_registers_from_a_peer_are_dropped(self):
        base = upgraded()
        pid = base["crossing_desk"]["active"]["value"]
        good = {"value": True, "set_at": 102, "by": A}
        for registers in ({A: {"1": dict(good, value="yes")}}, {"": {"1": good}},
                          {A: {"x" * 129: good}}, {A: "1"}, {A: {"1": dict(good, by="nobody")}}):
            with self.subTest(registers=registers):
                message = {"profiles": {pid: {"lock_registers": registers}}}
                merged = crossing_state.desk_arrived(base, message, source=B, platform="mac", now=103)
                self.assertFalse(profiles.screen_locked(merged["settings"], A, "1"))
                lock_registers = merged["settings"]["crossing_desk"]["profiles"][pid].get("lock_registers", {})
                self.assertFalse(any(isinstance(d, dict) and d for d in lock_registers.values()))

    def test_the_beta_whole_map_lock_reads_as_every_screen_locked(self):
        saved = upgraded()
        saved["crossing_map_locked"] = True
        self.assertTrue(profiles.screen_locked(saved, A, "1"))
        self.assertTrue(profiles.screen_locked(saved, B, "0"))
        # Locking a screen the old flag already locks stamps nothing.
        again = crossing_state.set_screen_lock(saved, A, "1", True, now=102)
        self.assertEqual(again["send_desk"], [])
        opened = crossing_state.set_screen_lock(saved, A, "1", False, now=103)["settings"]
        self.assertFalse(profiles.screen_locked(opened, A, "1"))
        self.assertTrue(profiles.screen_locked(opened, B, "0"))
        self.assertTrue(profiles.screen_locked(opened, A, "2"))
        relocked = crossing_state.set_screen_lock(opened, A, "1", True, now=104)
        self.assertNotEqual(relocked["send_desk"], [])
        self.assertTrue(profiles.screen_locked(relocked["settings"], A, "1"))

    def test_settings_without_a_desk_read_as_unlocked(self):
        self.assertFalse(profiles.screen_locked({}, A, "1"))
        self.assertFalse(profiles.screen_locked(None, A, "1"))
        self.assertTrue(profiles.screen_locked({"crossing_map_locked": True}, A, "1"))


if __name__ == "__main__":
    unittest.main()
