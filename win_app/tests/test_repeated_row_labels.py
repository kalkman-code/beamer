import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QVBoxLayout, QWidget

import feature_ledger
from beam_page import BeamSettingsPage
from core.beam_store import BeamStore
from core.feature_panels import available_panels


class RepeatedRowLabelsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_repeated_caption_hides_and_keeps_the_control_accessible_name(self):
        root = QWidget()
        layout = QVBoxLayout(root)
        label = QLabel("Allow routed keys here.")
        control = QComboBox(root)
        label.setBuddy(control)
        layout.addWidget(label)
        layout.addWidget(control)
        capability = feature_ledger.Capability(
            "key-source", "Allow routed keys", root, lambda: "Off", "This computer",
            "Choose which computers may send routed keys to this computer.", "", lambda: "")

        feature_ledger.hide_repeated_row_labels(root, capability)

        self.assertTrue(label.isHidden())
        self.assertEqual(control.accessibleName(), "Allow routed keys here.")

    def test_beam_action_rows_follow_runtime_and_library_availability(self):
        rows = (("beam-library",), ("beam-draft",))
        unavailable = BeamSettingsPage(
            None, capture_available=False, capture_reason="Unavailable",
            preferences={}, on_preferences=lambda **_changes: True)
        unavailable.split_features(lambda: None, lambda: None)
        self.assertFalse(unavailable.actions_available)
        self.assertEqual(available_panels(rows, beam_actions_available=unavailable.actions_available), ())
        self.assertTrue(unavailable.execution_view.isHidden())

        with tempfile.TemporaryDirectory() as folder:
            store = BeamStore(Path(folder) / "beam.json", "AQEBAQEBAQEBAQEBAQEBAQ")
            available = BeamSettingsPage(
                store, capture_available=True, capture_reason="", preferences={},
                on_preferences=lambda **_changes: True,
                runtime=SimpleNamespace(local_set_id="", stop_all=lambda: None))
            available.split_features(lambda: None, lambda: None)
            self.assertTrue(available.actions_available)
            self.assertEqual(available_panels(rows, beam_actions_available=available.actions_available), rows)


if __name__ == "__main__":
    unittest.main()
