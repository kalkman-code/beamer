"""Building the settings window and changing the Crossing profile order no other window in.

The Windows app opened a stray top-level window for every widget shown before a layout adopted it.
AppKit views cannot do that, so this checks the windows themselves: after the build and after five
profile changes, no window but the settings window exists or is on screen. Run in its own process;
like test_profiles_page it never orders a window onto the screen.
"""

import unittest

from test_crossing_page_machines import Page, kvm_bridge_app
import test_profiles_page as profile_page  # a module, so its tests are not collected here too
from core import crossing_state, profiles


class StrayWindowTests(Page):
    desk = profile_page.ProfilePage.desk

    def windows(self):
        app = kvm_bridge_app.AppKit.NSApplication.sharedApplication()
        return {int(window.windowNumber()): window for window in app.windows()}

    def test_build_and_five_profile_changes_order_no_other_window_in(self):
        window = self.desk(enabled=True)
        window._profile_event(crossing_state.new_profile, "Sofa")
        window._select_page("overview")
        page = window.overview_page
        sofa = next(item["id"] for item in profiles.profile_list(self.store.current()) if item["name"] == "Sofa")
        built = self.windows()
        own = int(window.window.windowNumber())
        self.assertEqual([number for number, w in built.items() if number != own and w.isVisible()], [])
        target = sofa
        for _turn in range(5):
            profile_page.switch_profile(page, target)
            self.assertEqual(self.store.current()["crossing_desk"]["active"]["value"], target)
            target = profiles.DESK_ID if target == sofa else sofa
            for later in self.later[:]:
                self.later.remove(later)
                later()
            now = self.windows()
            self.assertEqual(sorted(set(now) - set(built)), [], "a profile change created a window")
            self.assertEqual([number for number, w in now.items() if number != own and w.isVisible()], [])


if __name__ == "__main__":
    unittest.main()
