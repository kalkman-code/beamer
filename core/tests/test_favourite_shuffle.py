import random
import unittest

from core import design_browser as browser, surprise


GROUPS = (("Two portals", (("two_portals", "Two portals", "Signature"),)),
          ("Selvedge", (("thread", "Thread", "Quiet"), ("weave", "Weave", "Medium"),
                        ("jacquard", "Jacquard", "Showpiece"))),
          ("Other", (("rocket", "Rocket", "Quiet"),)),
          ("Simple", (("none", "None", ""), ("match", "Same as crossing", ""))))


class FavouriteShuffleTests(unittest.TestCase):
    def test_seeded_playlist_shuffles_only_its_families_and_intensities(self):
        favourites = browser.family_names(GROUPS, browser.read({}, "crossing"))
        styles = browser.playlist_styles(GROUPS, favourites)
        self.assertEqual(styles, ["two_portals", "thread", "weave", "jacquard"])
        values = browser.shuffle_values(True, styles)
        choices = {surprise.roll(values, (), rng=random.Random(seed))["glow_style"] for seed in range(100)}
        self.assertEqual(choices, set(styles))
        self.assertEqual(values["surprise_style_pool"], "selected")

    def test_empty_favourites_never_fall_back_to_the_whole_catalogue(self):
        styles = browser.playlist_styles(GROUPS, set())
        self.assertEqual(styles, [])
        values = browser.shuffle_values(True, styles)
        self.assertNotIn("glow_style", surprise.roll(values, ()))

    def test_shortcut_placeholders_are_not_shuffle_designs(self):
        self.assertEqual(browser.playlist_styles(GROUPS, {"Simple", "Other"}), ["rocket"])

    def test_untranslated_ids_survive_localised_family_names(self):
        groups = (("Lisière", GROUPS[1][1]),)
        self.assertEqual(browser.playlist_styles(groups, {"Lisière"}), ["thread", "weave", "jacquard"])

    def test_unrelated_design_edits_preserve_the_selected_playlist(self):
        styles = ["two_portals", "thread"]
        saved = browser.shuffle_values(True, styles)
        restored = browser.shuffle_values(True, saved["surprise_styles"])
        self.assertEqual(restored, saved)
        self.assertEqual(browser.shuffle_values(False, styles)["surprise_style_pool"], "selected")

    def test_general_shuffle_retains_its_whole_catalogue_behaviour(self):
        values = browser.shuffle_values(True, None, ["thread"])
        self.assertEqual(values["surprise_style_pool"], "all")
        self.assertTrue(all(values[key] for key in ("surprise_style", "surprise_colour",
                                                    "surprise_size", "surprise_length")))
