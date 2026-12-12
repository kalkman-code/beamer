import unittest

from core.row_descriptions import DESCRIPTIONS, OPTION_PILL_SIZE, description_for


class RowDescriptionTests(unittest.TestCase):
    def test_authored_row_descriptions_are_about_five_words(self):
        for key, description in DESCRIPTIONS.items():
            with self.subTest(key=key):
                self.assertGreaterEqual(len(description.split()), 4)
                self.assertLessEqual(len(description.split()), 6)
        self.assertEqual(description_for("input-sources", "Old description"),
                         "Separate keyboard and pointer sources.")
        self.assertEqual(OPTION_PILL_SIZE, (160, 48))

    def test_audio_copy_and_unknown_descriptions_are_preserved(self):
        text = "Choose apps, a paired destination and local headphones."
        self.assertEqual(description_for("audio", text), text)
        self.assertEqual(description_for("future", text), text)

    def test_user_facing_spelling_is_british(self):
        descriptions = " ".join(DESCRIPTIONS.values())
        self.assertIn("colours", descriptions)
        self.assertIn("recognised", descriptions)
        self.assertIn("behaviour", descriptions)
        self.assertNotIn("colors", descriptions)
        self.assertNotIn("recognized", descriptions)
        self.assertNotIn("behavior", descriptions)


if __name__ == "__main__":
    unittest.main()
