"""Computer metrics remain distinct and inside the compact page, without captures."""
import unittest
from unittest import mock

from design_offscreen import offscreen_control_window, settle, AppKit


SAMPLE_DISK = "Home disk · 412.3 GB used · 87.7 GB free"


class ComputerMetrics(unittest.TestCase):
    def test_compact_computers_keep_disk_and_response_visible(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control._select_page('computers')
        control.panel.refresh()
        next(iter(control.panel.computer_more.values())).set_open(True)
        settle(control.window)
        # e9639a362: a peer that has sent no disk usage shows no disk line at all.
        self.assertTrue(control.panel._disk_notes)
        for note in control.panel._disk_notes.values():
            self.assertEqual(note.text, "")
            self.assertTrue(note.view.isHidden())
        # With usage reported, the line returns and fits next to the response line.
        with mock.patch.object(control.panel, "_disk_text", return_value=SAMPLE_DISK):
            for width in (640, 900):
                control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                control._select_page('computers')
                control.panel.refresh()
                settle(control.window)
                for row in control.panel.list.arrangedSubviews():
                    disk = [note.view for note in control.panel._disk_notes.values() if note.view.isDescendantOf_(row)]
                    response = [note.view for note in control.panel._response_labels.values() if note.view.isDescendantOf_(row)]
                    self.assertEqual(len(disk), 1)
                    self.assertEqual(len(response), 1)
                    for view in disk + response:
                        self.assertFalse(view.isHiddenOrHasHiddenAncestor())
                        rect = view.convertRect_toView_(view.bounds(), row)
                        self.assertGreater(rect.size.width, 0)
                        self.assertGreaterEqual(rect.origin.x, 0)
                        self.assertLessEqual(AppKit.NSMaxX(rect), row.bounds().size.width + 1)
