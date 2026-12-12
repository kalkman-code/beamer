"""Batch acceptance for attached settings rows, measured on each ledger page."""

import unittest

from Foundation import NSDate, NSRunLoop

from core.tests.phone_features import phone_features
from grouped_settings import DisclosureRow
from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
from mac_app.tests.test_row_interaction import _controls, _shown


class Batch02RowGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features = phone_features()
        cls.features.__enter__()
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)
        cls.window = cls.control.window

    @classmethod
    def tearDownClass(cls):
        cls.window.close()
        cls.features.__exit__(None, None, None)

    @staticmethod
    def sections(document):
        found = []
        pending = [document]
        while pending:
            view = pending.pop()
            row_ref = getattr(view, "row_ref", None)
            row = row_ref() if callable(row_ref) else None
            section = getattr(view.superview(), "owner", None) if row is not None else None
            if section is not None and hasattr(section, "body") and section not in found:
                found.append(section)
            pending.extend(view.subviews())
        return found

    @staticmethod
    def has_body_content(body):
        if any(_shown(view) for view in _controls(body).values()):
            return True
        pending = [body]
        while pending:
            view = pending.pop()
            if view.isHidden():
                continue
            if isinstance(view, AppKit.NSTextField) and str(view.stringValue()).strip():
                return True
            pending.extend(view.subviews())
        return False

    def test_pages_return_to_overlay_scrollers_after_the_preference_changes(self):
        scrolls = {'sidebar': self.control.sidebar.navigation_scroll, **self.control.pages}
        for scroll in scrolls.values():
            scroll.setScrollerStyle_(AppKit.NSScrollerStyleLegacy)
        AppKit.NSNotificationCenter.defaultCenter().postNotificationName_object_(
            AppKit.NSPreferredScrollerStyleDidChangeNotification, None)
        # The window answers on the next run-loop turn (AppHelper.callAfter); settle() no longer
        # turns the run loop since 230ba2891, so let this one turn happen here.
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
        for _ in range(5):
            settle(self.window)
        for key, scroll in scrolls.items():
            self.assertEqual(scroll.scrollerStyle(), AppKit.NSScrollerStyleOverlay, key)

    def test_expandable_rows_stay_attached_at_default_and_narrow_widths(self):
        failures = []
        covered = 0
        pages = []
        for width in (900, 640):
            self.window.setFrame_display_(((100000, 100000), (width, 640)), False)
            for page, scroll in self.control.pages.items():
                self.control._select_page(page)
                settle(self.window)
                document = scroll.documentView()
                overflow = document.frame().size.height > scroll.contentView().bounds().size.height + 1
                scroller = scroll.verticalScroller()
                if not overflow and scroller is not None and not scroller.isHidden():
                    failures.append(f"{page}@{width}: vertical scroller visible while content fits")
                if overflow and scroll.scrollerStyle() != AppKit.NSScrollerStyleOverlay:
                    self.fail(f"{page}@{width}: scrollerStyle={scroll.scrollerStyle()}, "
                              f"overlay={AppKit.NSScrollerStyleOverlay}, autohide={scroll.autohidesScrollers()}, "
                              f"scroller={type(scroller).__name__ if scroller else None}")
                sections = self.sections(document)
                disclosures = [row for row in self.control.grouped_disclosures.get(page, ())
                               if isinstance(row, DisclosureRow) and _shown(row.view)]
                pages.append((page, len(sections) + len(disclosures)))
                for disclosure in disclosures:
                    button = disclosure.button.view
                    opened = disclosure.is_open
                    if not opened:
                        button.performClick_(None)
                        settle(self.window)
                    well = disclosure.well.view
                    label = f"{page}/{button.accessibilityLabel()}@{width}"
                    covered += 1
                    if not disclosure.is_open or not _shown(well) or not self.has_body_content(well):
                        failures.append(f"{label}: empty fold-out remains expandable")
                    if not well.isDescendantOf_(disclosure.view) or well.bounds().size.width <= 0:
                        failures.append(f"{label}: details are detached from the disclosure row")
                    if not opened:
                        button.performClick_(None)
                        settle(self.window)
                for section in sections:
                    key = section.key
                    if (section.view.isHidden() or section.inline_control is not None
                            or not _shown(section.row.view)):
                        continue
                    if section.row.disclosure.isHidden() and not section.always_open:
                        continue
                    ledger = self.control.capability_ledgers.get(page)
                    if ledger is not None and key in ledger.sections:
                        ledger.select(key)
                    elif not section.always_open:
                        section.set_open(True)
                    settle(self.window)
                    row = section.row.view.frame()
                    body = section.body.frame()
                    label = f"{page}/{key}@{width}"
                    covered += 1
                    if abs(row.origin.x - body.origin.x) > 1 or abs(row.size.width - body.size.width) > 1:
                        failures.append(f"{label}: body frame {body} differs from title {row}")
                    if section.view.isFlipped():
                        gap = body.origin.y - (row.origin.y + row.size.height)
                    else:
                        gap = row.origin.y - (body.origin.y + body.size.height)
                    if gap < -1 or gap > 8:
                        failures.append(f"{label}: body gap {gap:.1f}pt")
                    chevron = section.row.disclosure.frame()
                    if not section.row.disclosure.isHidden() and (chevron.origin.x < -1 or chevron.origin.y < -1
                            or chevron.origin.x + chevron.size.width > row.size.width + 1
                            or chevron.origin.y + chevron.size.height > row.size.height + 1):
                        failures.append(f"{label}: chevron is outside its title row")
                    if not self.has_body_content(section.body) or not _shown(section.body):
                        failures.append(f"{label}: empty fold-out remains expandable")
                    if not section.always_open:
                        section.set_open(False)
                        settle(self.window)
        self.assertGreater(covered, 0, f"no rows measured: {pages}")
        self.assertEqual(failures, [], "\n".join(failures))
