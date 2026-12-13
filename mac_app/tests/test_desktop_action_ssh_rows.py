"""Desktop action rows in the grouped Crossing page."""

import unittest

import AppKit
import widgets

from core.tests.phone_features import phone_features
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from mac_app.tests.design_offscreen import offscreen_control_window, settle


def shown(view):
    return not view.isHiddenOrHasHiddenAncestor() and view.window() is not None


class DesktopActionSshRowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        cls.enterClassContext(phone_features())

    def setUp(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.control = control
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control._select_page("crossing")
        control.crossing_page.show_extras(True)
        settle(control.window)
        self.editor = control.local_actions_editor

    def pick(self, key):
        index = next(i for i, (value, _title) in enumerate(self.editor.action.choices) if value == key)
        self.editor.action.view.choose(index)
        settle(self.control.window)

    def test_open_ssh_terminal_shows_its_rows_without_leaving_the_page(self):
        editor = self.editor
        self.assertFalse(shown(editor.ssh_peer_row))
        self.pick("ssh")
        self.assertTrue(shown(editor.ssh_peer_row), "SSH target stayed hidden")
        self.assertTrue(shown(editor.ssh_entry_row), "SSH address stayed hidden")
        self.pick("none")
        self.assertFalse(shown(editor.ssh_peer_row))
        self.assertFalse(shown(editor.ssh_entry_row))

    def test_the_action_note_follows_the_pick_it_explains(self):
        # The note is written after the rows are laid out; its own row must follow it, not lag one pick.
        editor = self.editor
        self.pick("wrap")
        self.assertTrue(shown(editor.preview_note.view), "the Wrap explanation stayed hidden")
        self.pick("none")
        self.assertFalse(shown(editor.preview_note.view), "an empty note row stayed shown")

    def test_preview_and_its_grouped_row_collapse_without_a_zone(self):
        editor = self.editor
        wrapper = next(row.view for _, rows in self.control.crossing_page._grouped_modules
                       for row in rows if getattr(row, "content_only", None) is editor.drawing)
        editor.display.set_choices([("screen", "Screen 1")])
        editor.display.value = "screen"
        for action, shape, start, visible in (("none", "edge", 0, False), ("next", "edge", 0, True),
                                              ("next", "edge", 100, False), ("next", "hotkey", 0, False),
                                              ("wrap", "edge", 0, True), ("none", "edge", 0, False)):
            with self.subTest(action=action, shape=shape, start=start):
                editor.shape.value = shape
                editor.geometry["start"].value = start
                editor.hotkey.set_value("ctrl+alt+n")
                self.pick(action)
                self.assertEqual(shown(editor.drawing), visible)
                self.assertEqual(shown(wrapper), visible)

    def test_full_exclusions_caption_and_numbered_recorder_clearance(self):
        def field_for(view):
            while view is not None:
                field = widgets.view_metadata(view).get("field_owner")
                if field is not None:
                    return field
                view = view.superview()
            self.fail("Missing desktop action field")

        self.control.settings_filter.open_destination(
            "crossing", "desktop-actions/check-destinations", shortcut="numbered:1")
        for width in (900, 1712, 1900):
            with self.subTest(width=width):
                self.control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                settle(self.control.window)
                label = field_for(self.editor.excluded).words.view
                self.assertTrue(shown(label))
                self.assertGreaterEqual(label.bounds().size.width + 1, label.intrinsicContentSize().width)
                recorder = self.editor.numbered_recorder.view
                self.assertTrue(shown(recorder))
                row = field_for(recorder).view
                rect = recorder.convertRect_toView_(recorder.bounds(), row)
                self.assertGreater(rect.origin.y, 1)
                self.assertGreater(row.bounds().size.height - AppKit.NSMaxY(rect), 1)

    def test_a_shortcut_search_with_no_match_shows_its_note(self):
        self.control.settings_filter.open_destination("crossing", "shortcut", remember=False)
        settle(self.control.window)
        customiser = self.control.shortcut_customiser
        self.assertFalse(shown(customiser.empty.view))
        customiser.search.setStringValue_("no shortcut is called this")
        customiser.filter()
        settle(self.control.window)
        self.assertTrue(shown(customiser.empty.view), "the no-match note stayed hidden")
        customiser.search.setStringValue_("")
        customiser.filter()
        settle(self.control.window)
        self.assertFalse(shown(customiser.empty.view), "the no-match note stayed shown")


if __name__ == "__main__":
    unittest.main()
