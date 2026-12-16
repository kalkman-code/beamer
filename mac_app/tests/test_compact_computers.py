"""U5: real, unordered computer rows in both appearances and window sizes."""
import os
import unittest
from pathlib import Path
import math
from unittest import mock

from mac_app.tests.design_offscreen import AppKit, capture, settle
from mac_app.tests.test_window_geometry import offscreen_control_window
import tokens

RENDER_ROOT = os.environ.get('BEAMER_TEST_RENDER_ROOT')
OUT = Path(RENDER_ROOT) if RENDER_ROOT else None
SAMPLE_DISK = "Home disk · 412.3 GB used · 87.7 GB free"


class CompactComputersTests(unittest.TestCase):
    def test_computer_rows_render_and_fit(self):
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        phase = os.environ.get('STUDY5_PHASE', 'after')
        if OUT is not None:
            OUT.mkdir(parents=True, exist_ok=True)
        control._select_page('computers')
        control.panel.refresh()
        settle(control.window)
        # e9639a362: a peer that has sent no disk usage shows no disk line; the rows below report usage.
        self.assertTrue(control.panel._disk_notes)
        for note in control.panel._disk_notes.values():
            self.assertEqual(note.text, "")
            self.assertTrue(note.view.isHidden())
        more = next(iter(control.panel.computer_more.values()))
        self.assertFalse(more.is_open)
        self.assertTrue(next(iter(control.panel._response_labels.values())).view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(control.port_field.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.hide_switch.view.isHiddenOrHasHiddenAncestor())
        more.set_open(True)
        patch = mock.patch.object(control.panel, "_disk_text", return_value=SAMPLE_DISK)
        patch.start()
        self.addCleanup(patch.stop)
        for appearance in ('dark', 'light'):
            control._apply_appearance(appearance)
            for width, height in ((900, 700), (640, 540)):
                control.window.setFrame_display_(((100000, 100000), (width, height)), False)
                control._select_page('computers')
                control.panel.refresh()
                settle(control.window)
                row = control.panel.list.arrangedSubviews()[0]
                if OUT is not None:
                    (OUT / f'{phase}-mac-{appearance}-{width}x{height}.png').write_bytes(
                        capture(control.window.contentView()))
                    (OUT / f'{phase}-mac-{appearance}-{width}x{height}-row.png').write_bytes(capture(row))
                print(f'{phase} Mac {appearance} {width}: row {row.frame()}', flush=True)
                if phase == 'after':
                    response = [label.view for label in control.panel._response_labels.values()
                                if label.view.isDescendantOf_(row)]
                    self.assertEqual(len(response), 1)
                    self.assertFalse(response[0].isHiddenOrHasHiddenAncestor())
                    self.assertGreater(response[0].bounds().size.width, 0)
                    self.assertGreater(response[0].bounds().size.height, 0)
                    disk = [label.view for label in control.panel._disk_notes.values()
                            if label.view.isDescendantOf_(row)]
                    self.assertEqual(len(disk), 1)
                    self.assertFalse(disk[0].isHiddenOrHasHiddenAncestor())
                    self.assertGreater(disk[0].bounds().size.width, 0)
                    self.assertGreater(disk[0].bounds().size.height, 0)
                    wells = [well for well in control.panel._computer_wells.values()
                             if well.view.isDescendantOf_(row)]
                    self.assertEqual(len(wells), 1)
                    well = wells[0]
                    self.assertFalse(well.view.isHiddenOrHasHiddenAncestor())
                    self.assertGreaterEqual(len(well.rows), 3)
                    self.assertEqual([child.title.text for child in well.rows[:3]],
                                     ['Allow connection', 'Keep saved address', 'Exclude from pointer crossings'])
                    for child in well.rows:
                        if child.view.isHiddenOrHasHiddenAncestor():
                            continue
                        self.assertEqual(child.title.size, 12.5)
                        self.assertGreater(child.control.bounds().size.width, 0)
                        self.assertGreater(child.control.bounds().size.height, 0)
                        label = child.title.view
                        title = label.superview().convertRect_toView_(
                            label.alignmentRectForFrame_(label.frame()), child.view)
                        # Judge the control by its visible alignment rect: a pop-up button's frame
                        # carries bezel padding past the row's inset.
                        switch = child.control.convertRect_toView_(
                            child.control.alignmentRectForFrame_(child.control.bounds()), child.view)
                        self.assertGreaterEqual(title.origin.x, 11)
                        # A stacked row puts the switch on its own line below the text.
                        if child.line.orientation() == AppKit.NSUserInterfaceLayoutOrientationHorizontal:
                            self.assertLessEqual(title.origin.x + title.size.width, switch.origin.x)
                        self.assertLessEqual(switch.origin.x + switch.size.width,
                                             child.view.bounds().size.width - 11)
                    pills = [pill for pill in control.panel._status_pills.values()
                             if pill.view.isDescendantOf_(row)]
                    self.assertEqual(len(pills), 1)
                    pill = pills[0].view
                    self.assertFalse(pill.isHiddenOrHasHiddenAncestor())
                    self.assertGreater(pill.bounds().size.width, 16)
                    self.assertGreater(pill.bounds().size.height, 6)
                    body = next(view for view in row.subviews()
                                if isinstance(view, AppKit.NSStackView))
                    arranged = [view for view in body.arrangedSubviews() if not view.isHidden()]
                    natural_heights = [math.ceil(view.fittingSize().height) for view in arranged]
                    gaps = []
                    for view in arranged[:-1]:
                        gap = body.customSpacingAfterView_(view)
                        gaps.append(body.spacing() if gap == AppKit.NSStackViewSpacingUseDefault else gap)
                    maximum = sum(natural_heights) + sum(gaps) + 2 * tokens.CARD_PADDING
                    self.assertLessEqual(row.frame().size.height, maximum + 2,
                                         (width, natural_heights, gaps, maximum))
                    stack = [row]
                    while stack:
                        child = stack.pop()
                        if child.isHidden():
                            continue
                        rect = child.convertRect_toView_(child.bounds(), row)
                        if isinstance(child, AppKit.NSTextField) and str(child.stringValue()) in ('Allow connection', 'Keep saved address'):
                            self.assertLessEqual(rect.size.height, 22)
                        self.assertGreaterEqual(rect.origin.x, -1)
                        self.assertLessEqual(rect.origin.x + rect.size.width, row.bounds().size.width + 1)
                        self.assertGreaterEqual(rect.origin.y, -1)
                        self.assertLessEqual(rect.origin.y + rect.size.height, row.bounds().size.height + 1)
                        stack.extend(child.subviews())

    def test_exceptional_rows_keep_their_explanation_and_actions(self):
        from dataclasses import replace
        control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        control._select_page('computers')
        original = control.panel.rows()[0]
        row = replace(original, label='Synthetic workstation with an exceptionally long computer name',
                      left_out=True, state=replace(original.state, key='dormant',
                          detail="The other computer no longer has this pairing."))
        control.panel.wide = False
        control.window.setFrame_display_(((100000, 100000), (640, 540)), False)
        control.panel._build_rows([row])
        settle(control.window)
        view = control.panel.list.arrangedSubviews()[0]
        labels = []
        stack = [view]
        while stack:
            child = stack.pop()
            if child.isHidden():
                continue
            if isinstance(child, AppKit.NSTextField):
                labels.append(str(child.stringValue()))
            rect = child.convertRect_toView_(child.bounds(), view)
            self.assertGreaterEqual(rect.origin.x, -1)
            self.assertLessEqual(rect.origin.x + rect.size.width, view.bounds().size.width + 1)
            stack.extend(child.subviews())
        self.assertIn(row.state.detail, labels)
        self.assertIn('Pair again', labels)
        if OUT is not None:
            OUT.mkdir(parents=True, exist_ok=True)
            (OUT / 'after-mac-exceptional-row.png').write_bytes(capture(view))
