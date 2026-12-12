"""Pure catalogue grouping and filter rules for the macOS Design picker."""

import unittest

import pages


class FamilyPickerRulesTests(unittest.TestCase):
    def test_picker_exposes_nineteen_families_including_dissolve(self):
        cards = pages.family_cards()
        self.assertEqual(len(cards), 19)
        self.assertIn("Dissolve", {name for name, _category, _styles in cards})

    def test_category_filter_and_search_compose(self):
        cards = pages.family_cards()
        names = [name for name, _category, _styles in
                 pages.filter_family_cards(cards, "Comic & Arcade", "")]
        self.assertTrue(names)
        self.assertEqual([name for name, _category, _styles in
                          pages.filter_family_cards(cards, "All", "lightning")],
                         ["Lightning hop"])

    def test_favourites_filter_keeps_only_saved_families(self):
        cards = pages.family_cards()
        favourites = pages.filter_family_cards(cards, "Favourites", favourites={"Bubble"})
        self.assertEqual([name for name, _category, _styles in favourites], ["Bubble"])
