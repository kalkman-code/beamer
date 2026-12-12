"""A fitted MenuChoice is as wide as its longest title (Russian "Повышенная читаемость" was elided)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import widgets


class MenuChoiceFitTests(unittest.TestCase):
    CHOICES = [("default", "Beamer (Vernier)"), ("system", "Системный шрифт"), ("readable", "Повышенная читаемость")]

    def test_fit_text_grows_to_the_longest_title(self):
        fitted = widgets.MenuChoice(self.CHOICES, width=160, fit_text=True)
        plain = widgets.MenuChoice(self.CHOICES, width=160)
        self.assertGreaterEqual(fitted.width_limit.constant(), fitted.widest_title() + 36)
        self.assertGreater(fitted.width_limit.constant(), plain.width_limit.constant())

    def test_fit_text_never_narrows_below_the_requested_width(self):
        fitted = widgets.MenuChoice([("a", "Aa")], width=160, fit_text=True)
        self.assertEqual(fitted.width_limit.constant(), 160)

    def test_refit_measures_again_in_a_new_face(self):
        # A live switch to a wider face truncated the title in the width measured in the old one.
        fitted = widgets.MenuChoice(self.CHOICES, width=160, fit_text=True)
        wider = fitted.popup.font().fontWithSize_(fitted.popup.font().pointSize() * 1.5)
        fitted.popup.setFont_(wider)
        fitted.popup.refresh_fonts()
        self.assertGreaterEqual(fitted.width_limit.constant(), fitted.widest_title() + 36)

    def test_an_unfitted_choice_keeps_its_width(self):
        plain = widgets.MenuChoice(self.CHOICES, width=160)
        plain.popup.refresh_fonts()
        self.assertEqual(plain.width_limit.constant(), 160)


if __name__ == "__main__":
    unittest.main()
