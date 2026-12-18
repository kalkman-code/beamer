"""First-launch setup offers only needed steps, one at a time, each skippable and reopenable."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import first_setup


class FlowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="beamer-setup-")
        self.addCleanup(folder.cleanup)
        self.settings = Path(folder.name) / "settings.json"
        self.record = first_setup.SetupRecord(first_setup.record_path(self.settings))

    def flow(self, platform="macos"):
        return first_setup.SetupFlow(platform, self.record)

    def test_record_sits_beside_the_settings_file_not_inside_it(self):
        self.assertEqual(first_setup.record_path(self.settings), self.settings.with_name("setup.json"))

    def test_only_needed_steps_show_in_platform_order(self):
        flow = self.flow()
        view = flow.view({"accessibility": False, "input_monitoring": True, "local_network": True,
                          "screen_recording": False, "pair": True})
        self.assertEqual((view.key, view.number, view.total), ("input_monitoring", 1, 3))

    def test_count_stays_stable_as_steps_complete(self):
        flow = self.flow()
        needs = {"accessibility": True, "input_monitoring": True, "local_network": False,
                 "screen_recording": False, "pair": True}
        self.assertEqual((flow.view(needs).key, flow.view(needs).number), ("accessibility", 1))
        needs["accessibility"] = False
        view = flow.view(needs)
        self.assertEqual((view.key, view.number, view.total), ("input_monitoring", 2, 3))

    def test_a_skipped_step_is_passed_and_remembered(self):
        flow = self.flow()
        needs = {"accessibility": True, "input_monitoring": True, "pair": True}
        flow.skip("accessibility")
        self.assertEqual(flow.view(needs).key, "input_monitoring")
        self.assertEqual(self.flow().view(needs).key, "input_monitoring")

    def test_every_step_can_be_skipped_including_pairing(self):
        flow = self.flow("windows")
        needs = {"firewall": True, "admin_windows": True, "secure_desktop": True, "pair": True}
        for key in ("firewall", "admin_windows", "secure_desktop", "pair"):
            self.assertEqual(flow.view(needs).key, key)
            flow.skip(key)
        self.assertIsNone(flow.view(needs))

    def test_optional_steps_alone_do_not_open_setup_on_a_paired_computer(self):
        # An upgraded, paired computer is not ambushed by optional steps.
        needs = {"firewall": True, "secure_desktop": True, "pair": False}
        self.assertIsNone(self.flow("windows").view(needs))

    def test_unasked_windows_admin_is_the_only_upgrade_offer(self):
        flow = self.flow("windows")
        needs = {"firewall": True, "admin_windows": True, "secure_desktop": True}
        self.assertEqual(flow.view(needs), first_setup.StepView("admin_windows", 1, 1, False))
        flow.admin_shown()
        self.assertEqual(flow.view(needs).key, "admin_windows")
        restarted = first_setup.SetupFlow("windows", first_setup.SetupRecord(self.record.path))
        self.assertIsNone(restarted.view(needs))

    def test_a_legacy_skip_without_an_asked_record_still_gets_one_offer(self):
        self.record.save({"admin_windows"}, False)
        flow = self.flow("windows")
        self.assertEqual(flow.view({"admin_windows": True}).key, "admin_windows")
        flow.admin_shown()
        self.assertNotIn("admin_windows", self.record.skipped)
        self.assertIn("admin_windows", self.record.asked)

    def test_admin_dismissals_are_distinct_and_manual_setup_reopens_both(self):
        needs = {"admin_windows": True}
        for permanent in (False, True):
            with self.subTest(permanent=permanent):
                flow = self.flow("windows")
                flow.reopen()
                flow.admin_shown()
                if permanent:
                    flow.skip("admin_windows")
                else:
                    flow.defer_admin()
                self.assertIsNone(flow.view(needs))
                self.assertEqual("admin_windows" in self.record.skipped, permanent)
                flow.reopen()
                self.assertEqual(flow.view(needs).key, "admin_windows")

    def test_run_setup_again_shows_optional_and_skipped_steps(self):
        flow = self.flow("windows")
        flow.skip("firewall")
        self.record.mark_asked("admin_windows")
        needs = {"firewall": True, "admin_windows": True, "pair": False}
        self.assertIsNone(flow.view(needs))
        flow.reopen()
        self.assertEqual(flow.view(needs).key, "firewall")
        self.assertEqual(self.flow("windows").view(needs).key, "firewall")

    def test_finishing_a_reopened_setup_closes_it_again(self):
        flow = self.flow("windows")
        flow.reopen()
        needs = {"firewall": True, "pair": False}
        self.assertEqual(flow.view(needs).key, "firewall")
        needs["firewall"] = False
        self.assertIsNone(flow.view(needs))
        needs["firewall"] = True
        self.assertIsNone(self.flow("windows").view(needs))

    def test_skip_setup_skips_every_remaining_step(self):
        flow = self.flow()
        needs = {"accessibility": True, "input_monitoring": True, "pair": True}
        flow.skip_all(needs)
        self.assertIsNone(flow.view(needs))
        self.assertEqual(set(json.loads(first_setup.record_path(self.settings).read_text())["skipped"]),
                         {"accessibility", "input_monitoring", "pair"})

    def test_unknown_keys_and_platforms_are_ignored(self):
        self.assertIsNone(self.flow("ios").view({"pair": True}))
        view = self.flow("linux").view({"portal": False, "pair": True, "firewall": True})
        self.assertEqual((view.key, view.total), ("pair", 1))

    def test_an_unreadable_record_starts_fresh(self):
        first_setup.record_path(self.settings).write_text("{not json")
        view = self.flow().view({"pair": True})
        self.assertEqual(view.key, "pair")

    def test_a_record_with_wrong_types_starts_fresh(self):
        first_setup.record_path(self.settings).write_text(json.dumps({"skipped": "pair", "reopened": "yes"}))
        record = first_setup.SetupRecord(first_setup.record_path(self.settings))
        self.assertEqual((record.skipped, record.reopened), (frozenset(), False))

    def test_a_one_time_request_is_remembered_across_launches_and_reopening(self):
        self.record.mark_asked("screen_recording")
        flow = self.flow()
        flow.reopen()
        flow.skip("pair")
        record = first_setup.SetupRecord(first_setup.record_path(self.settings))
        self.assertEqual(record.asked, frozenset({"screen_recording"}))

    def test_every_step_has_a_title_and_marked_text(self):
        for platform, keys in first_setup.STEPS.items():
            for key in keys:
                self.assertIn(key, first_setup.TITLES, f"{platform} {key}")

    def test_mac_post_event_is_required_and_ordered_after_accessibility(self):
        self.assertIn("post_event", first_setup.REQUIRED)
        steps = first_setup.STEPS["macos"]
        self.assertLess(steps.index("accessibility"), steps.index("post_event"))
        self.assertLess(steps.index("post_event"), steps.index("input_monitoring"))
        flow = self.flow("macos")
        view = flow.view({"accessibility": False, "post_event": True,
                          "input_monitoring": False, "pair": False})
        self.assertEqual((view.key, view.number, view.total, view.required), ("post_event", 1, 1, True))
        flow.skip("post_event")
        self.assertIsNone(flow.view({"accessibility": False, "post_event": True,
                                     "input_monitoring": False, "pair": False}))

    def test_stale_permission_tracks_earlier_grant_and_user_report(self):
        self.assertFalse(self.record.is_stale("system_audio", granted=False))
        self.record.mark_stale("system_audio")
        reloaded = first_setup.SetupRecord(first_setup.record_path(self.settings))
        self.assertTrue(reloaded.is_stale("system_audio", granted=False))
        self.assertFalse(reloaded.is_stale("system_audio", granted=True))
        reloaded.mark_granted("system_audio")
        after_fix = first_setup.SetupRecord(first_setup.record_path(self.settings))
        self.assertNotIn("system_audio", after_fix.stale_claimed)
        self.assertIn("system_audio", after_fix.granted)
        self.assertTrue(after_fix.is_stale("system_audio", granted=False))
        self.assertFalse(after_fix.is_stale("system_audio", granted=True))


if __name__ == "__main__":
    unittest.main()
