import unittest

from core import design_browser as browser


GROUPS = (("Deux portails", (("two_portals", "Portails", "Signature"),)),
          ("Lisière", (("thread", "Fil", "Quiet"), ("weave", "Tissu", "Medium"))),
          ("Light", (("glow", "Glow", "Quiet"),)))


class DesignBrowserTests(unittest.TestCase):
    def test_first_run_is_collapsed_with_two_favourites_in_any_language(self):
        state = browser.read({}, "crossing")
        self.assertFalse(state["expanded"])
        self.assertEqual(state["category"], "Favourites")
        self.assertEqual(browser.family_names(GROUPS, state), {"Deux portails", "Lisière"})

    def test_saved_empty_playlist_and_open_catalogue_win_over_defaults(self):
        saved = {browser.SETTING: {"crossing": {"expanded": True, "category": "All", "favourites": []}}}
        state = browser.read(saved, "crossing")
        self.assertEqual(state, {"expanded": True, "category": "All", "favourites": [], "seen_styles": []})
        self.assertEqual(browser.family_names(GROUPS, state), set())

    def test_saved_stars_round_trip_without_translated_names(self):
        state = browser.snapshot(GROUPS, "Physical & Craft", {"Lisière"}, True)
        self.assertEqual(state["favourites"], ["thread"])
        restored = browser.read({browser.SETTING: {"switch": state}}, "switch")
        self.assertEqual(browser.family_names(GROUPS, restored), {"Lisière"})
        self.assertEqual(restored["category"], "Physical & Craft")

    def test_unknown_or_malformed_preferences_do_not_break_the_catalogue(self):
        for saved in (None, [], "bad", {"crossing": []},
                      {"crossing": {"expanded": "yes", "category": [], "favourites": None}}):
            state = browser.read({browser.SETTING: saved}, "crossing")
            self.assertFalse(state["expanded"])
            self.assertEqual(state["category"], "Favourites")
        state = browser.read({browser.SETTING: {"crossing": {"favourites": [None, "gone", "weave"]}}}, "crossing")
        self.assertEqual(browser.family_names(GROUPS, state), {"Lisière"})

    def test_crossing_and_shortcut_preferences_are_independent(self):
        saved = {browser.SETTING: {"crossing": {"expanded": True, "category": "All", "favourites": []}}}
        self.assertEqual(browser.read(saved, "switch"), browser.read({}, "switch"))

    def test_reduced_catalogue_does_not_erase_unavailable_saved_stars(self):
        state = browser.read({}, "crossing")
        reduced = GROUPS[2:]
        saved = browser.snapshot(reduced, "All", browser.family_names(reduced, state), True,
                                 state["favourites"])
        restored = browser.read({browser.SETTING: {"crossing": saved}}, "crossing")
        self.assertEqual(browser.family_names(GROUPS, restored), {"Deux portails", "Lisière"})

    def test_explicit_unstar_removes_available_family_but_keeps_unavailable_stars(self):
        state = browser.read({}, "crossing")
        reduced = GROUPS[1:]
        saved = browser.snapshot(reduced, "Favourites", set(), True, state["favourites"])
        self.assertEqual(saved["favourites"], ["two_portals"])

    def test_featured_styles_prioritise_current_recent_and_favourites(self):
        featured = browser.featured_styles(GROUPS, "weave", {"Light"}, ("glow",), limit=4)
        self.assertEqual([entry[0] for entry in featured], ["weave", "glow", "two_portals", "thread"])

    def test_featured_styles_deduplicate_and_stay_inside_the_catalogue(self):
        featured = browser.featured_styles(GROUPS, "missing", {"Lisière"}, ("thread",), limit=4)
        self.assertEqual([entry[0] for entry in featured], ["thread", "two_portals", "glow"])

    def test_seen_new_styles_round_trip_in_the_local_browser_state(self):
        saved = browser.snapshot(GROUPS, "Favourites", {"Lisière"}, False,
                                 seen_styles=("thread", "thread", "missing"))
        restored = browser.read({browser.SETTING: {"crossing": saved}}, "crossing")
        self.assertEqual(restored["seen_styles"], ["thread", "missing"])


if __name__ == "__main__":
    unittest.main()
