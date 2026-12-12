"""ACCESS keyboard and accessibility copy must work in every shipped catalogue."""

import string
import unittest

from core import i18n


MESSAGES = (
    "Arrow keys select an edge third, saved zone, corner or notch without saving. Shift and arrows adjust the end by one percent; Option and arrows adjust the start. Control and arrows choose a path segment. Control and Return add the next edge. Space or Return applies the current tool. Page Up and Page Down choose a display. Escape cancels the draft.",
    "Draft segment {number} of {count}: {side}, {start} to {end} percent. Press Return to apply.",
    "{side} edge, third {number}",
    "{side} {start} to {end} percent",
    "Saved zone {number}: {path}",
    "The selected zone changed. Select it again before saving.",
    "Time window start",
    "Time window end",
    "Computer name",
    "Selected computer: {name}",
    "Recording. Escape cancels; Tab moves to the next control.",
    "Press Space or Enter, then a key combination. Escape cancels; Tab moves to the next control.",
    "Apply range",
    "Apply the selected action between the start and end positions.",
    "{display}. {selection}. Arrows choose an edge third, corner or saved zone. Page Up and Page Down choose a display. Tab reaches the action controls. For a precise edge range, Tab to Zone start and Zone end, then Apply range.",
    "Read-only.",
    "Enter applies the selected action. In Erase mode, Enter removes the selection. In Reset mode, Enter resets this display to automatic crossings.",
    "Zone start (%)",
    "Zone end (%)",
    "Position along the selected edge, from 0 to 100 percent.",
    "Zone end must be after zone start.",
    "No selection",
    "{edge}, {start} to {end} percent",
)


class AccessTranslations(unittest.TestCase):
    def test_instructions_name_the_translated_controls(self):
        mode_help = MESSAGES[16]
        range_help = MESSAGES[14]
        for code in i18n.LANGUAGES:
            catalogue = i18n.load(code)
            for label in ("Erase", "Reset"):
                with self.subTest(language=code, control=label):
                    self.assertIn(catalogue.gettext(label), catalogue.gettext(mode_help))
            for label in ("Zone start (%)", "Zone end (%)", "Apply range"):
                with self.subTest(language=code, control=label):
                    self.assertIn(catalogue.gettext(label).removesuffix(" (%)"),
                                  catalogue.gettext(range_help))

    def test_every_shipped_language_translates_access_copy_at_runtime(self):
        formatter = string.Formatter()
        for code in i18n.LANGUAGES:
            catalogue = i18n.load(code)
            for message in MESSAGES:
                with self.subTest(language=code, message=message):
                    translated = catalogue.gettext(message)
                    if code == i18n.SOURCE:
                        self.assertEqual(translated, message)
                    else:
                        self.assertNotEqual(translated, message)
                        self.assertTrue(translated.strip())
                    fields = {name for _, name, _, _ in formatter.parse(message) if name}
                    self.assertEqual(
                        {name for _, name, _, _ in formatter.parse(translated) if name}, fields)
                    translated.format(**dict.fromkeys(fields, "synthetic"))


if __name__ == "__main__":
    unittest.main()
