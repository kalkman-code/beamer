"""Offscreen native Qt Design library checks in a separate process."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(1, str(Path(__file__).resolve().parents[2]))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from core import design_presets as presets
from design_library import Flow, LibraryDialog
from PySide6.QtTest import QTest


class DesignLibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve())
        self.values = dict(glow_style="glow", glow_colour="custom:0:#336699", effect_pace=1.,
                           effect_size_fraction=.045, effect_length="normal", effect_size="medium",
                           shortcut_arrival_style="match", frame_rate="quarter", shortcut_arrival=False)
        self.commits, self.locked = [], False
        def commit(values):
            self.commits.append(dict(values))
            self.values.update({key: values[key] for key in presets.SETTING_KEYS})
            return True
        self.flow = Flow(Path(self.directory.name) / "library", lambda: dict(self.values), commit,
                         lambda: self.locked, lambda colour: ["#336699"])
        self.dialog = LibraryDialog(None, self.flow, "Synthetic backend unavailable")

    def tearDown(self):
        self.dialog.close()
        self.dialog.deleteLater()
        self.app.processEvents()
        self.directory.cleanup()

    def selected(self, name="Quiet", author=None):
        entry = self.flow.save(name, author)
        self.dialog.refresh(entry["id"])
        return entry

    def test_empty_and_selected_states_are_explicit(self):
        self.assertFalse(self.dialog.buttons["Apply"].isEnabled())
        self.assertFalse(self.dialog.buttons["Undo"].isEnabled())
        self.assertIn("No saved designs", self.dialog.metadata.text())
        self.selected()
        self.assertTrue(self.dialog.buttons["Apply"].isEnabled())
        self.assertIsNotNone(self.dialog.preview)
        self.assertIsNone(self.dialog.preview.playing_since)
        self.assertEqual(self.commits, [])

    def test_window_is_as_tall_as_what_it_shows_and_empty_lines_take_no_room(self):
        # At a fixed 620 by 720 an empty library was a mostly blank window.
        self.dialog.show()
        self.app.processEvents()
        empty = self.dialog.height()
        self.assertLess(empty, 480)
        self.assertTrue(self.dialog.details.isHidden())
        self.assertTrue(self.dialog.error.isHidden())
        self.assertTrue(self.dialog.choice.isHidden())
        self.assertFalse(self.dialog.metadata.isHidden())
        self.selected()
        self.app.processEvents()
        self.assertFalse(self.dialog.details.isHidden())
        self.assertGreater(self.dialog.height(), empty, 'The window grows to show the chosen design')
        self.assertLessEqual(self.dialog.height(), 720)
        self.locked = True
        self.dialog.action("Apply")
        self.assertFalse(self.dialog.error.isHidden())
        # The first row acts on the chosen design; adding a design and Close share the last row.
        tops = {name: button.mapTo(self.dialog, button.rect().topLeft()).y()
                for name, button in self.dialog.buttons.items()}
        self.assertEqual(len({tops[name] for name in ("Apply", "Undo", "Rename", "Export", "Remove")}), 1)
        self.assertEqual(tops["Save current"], tops["Import"])
        self.assertGreater(tops["Save current"], tops["Apply"])
        self.assertTrue(self.dialog.buttons["Save current"].isDefault())

    def test_hostile_metadata_is_plain_and_long_title_wraps(self):
        name = "<b>" + "W" * 57 + "</b>"
        self.assertEqual(len(name), 64)
        self.selected(name, "<img src=example.invalid>")
        self.assertIn(name, self.dialog.metadata.text())
        self.assertEqual(self.dialog.metadata.textFormat(), Qt.TextFormat.PlainText)
        self.assertTrue(self.dialog.metadata.wordWrap())
        self.assertFalse(self.dialog.metadata.openExternalLinks())
        self.assertEqual(self.commits, [])

    def test_import_previews_without_committing(self):
        value = presets.from_settings(self.values, "Imported")
        path = Path(self.directory.name) / "import.beamerdesign"
        presets.write_file(path, value, licence="CC0-1.0")
        with patch("design_library.QFileDialog.getOpenFileName", return_value=(str(path), "")):
            self.dialog.action("Import")
        self.assertIn("Imported", self.dialog.metadata.text())
        self.assertEqual(self.commits, [])

    def test_follow_lock_disables_apply_but_keeps_import_and_save(self):
        self.locked = True
        self.selected()
        self.assertFalse(self.dialog.buttons["Apply"].isEnabled())
        self.assertTrue(self.dialog.buttons["Import"].isEnabled())
        self.assertTrue(self.dialog.buttons["Save current"].isEnabled())
        self.dialog.action("Apply")
        self.assertIn("Choose None in Match design with", self.dialog.error.text())
        self.assertEqual(self.commits, [])

    def test_apply_then_undo_restores_design_and_keeps_machine_policy(self):
        entry = self.selected()
        entry["preset"]["design"]["pace"] = 1.7
        self.dialog.entry = entry
        self.dialog.action("Apply")
        self.assertEqual(self.values["effect_pace"], 1.7)
        self.assertTrue(self.dialog.buttons["Undo"].isEnabled())
        self.values["frame_rate"] = "half"
        self.dialog.action("Undo")
        self.assertEqual(self.values["effect_pace"], 1.)
        self.assertEqual(self.values["frame_rate"], "half")
        self.assertEqual(len(self.commits), 2)

    def test_apply_click_fixes_every_shuffle_dimension_and_undo_restores_them(self):
        from core import surprise

        original = dict(surprise_style=True, surprise_colour=True,
                        surprise_size=True, surprise_length=True,
                        surprise_style_pool="selected", surprise_styles=["beam", "glow"])
        self.values.update(original)
        self.selected()
        self.dialog.show()
        self.app.processEvents()
        QTest.mouseClick(self.dialog.buttons["Apply"], Qt.MouseButton.LeftButton)
        self.app.processEvents()
        for key in ("surprise_style", "surprise_colour", "surprise_size", "surprise_length"):
            self.assertFalse(self.values[key], key)
        for _ in range(5):
            self.assertEqual(surprise.roll(self.values, ("#336699",)), {})
        self.assertTrue(self.dialog.buttons["Undo"].isEnabled())
        QTest.mouseClick(self.dialog.buttons["Undo"], Qt.MouseButton.LeftButton)
        self.app.processEvents()
        for key, value in original.items():
            self.assertEqual(self.values[key], value, key)

    def test_unbroken_64_char_name_and_80_char_creator_wrap_with_no_horizontal_scroll(self):
        name = "W" * 64
        creator = "C" * 80
        self.selected(name, creator)
        self.dialog.show()
        self.app.processEvents()
        hbar = self.dialog.scroll.horizontalScrollBar()
        self.assertLessEqual(self.dialog.width(), 640)
        self.assertEqual(self.dialog.scroll.horizontalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.assertFalse(hbar.isVisible())
        self.assertEqual(hbar.maximum(), 0)
        self.assertLessEqual(self.dialog.metadata.width(), self.dialog.scroll.viewport().width())
        self.assertIn(name, self.dialog.metadata.text())
        self.assertIn(creator, self.dialog.metadata.text())

    def test_escape_and_ctrl_w_close_without_committing(self):
        self.selected("Quiet", "Creator")
        for key, mods in ((Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier),
                          (Qt.Key.Key_W, Qt.KeyboardModifier.ControlModifier)):
            with self.subTest(key=key):
                self.dialog.show()
                self.app.processEvents()
                QTest.keyClick(self.dialog, key, mods)
                self.app.processEvents()
                self.assertFalse(self.dialog.isVisible())
                self.assertEqual(self.commits, [])

    def test_keyboard_walk_and_accessible_names_cover_all_controls(self):
        from PySide6.QtGui import QAccessible
        from PySide6.QtWidgets import QAbstractButton, QComboBox, QWidget

        self.selected("Walkable", "Author")
        self.dialog.show()
        self.app.processEvents()
        for widget in self.dialog.findChildren(QWidget):
            if not widget.isVisible():
                continue
            if isinstance(widget, (QAbstractButton, QComboBox)) or widget is self.dialog.scroll:
                iface = QAccessible.queryAccessibleInterface(widget)
                self.assertIsNotNone(iface)
                self.assertTrue((iface.text(QAccessible.Text.Name) or "").strip(), type(widget).__name__)
        self.dialog.choice.setFocus()
        self.app.processEvents()
        visited = set()
        for _ in range(20):
            focused = QApplication.focusWidget()
            if focused is not None:
                visited.add(focused)
                QTest.keyClick(focused, Qt.Key.Key_Tab)
                self.app.processEvents()
        self.assertIn(self.dialog.choice, visited)
        self.assertIn(self.dialog.buttons["Apply"], visited)
        self.assertIn(self.dialog.buttons["Close"], visited)

    def test_live_appearance_switch_invalidates_library_preview(self):
        import theme

        self.selected("Themed", "Author")
        self.dialog.show()
        self.app.processEvents()
        self.dialog.preview.grab()
        before = self.dialog.preview._image
        self.assertIsNotNone(before)
        was_dark = theme.is_dark()
        try:
            theme.set_dark(not was_dark)
            theme.apply_window_appearance(self.dialog)
            self.app.processEvents()
            self.assertIsNot(self.dialog.preview._image, before)
        finally:
            theme.set_dark(was_dark)
            theme.apply_window_appearance(self.dialog)


if __name__ == "__main__":
    unittest.main()
