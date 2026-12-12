import unittest

from core import feature_panels


class SettingsRowContractTests(unittest.TestCase):
    def test_repeated_row_labels_ignore_case_trailing_here_and_punctuation(self):
        self.assertTrue(feature_panels.is_repeated_row_label("Allow routed keys here.", "Allow routed keys"))
        self.assertTrue(feature_panels.is_repeated_row_label("Media keys", "Media keys"))
        self.assertTrue(feature_panels.is_repeated_row_label("A row description.", "A row description"))
        self.assertFalse(feature_panels.is_repeated_row_label("Media key behaviour", "Media keys"))

    def test_unavailable_beam_rows_are_filtered_as_a_pair(self):
        panels = (("beam-library", "Library"), ("beam-draft", "Draft"), ("media-keys", "Media keys"))
        self.assertEqual(feature_panels.available_panels(panels, beam_actions_available=False),
                         (panels[2],))
        self.assertEqual(feature_panels.available_panels(panels, beam_actions_available=True), panels)

    def test_build_unavailable_panel_is_removed(self):
        panels = (("vm-display", "VM screen"), ("crossing-ways", "Crossing ways"))
        self.assertEqual(feature_panels.available_panels(
            panels, beam_actions_available=True, unavailable_keys={"vm-display"}), (panels[1],))

    def test_shared_setting_titles_and_defaults(self):
        self.assertEqual(feature_panels.SETTING_ROWS["colour-palette"]["title"], "Colours")
        self.assertEqual(feature_panels.SETTING_ROWS["file-sending"]["title"], "Sending")
        self.assertEqual(feature_panels.SETTING_ROWS["file-receiving"]["title"], "Receiving")
        self.assertEqual(feature_panels.SETTING_ROWS["media-keys"]["default"], "local")

if __name__ == "__main__":
    unittest.main()
