"""Native AppKit Design library checks in a separate process."""

import logging
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(1, str(Path(__file__).resolve().parents[2]))

import AppKit
from core import design_presets as presets
from core.design_library_flow import Flow
import design_library


class DesignLibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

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
        self.host = SimpleNamespace(logger=logging.getLogger("synthetic-design-library"),
            window=AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                ((0, 0), (640, 760)), AppKit.NSWindowStyleMaskTitled, AppKit.NSBackingStoreBuffered, False))
        self.host.window.setReleasedWhenClosed_(False)
        self.sheet = design_library.LibrarySheet.alloc().initWithHost_flow_capability_(
            self.host, self.flow, "Synthetic backend unavailable")

    def tearDown(self):
        self.sheet.close()
        self.sheet.window.owner = None
        self.sheet.window.close()
        self.host.window.close()
        self.directory.cleanup()

    def selected(self, name="Quiet", author=None):
        entry = self.flow.save(name, author)
        self.sheet.refresh(entry["id"])
        return entry

    def test_empty_then_selected_state_does_not_apply(self):
        self.assertFalse(self.sheet.buttons["Apply"].view.isEnabled())
        self.assertFalse(self.sheet.buttons["Undo"].view.isEnabled())
        self.assertIn("No saved designs", self.sheet.metadata.view.stringValue())
        self.selected()
        self.assertTrue(self.sheet.buttons["Apply"].view.isEnabled())
        self.assertEqual(len(self.sheet.preview_host.arrangedSubviews()), 1)
        self.assertIsNone(self.sheet.preview_host.arrangedSubviews()[0].playing_since)
        self.assertEqual(self.commits, [])

    def test_hostile_metadata_is_literal_and_maximum_title_wraps(self):
        name = "<b>" + "W" * 57 + "</b>"
        self.assertEqual(len(name), 64)
        hostile_author = "<img src=example.invalid>"
        author = hostile_author + "A" * (80 - len(hostile_author))
        self.selected(name, author)
        self.assertIn(name, self.sheet.metadata.view.stringValue())
        self.assertIn(author, self.sheet.metadata.view.attributedStringValue().string())
        self.assertTrue(self.sheet.metadata.wrap)
        self.assertTrue(self.sheet.metadata.view.cell().wraps())
        self.assertIsInstance(self.sheet.window.contentView(), AppKit.NSScrollView)
        self.assertFalse(self.sheet.window.contentView().hasHorizontalScroller())
        self.assertEqual(self.commits, [])

    def test_selection_and_preview_expose_accessible_names(self):
        self.assertEqual(self.sheet.choice.accessibilityLabel(), "Saved design")
        self.assertTrue(self.sheet.window.autorecalculatesKeyViewLoop())
        self.assertEqual(self.sheet.window.initialFirstResponder(), self.sheet.choice)
        entry = self.selected("Quiet")
        preview = self.sheet.preview_host.arrangedSubviews()[0]
        self.assertTrue(preview.isAccessibilityElement())
        self.assertEqual(preview.accessibilityRole(), AppKit.NSAccessibilityImageRole)
        self.assertEqual(preview.accessibilityLabel(),
                         "Still preview of selected crossing design")
        self.assertEqual(self.sheet.choice.titleOfSelectedItem(), "Quiet")
        self.assertEqual(self.flow.library.get(entry["id"])["preset"]["name"], "Quiet")

    def test_import_previews_without_committing(self):
        value = presets.from_settings(self.values, "Imported")
        path = Path(self.directory.name) / "import.beamerdesign"
        presets.write_file(path, value, licence="CC0-1.0")
        panel = Mock()
        panel.URL.return_value = SimpleNamespace(path=lambda: str(path))
        panel.beginSheetModalForWindow_completionHandler_.side_effect = lambda window, callback: callback(AppKit.NSModalResponseOK)
        with patch.object(design_library.AppKit, "NSOpenPanel", SimpleNamespace(openPanel=lambda: panel)):
            self.sheet.action("Import")
        self.assertIn("Imported", self.sheet.metadata.view.stringValue())
        self.assertEqual(self.commits, [])

    def test_follow_lock_keeps_save_and_import_but_prevents_apply(self):
        self.assertIn("available offline", self.sheet.follow_note.view.stringValue())
        self.locked = True
        self.selected()
        self.assertIn("Choose None in Match design with", self.sheet.follow_note.view.stringValue())
        self.assertFalse(self.sheet.buttons["Apply"].view.isEnabled())
        self.assertTrue(self.sheet.buttons["Save current"].view.isEnabled())
        self.assertTrue(self.sheet.buttons["Import"].view.isEnabled())
        self.sheet.guard(lambda: self.sheet.action("Apply"))
        self.assertIn("Choose None in Match design with", self.sheet.error.view.stringValue())
        self.assertEqual(self.commits, [])
        self.locked = False
        self.sheet.refresh()
        self.assertIn("available offline", self.sheet.follow_note.view.stringValue())
        self.assertTrue(self.sheet.buttons["Apply"].view.isEnabled())

    def test_button_rows_use_responsive_rows_and_embedded_escape_restores_focus(self):
        import widgets

        self.assertEqual(len(self.sheet.button_rows), 3)
        for row in self.sheet.button_rows:
            self.assertIsInstance(row, widgets.ResponsiveRow)
        trigger = widgets.Button("Saved designs…", self.sheet, "act:", scale="small")
        host_view = widgets.stack(spacing=8)
        host = SimpleNamespace(
            logger=self.host.logger,
            window=self.host.window,
            design_library_host=host_view,
            saved_designs_button=trigger,
        )
        embedded = design_library.LibrarySheet.alloc().initWithHost_flow_capability_embedded_(
            host, self.flow, "Synthetic", True)
        content = self.host.window.contentView()
        content.addSubview_(trigger.view)
        content.addSubview_(host_view)
        widgets.add(host_view, embedded.body)
        try:
            self.host.window.makeFirstResponder_(embedded.buttons["Close"].view)
            embedded.body.cancelOperation_(None)
            self.assertTrue(host_view.isHidden())
            self.assertEqual(self.host.window.firstResponder(), trigger.view)
        finally:
            self.host.window.makeFirstResponder_(None)
            host_view.removeFromSuperview()
            trigger.view.removeFromSuperview()

    def test_apply_then_undo_preserves_machine_policy(self):
        entry = self.selected()
        entry["preset"]["design"]["pace"] = 1.7
        self.sheet.entry = entry
        self.sheet.action("Apply")
        self.assertEqual(self.values["effect_pace"], 1.7)
        self.assertTrue(self.sheet.buttons["Undo"].view.isEnabled())
        self.values["frame_rate"] = "half"
        self.sheet.action("Undo")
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
        self.sheet.buttons["Apply"].view.performClick_(None)
        for key in ("surprise_style", "surprise_colour", "surprise_size", "surprise_length"):
            self.assertFalse(self.values[key], key)
        for _ in range(5):
            self.assertEqual(surprise.roll(self.values, ("#336699",)), {})
        self.assertTrue(self.sheet.buttons["Undo"].view.isEnabled())
        self.sheet.buttons["Undo"].view.performClick_(None)
        for key, value in original.items():
            self.assertEqual(self.values[key], value, key)
        self.assertFalse(self.host.window.isVisible())
        self.assertFalse(self.sheet.window.isVisible())

    def test_escape_and_command_w_close_the_sheet(self):
        with patch.object(self.sheet, "close") as close:
            self.sheet.window.cancelOperation_(None)
            self.sheet.window.performClose_(None)
            event = SimpleNamespace(charactersIgnoringModifiers=lambda: "w",
                                    modifierFlags=lambda: AppKit.NSEventModifierFlagCommand)
            self.assertTrue(self.sheet.window.performKeyEquivalent_(event))
            self.assertEqual(close.call_count, 3)

    def test_close_ends_the_parent_sheet_session(self):
        native = self.sheet.window
        window, parent = Mock(), Mock()
        window.sheetParent.return_value = parent
        try:
            self.sheet.window = window
            self.sheet.close()
            parent.endSheet_.assert_called_once_with(window)
            window.orderOut_.assert_called_once_with(None)
        finally:
            self.sheet.window = native


if __name__ == "__main__":
    unittest.main()
