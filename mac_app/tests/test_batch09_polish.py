"""Native page layout checks in a separate process."""

import unittest

import tokens
from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle


def _x(view):
    return view.convertRect_toView_(view.bounds(), None).origin.x


def _alignment_x(view):
    rect = view.alignmentRectForFrame_(view.frame())
    return view.superview().convertRect_toView_(rect, None).origin.x


def _texts(view):
    """Every visible label in a card body."""
    if view.isHidden() or isinstance(view, AppKit.NSControl) and not isinstance(view, AppKit.NSTextField):
        return []
    if isinstance(view, AppKit.NSTextField) and str(view.stringValue()).strip():
        return [view]
    return [text for child in view.subviews() for text in _texts(child)]


def _width(view):
    return view.convertRect_toView_(view.bounds(), None).size.width


class PagePolishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)

    def tearDown(self):
        self.control.window.close()

    def show(self, page, width):
        self.control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
        self.control.windowDidResize_(None)
        self.control._select_page(page)
        settle(self.control.window)

    def test_card_titles_share_the_body_inset(self):
        checked = 0
        for page in ("advanced", "readiness", "transfers", "design"):
            ledger = self.control.capability_ledgers.get(page)
            sections = list(ledger.sections.values()) if ledger is not None else []
            sections += self.control.page_sections.get(page, [])
            for width in (720, 1100):
                self.show(page, width)
                for key, section in enumerate(sections):
                    if section.view.isHidden() or section.row.view.isHidden():
                        continue
                    if page == "design":
                        panel = self.control.grouped_design_panels.get(section.key)
                    else:
                        panel = getattr(section, "panel", None)
                    if panel is not None:
                        # Grouped headings sit at the card's content inset (e7d734619); Readiness keeps
                        # its headings flush with the cards (18d9b4493). Each setting title starts at its row inset.
                        inset = 0 if page == "readiness" else tokens.CARD_PADDING
                        self.assertAlmostEqual(_alignment_x(panel.title.view), _x(panel.view) + inset,
                                               delta=0.5, msg=f"{page}/{key} at {width}")
                        for row in panel.rows:
                            if hasattr(row, "title") and not row.title.view.isHidden() and not row.view.isHidden():
                                self.assertAlmostEqual(_alignment_x(row.title.view),
                                                       _x(row.view) + tokens.GROUPED["option_inset"],
                                                       delta=0.5, msg=f"{page}/{key} at {width}")
                                checked += 1
                        continue
                    texts = _texts(section.body)
                    if not texts:
                        continue
                    # The body's content edge is its leftmost label; nested cards sit further in.
                    edge = min(_x(text) for text in texts)
                    title = _x(section.row.title.view)
                    self.assertLessEqual(title, edge + 0.5, msg=f"{page}/{key} at {width}")
                    if edge - title < 8:
                        # Compare against the old 4 pt offset between the header and body insets.
                        self.assertAlmostEqual(title, edge, delta=0.5, msg=f"{page}/{key} at {width}")
                        checked += 1
        self.assertGreaterEqual(checked, 8)

    def test_what_works_where_notes_stop_at_the_table_width(self):
        self.show("parity", 1100)
        table = self.control.systems_comparison.view
        body = self.control.page_bodies["parity"]
        modules = [section.view for section in self.control.page_sections["parity"]
                   if section.key.startswith("notes-")]
        self.assertEqual(len(modules), 2)
        for module in modules:
            self.assertIs(module.superview(), body)
            self.assertFalse(module.isHiddenOrHasHiddenAncestor())
            self.assertGreater(_width(module), 0)
            self.assertAlmostEqual(_width(module), _width(table), delta=1)
            self.assertAlmostEqual(_x(module), _x(table), delta=0.5)


if __name__ == "__main__":
    unittest.main()
