"""Keyboard editing uses the same saved-zone actions as the edge inspector."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))
import test_qt_edge_editor as fixture
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent


class ZoneKeyboardAccessTests(unittest.TestCase):
    setUpClass = classmethod(fixture.EdgeEditorTests.setUpClass.__func__)
    setUp = fixture.EdgeEditorTests.setUp
    save = fixture.EdgeEditorTests.save
    zone = fixture.EdgeEditorTests.zone

    def press(self, key):
        self.editor.canvas.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))

    def test_arrows_reach_every_edge_corner_and_physical_notch_without_saving(self):
        self.editor.display.setCurrentIndex(1)
        canvas = self.editor.canvas
        before = copy.deepcopy(self.document)
        visited = set()
        for _ in canvas._keyboard_targets():
            self.press(Qt.Key.Key_Right)
            visited.add(canvas._keyboard_target)
        self.assertEqual(visited, set(canvas._keyboard_targets()))
        self.assertEqual(self.document, before)
        self.assertIn(("feature", "notch"), visited)
        self.assertIn("Tab", canvas.accessibleDescription())

    def test_keyboard_selection_reaches_saved_zone_and_editing_preserves_other_zones(self):
        self.save({"version": 1, "zones": [self.zone("a", [.1, .3]), self.zone("b", [.7, .9])], "notches": []})
        self.press(Qt.Key.Key_End)
        self.assertEqual(self.editor.canvas.selected_zone, "b")
        self.editor.job.setCurrentIndex(self.editor.job.findData("next"))
        self.assertEqual([row["job"] for row in self.document["zones"]], [None, {"kind": "next"}])

    def test_existing_corner_keeps_its_saved_action_when_selected(self):
        corner = {"id": "corner", "computer": "local", "display": "1", "shape": "corner",
                  "corner": "top_left", "edge": "top", "path": [], "job": {"kind": "next"}}
        self.save({"version": 1, "zones": [corner], "notches": []})
        self.editor.canvas._select_keyboard_target(("feature", "top_left"))
        self.assertEqual(self.editor.canvas.selected_zone, "corner")
        self.assertEqual(self.editor.job.currentData(), "next")
        self.press(Qt.Key.Key_Return)
        self.assertEqual(self.document["zones"][0]["job"], {"kind": "next"})

    def test_keyboard_apply_and_erase_use_selected_third(self):
        self.press(Qt.Key.Key_Home)
        self.press(Qt.Key.Key_Return)
        self.assertEqual(self.document["zones"][0]["path"], [{"side": "top", "span": [0, 1 / 3]}])
        self.editor._set_mode("erase")
        self.press(Qt.Key.Key_Return)
        self.assertIsNone(self.editor.canvas.selected_part)
        self.assertTrue(all(row["job"] is None for row in self.document["zones"]))

    def test_clear_requires_activation_and_read_only_never_mutates(self):
        self.save({"version": 1, "zones": [self.zone("a", [.1, .3])], "notches": []})
        self.editor._set_mode("clear")
        self.press(Qt.Key.Key_Home)
        self.assertEqual(len(self.document["zones"]), 1)
        self.press(Qt.Key.Key_Return)
        self.assertEqual(self.document["zones"], [])
        self.context["read_only"] = True
        self.editor.refresh_context()
        self.assertFalse(self.editor.notch.isEnabled())
        before = copy.deepcopy(self.document)
        self.press(Qt.Key.Key_Home)
        self.press(Qt.Key.Key_Return)
        self.assertEqual(self.document, before)

    def test_page_down_selects_display_without_editing(self):
        self.context["atlas"] = {"local": {"displays": {"1": {}, "2": {}}}}
        self.editor.refresh_context()
        self.press(Qt.Key.Key_PageDown)
        self.assertEqual(self.editor.display.currentData()[0], "2")
        self.assertEqual(self.document["zones"], [])

    def test_precise_range_controls_apply_arbitrary_positions_without_dragging(self):
        self.press(Qt.Key.Key_Home)
        self.assertFalse(self.editor.precision_controls.isHidden())
        self.editor.range_start.setValue(17.25)
        self.editor.range_end.setValue(61.875)
        self.editor.apply_range.click()
        self.assertEqual(self.document["zones"][0]["path"], [{"side": "top", "span": [.1725, .61875]}])
        self.assertIn("17.25", self.editor.canvas.accessibleDescription())

    def test_invalid_precision_and_read_only_range_never_mutate(self):
        self.press(Qt.Key.Key_Home)
        self.editor.range_start.setValue(80)
        self.editor.range_end.setValue(20)
        self.editor.apply_range.click()
        self.assertEqual(self.document["zones"], [])
        self.assertFalse(self.editor.error.isHidden())
        self.editor.canvas.read_only = True
        self.editor.range_start.setValue(10)
        self.editor.range_end.setValue(20)
        self.editor.apply_range.click()
        self.assertEqual(self.document["zones"], [])

    def test_tab_is_not_consumed_and_escape_clears_selection(self):
        self.press(Qt.Key.Key_Home)
        event = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier)
        self.editor.canvas.keyPressEvent(event)
        self.assertFalse(event.isAccepted())
        self.editor._set_mode("erase")
        before = copy.deepcopy(self.document)
        self.press(Qt.Key.Key_Escape)
        self.assertIsNone(self.editor.canvas.selected_part)
        self.assertEqual(self.editor.canvas.tool, "select")
        self.assertEqual(self.editor._mode, "select")
        self.assertEqual(self.document, before)


if __name__ == "__main__":
    unittest.main()
