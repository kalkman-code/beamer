"""The real shortcut owner keeps authority through card and page navigation."""

import unittest

from mac_app.tests import test_profiles_page as fixture
from mac_app.tests.design_offscreen import settle
import settings_ledger
from row_controls import detach


class ShortcutOwnerJourneyTests(unittest.TestCase):
    release_windows = fixture.ProfilePage.release_windows
    shell_windows = fixture.ProfilePage.shell_windows
    setUp = fixture.ProfilePage.setUp
    build = fixture.ProfilePage.build
    desk = fixture.ProfilePage.desk

    def test_remote_off_and_conflict_visibility_survives_fold_and_navigation(self):
        control = self.desk(enabled=True)
        content = control.shortcut_module.view
        detach(content)
        section = settings_ledger.CapabilitySection(
            "Keyboard shortcut", "Synthetic fold around the real shortcut owner.",
            "shortcut-owner", content, lambda: "Ready", attached=True)
        well = control.crossing_page.shortcut_well
        # The Grouped Crossing page keeps the shortcut well mounted and fades it while the shortcut
        # is off; only another computer's view hides it.
        for remote, shortcut, conflict, hidden in (
                (True, True, "", True), (False, False, "", False),
                (False, False, "Synthetic shortcut conflict", False),
                (False, True, "", False)):
            with self.subTest(remote=remote, shortcut=shortcut, conflict=conflict):
                control.viewed_machine = fixture.BEE if remote else self.own
                control.method_boxes["shortcut"].value = shortcut
                control._trigger_conflict = conflict
                control._show_profiles()
                self.assertEqual(content.isHidden(), hidden)
                if not remote:
                    self.assertEqual(well.view.alphaValue(), 1.0 if shortcut else 0.65)
                for _ in range(200):
                    section.set_open(False)
                    section.set_open(True)
                    section.refresh()
                    self.assertEqual(content.isHidden(), hidden)
                    if hidden:
                        self.assertFalse(section.is_open)
                        self.assertIsNone(section.inline_control)
                        self.assertTrue(all(child.isHiddenOrHasHiddenAncestor()
                                            for child in content.subviews()))
                for page in ("app", "crossing", "features", "crossing"):
                    control._select_page(page)
                    for extras in (True, False):
                        control.crossing_page.show_extras(extras)
                        control._show_profiles()
                        section.set_open(True)
                        settle(control.window)
                        self.assertEqual(content.isHidden(), hidden)
                if not hidden:
                    self.assertTrue(section.is_open or section.inline_control is not None)
        self.assertFalse(control.window.isVisible())
