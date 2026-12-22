"""A details row nobody has opened stays out of its page, and comes back exactly where it was."""
import gc
from contextlib import ExitStack
import unittest
from unittest import mock
import weakref

import AppKit
import objc

from mac_app.tests.test_page_deck import PageDeckCase, views
import closed_rows
import motion
import theme
import widgets
from grouped_settings import DisclosureRow, SectionPanel


def words(count):
    stack = widgets.stack(spacing=4)
    labels = [widgets.Label(f"Line {index}", 12) for index in range(count)]
    for label in labels:
        widgets.add(stack, label.view)
    return stack, labels


class ClosedRowTests(PageDeckCase):
    def panel(self):
        panel = SectionPanel("Section")
        first, _ = words(2)
        row = panel.add(DisclosureRow("More", words(12)[0]))
        last = panel.add(DisclosureRow("Other", words(12)[0]))
        widgets.add(panel.body, first)
        return panel, row, last

    def take_out(self, root):
        return sum(1 for _ in closed_rows.take_out_steps(root))

    def test_a_closed_well_goes_and_returns_in_order(self):
        panel, row, _last = self.panel()
        before = [(type(view).__name__, view.isHidden()) for view in views(panel.view)]
        order = list(row.body.arrangedSubviews())
        self.assertEqual(self.take_out(panel.view), 2)
        self.assertTrue(closed_rows.is_out(row.well.view))
        self.assertFalse(row.is_open)
        self.assertIsNone(row.well.view.superview())
        row.set_open(True)
        self.assertFalse(closed_rows.is_out(row.well.view))
        self.assertTrue(row.is_open)
        self.assertEqual(list(row.body.arrangedSubviews()), order)
        row.set_open(False)
        self.assertEqual(row.well.view.superview(), row.body)
        closed_rows.bring_back_all(panel.view)
        self.assertEqual([(type(view).__name__, view.isHidden()) for view in views(panel.view)], before)

    def test_an_open_well_and_a_small_one_stay(self):
        panel = SectionPanel("Section")
        opened = panel.add(DisclosureRow("Open", words(12)[0], opened=True))
        small = panel.add(DisclosureRow("Small", words(1)[0]))
        self.assertEqual(self.take_out(panel.view), 0)
        self.assertIsNotNone(opened.well.view.superview())
        self.assertIsNotNone(small.well.view.superview())

    def test_a_join_between_two_rows_waits_for_both(self):
        stack = widgets.stack()
        rows = [closed_rows.keep_out(words(12)[0]) for _ in range(2)]
        for view in rows:
            widgets.add(stack, view)
            view.setHidden_(True)
        join = rows[0].widthAnchor().constraintEqualToAnchor_(rows[1].widthAnchor())
        join.setActive_(True)
        self.assertEqual(self.take_out(stack), 2)
        self.assertFalse(join.isActive())
        motion.set_hidden_now(rows[0], False)
        self.assertFalse(join.isActive())
        motion.set_hidden_now(rows[1], False)
        self.assertTrue(join.isActive())
        self.assertEqual(list(stack.arrangedSubviews()), rows)

    def test_a_dropped_page_takes_its_closed_rows_with_it(self):
        with objc.autorelease_pool():
            stack = widgets.stack()
            view = closed_rows.keep_out(words(12)[0])
            widgets.add(stack, view)
            view.setHidden_(True)
            self.assertEqual(self.take_out(stack), 1)
            piece = weakref.ref(closed_rows._held(stack)[0])
            gone = objc.WeakRef(view)
            del stack, view
            gc.collect()
        gc.collect()
        self.assertIsNone(piece())
        self.assertIsNone(gone())

    def test_first_opening_lays_the_row_out_for_the_page(self):
        control = self.make()
        self.warm(control)
        control._select_page("computers")
        self.layout(control)
        rows = [row for row in control.grouped_disclosures["computers"] if closed_rows.is_out(row.well.view)]
        self.assertTrue(rows)
        for row in rows:
            row.set_open(True)
            self.layout(control)
            self.assertEqual(row.well.view.window(), control.window)
            if not row.view.isHiddenOrHasHiddenAncestor():
                self.assertGreater(row.well.view.frame().size.height, 0)
                self.assertLessEqual(row.well.view.frame().size.width, row.view.frame().size.width)

    def test_rows_return_without_a_layout_of_their_own(self):
        # A layout inside each return left AppKit's engine inconsistent, and a later resize crashed.
        control = self.make()
        self.warm(control)
        control._select_page("computers")
        self.layout(control)
        with mock.patch.object(control, "_reflow_nested_pairs") as reflow:
            closed_rows.bring_back_all(control.pages["computers"])
            reflow.assert_not_called()
            self.until(lambda: reflow.called)
            self.assertFalse(control._pairs_due)
            reflow.assert_called_once_with()
        control.row_returned()
        control.window.setContentView_(None)
        control._reflow_returned_rows()

    def test_a_font_change_reaches_rows_that_are_out(self):
        stack = widgets.stack()
        content, labels = words(12)
        widgets.add(stack, closed_rows.keep_out(content))
        content.setHidden_(True)
        self.assertEqual(self.take_out(stack), 1)
        seen = []
        original = theme._font_refresher
        try:
            theme._font_refresher = lambda kind: seen.append(kind) or original(kind)
            theme.refresh_fonts(stack)
        finally:
            theme._font_refresher = original
        self.assertIn(type(labels[0].view), seen)

    def test_search_finds_the_same_settings_as_with_every_row_in_its_page(self):
        found = {}
        for least in (closed_rows.LEAST_VIEWS, 10 ** 9):
            with ExitStack() as stack, mock.patch.object(closed_rows, "LEAST_VIEWS", least):
                control = self.make(stack.callback)
                self.warm(control)
                wells = [row.well.view for row in control.grouped_disclosures["transfers"]]
                self.assertEqual(any(map(closed_rows.is_out, wells)), least < 10 ** 9)
                found[least] = [(entry.page, entry.key, entry.title, entry.summary)
                                for entry in control.settings_filter.entries()]
                self.assertFalse(any(map(closed_rows.is_out, wells)))
        ours, whole = found.values()
        self.assertGreater(len(ours), 100)
        self.assertEqual(ours, whole)

    def test_a_link_opens_a_closed_row_on_a_page_nobody_has_visited(self):
        control = self.make()
        self.warm(control)
        row = control.connection_more
        self.assertTrue(closed_rows.is_out(row.well.view))
        control.settings_filter.open_destination("computers", "connection")
        self.until(lambda: control.page == "computers" and control._requested_page is None)
        self.assertTrue(row.is_open)
        self.assertEqual(row.well.view.window(), control.window)
        self.assertFalse(row.well.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(control.window.firstResponder().isDescendantOf_(control.pages["computers"]))

    def test_crossing_second_decks_open_from_outside_the_page(self):
        control = self.make()
        self.warm(control)
        page = control.crossing_page
        self.assertTrue(closed_rows.is_out(page.advanced_edges))
        self.assertTrue(closed_rows.is_out(page.extras))
        control._select_page("crossing")
        page.show_advanced_edges(True)
        self.layout(control)
        self.assertFalse(page.advanced_edges.isHiddenOrHasHiddenAncestor())
        self.assertEqual(page.advanced_edges.window(), control.window)
        page.show_extras(True)
        self.layout(control)
        self.assertFalse(page.extras.isHiddenOrHasHiddenAncestor())
        self.assertTrue(page.advanced_edges.isHidden())
        order = [view for view in control.page_bodies["crossing"].arrangedSubviews()
                 if view in (page.main, page.extras, page.advanced_edges)]
        self.assertEqual(order, [page.main, page.extras, page.advanced_edges])


if __name__ == "__main__":
    unittest.main()
