"""The What works where data and the feature pictures."""

import unittest

import AppKit

import feature_previews
import support_matrix


class SupportMatrixTests(unittest.TestCase):
    def test_every_row_answers_for_every_system(self):
        for title, states in support_matrix.MATRIX:
            with self.subTest(title):
                self.assertEqual(len(states), len(support_matrix.SYSTEMS))
                self.assertLessEqual(set(states), set(support_matrix.LABELS))

    def test_recorded_wayland_limits_are_shown(self):
        rows = dict(support_matrix.MATRIX)
        self.assertEqual(rows["Shortcut sends input away"][3], support_matrix.NO)
        self.assertEqual(rows["Shortcut brings input home"][3], support_matrix.YES)
        self.assertEqual(rows["Crossing animations"][3], support_matrix.NO)
        self.assertEqual(rows["Full-screen hold"][3], support_matrix.NO)

    def test_phone_note_does_not_claim_mobile_features_are_hidden(self):
        self.assertFalse(any("features are hidden" in line for line in support_matrix.DEVICE_ONLY))


class FeaturePictureTests(unittest.TestCase):
    def setUp(self):
        AppKit.NSApplication.sharedApplication()

    def test_named_features_have_a_described_picture_and_others_none(self):
        view = feature_previews.picture("clipboard")
        self.assertIn("Text and images you copy", str(view.accessibilityLabel()))
        self.assertIsNone(feature_previews.picture("support"))

    def test_narrow_picture_reserves_wrapped_caption_and_separate_machines(self):
        for key in feature_previews.PICTURES:
            view = feature_previews.picture(key)
            for width in (180, 240, 400, 640):
                with self.subTest(key=key, width=width):
                    view.setFrameSize_((width, 96))
                    view.layoutSubtreeIfNeeded()
                    bitmap = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
                    view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), bitmap)
                    self.assertIsNotNone(bitmap)
                    if key == "input-sources" and width == 180:
                        self.assertGreater(view.bounds().size.height, 96,
                                           "wrapped explanation needs more than one line")


if __name__ == "__main__":
    unittest.main()
