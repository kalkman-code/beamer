"""Measure the actual capability rows for the per-row height decision record."""
import json
import os
import unittest
from pathlib import Path

import tokens
from core.tests.phone_features import phone_features
from core.row_descriptions import SETTINGS_ROW_HEIGHT, STATE_PILL_SIZE
from mac_app.tests import test_asks4_layout as layout_fixture
from mac_app.tests.design_offscreen import AppKit, settle


class RowMeasurements(unittest.TestCase):
    sections = layout_fixture.CollapsedLayoutTests.sections
    open_page = layout_fixture.CollapsedLayoutTests.open_page

    def setUp(self):
        self.enterContext(phone_features())
        layout_fixture.CollapsedLayoutTests.setUp(self)

    def test_rows_at_narrow_and_wide_widths(self):
        result = []
        for width in (640, 1400):
            self.control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            for page in ('crossing', 'features', 'design', 'mobile', 'transfers',
                         'computers', 'readiness', 'app'):
                self.open_page(page)
                self.measure(page, width, result)
                if page == 'crossing':
                    crossing_deck = self.control.capability_ledgers.get(page) or getattr(self.control, 'crossing_page', None)
                    self.control.crossing_extra_button.view.performClick_(None)
                    settle(self.control.window)
                    self.assertTrue(crossing_deck.showing_extras)
                    self.measure(page, width, result)
                    back_button = getattr(crossing_deck, 'back_button', None) or self.control.crossing_extra_button
                    back_button.view.performClick_(None)
                    settle(self.control.window)
        self.assertGreater(len(result), 0)
        self.assertTrue({'features', 'design', 'transfers', 'app'}.issubset(
            {row['page'] for row in result}))
        if output := os.environ.get('BEAMER_ROW_GEOMETRY_OUTPUT'):
            Path(output).write_text(json.dumps(result, indent=2) + '\n')
        print('rows', len(result), 'heights', sorted({r['rowHeight'] for r in result}))

    def measure(self, page, width, result):
        for section in self.sections(page):
            if section.view.isHidden():
                continue
            row = section.row
            settle(self.control.window)
            if page == 'features':
                # Grouped roots replace the ledger rows here, each row inside held to the
                # shared minimum by the Grouped geometry tests.
                root = section.content
                self.assertFalse(root.isHiddenOrHasHiddenAncestor())
                height = root.bounds().size.height
                owner = getattr(root, 'list_row_owner', None)
                if owner is not None and owner.line.superview() is None:
                    # A content-only row (the Protection link) has no settings line, so no 56 pt
                    # floor, as in test_grouped_settings; since afb7bf868 that link fits one line.
                    self.assertGreaterEqual(height, owner.body.frame().size.height
                                            + 2 * tokens.GROUPED['option_padding_mac'] - .5)
                else:
                    self.assertGreaterEqual(height, SETTINGS_ROW_HEIGHT)
                result.append(dict(width=width, page=page, key=section.key,
                    title=row.title.text, summary=row.summary.text, rowHeight=height,
                    textWidth=0, titleHeight=0, summaryHeight=0, pill=[0, 0],
                    inline=False, alwaysOpen=False))
                continue
            well = getattr(row, 'state_well', None)
            if well is None:
                # Grouped panels have no capability row: the heading must own its laid-out title, and
                # the Grouped geometry tests hold each row to the shared minimum.
                self.assertTrue(row.title.view.isDescendantOf_(row.view))
                self.assertGreater(row.title.view.frame().size.height, 0)
                result.append(dict(width=width, page=page, key=section.key, title=row.title.text,
                    summary=row.summary.text, rowHeight=row.view.bounds().size.height,
                    textWidth=0, titleHeight=row.title.view.frame().size.height,
                    summaryHeight=0, pill=[0, 0], inline=False, alwaysOpen=True))
                continue
            pill = well.bounds().size
            height = row.view.bounds().size.height
            inline = section.inline_control is not None
            opened = getattr(section, 'always_open', False)
            if not well.isHidden():
                self.assertAlmostEqual(pill.width, STATE_PILL_SIZE[0], delta=.5)
                self.assertAlmostEqual(pill.height, STATE_PILL_SIZE[1], delta=.5)
            self.assertGreaterEqual(height, 53.5 if opened and not inline else SETTINGS_ROW_HEIGHT)
            for label in (row.title.view, row.summary.view):
                rect = label.convertRect_toView_(label.bounds(), row.view)
                self.assertTrue(AppKit.NSContainsRect(AppKit.NSInsetRect(row.view.bounds(), -1, -1), rect))
                self.assertGreater(label.frame().size.height, 0)
            if opened:
                self.assertTrue(row.disclosure_slot.isHidden())
                self.assertFalse(row.view.accessibilityPerformPress())
                if inline:
                    self.assertTrue(section.inline_control.isDescendantOf_(row.view))
                    self.assertFalse(section.inline_control.isHiddenOrHasHiddenAncestor())
                else:
                    self.assertTrue(section.is_open)
                    self.assertFalse(section.content.isHiddenOrHasHiddenAncestor())
            result.append(dict(width=width, page=page,
                key=str(row.view.identifier()), title=row.title.text, summary=row.summary.text,
                rowHeight=height, textWidth=row.content.bounds().size.width,
                titleHeight=row.title.view.frame().size.height,
                summaryHeight=row.summary.view.frame().size.height,
                pill=[pill.width, pill.height], inline=inline, alwaysOpen=opened))


if __name__ == '__main__':
    unittest.main()
