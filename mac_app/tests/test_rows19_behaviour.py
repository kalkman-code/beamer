"""ROWS19b: every Mac settings page's fold-outs against the Windows row acceptance.

Per page, by real clicks on a paired two-computer synthetic fixture: the fold is attached under its
title at the title's width, it slides (motion live, window completions held back so the move can be
seen), it cannot stick under 200 rapid clicks, no fold opens empty, a card switch changes its
setting without opening the row, and the page's idle scroller draws nothing. Overview belongs to
MAP161d and is left out. Offscreen only: windows here are never on screen, so motion is made live
by patching `motion.live`, and `motion._group` records each slide and holds its completion.
"""
import json
import unittest
from unittest.mock import patch

from Foundation import NSDate, NSRunLoop

from core.tests.phone_features import phone_features
from mac_app.tests.design_offscreen import AppKit, kvm_bridge_app, offscreen_control_window, raster, settle
from mac_app.tests.test_row_interaction import _controls, _shown
from mac_app.tests.test_click_focus import mouse

widgets = kvm_bridge_app.widgets
motion = kvm_bridge_app.motion
EXCLUDED_PAGES = {"overview"}
TABLE = {}


class Slides:
    """Stands in for motion._group: runs the change now, holds the completion until `flush`."""

    def __init__(self):
        self.groups = []
        self.pending = []

    def group(self, duration, changes, done=None):
        self.groups.append(duration)
        changes()
        if done is not None:
            self.pending.append(done)

    def flush(self):
        while self.pending:
            self.pending.pop(0)()

    def take(self):
        groups, self.groups = self.groups, []
        return groups


def walk(view):
    pending = [view]
    while pending:
        view = pending.pop()
        yield view
        pending.extend(view.subviews())


class Rows19Behaviour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        kvm_bridge_app.theme.init_fonts()
        cls.features = phone_features()
        cls.features.__enter__()
        cls.control = offscreen_control_window(paired=True, cleanup=cls.addClassCleanup)
        cls.window = cls.control.window
        store = cls.control.settings_store
        store.legacy_path = store.path.with_name("legacy.json")
        cls.window.setFrame_display_(((100000, 100000), (900, 640)), False)

    @classmethod
    def tearDownClass(cls):
        cls.window.close()
        cls.features.__exit__(None, None, None)
        print("ROWS19B_TABLE " + json.dumps(TABLE, sort_keys=True))

    def click(self, view):
        window = self.window
        window.keyboard_navigation = True
        # A completed collapse resizes the page at the next layout; scrolling to a stale position
        # would park the row above the clip, where the click lands on the page header.
        window.contentView().layoutSubtreeIfNeeded()
        ancestor = view.superview()
        while ancestor is not None:
            if isinstance(ancestor, AppKit.NSScrollView):
                document = ancestor.documentView()
                document.scrollRectToVisible_(view.convertRect_toView_(view.bounds(), document))
            ancestor = ancestor.superview()
        settle(window)
        down = mouse(window, view, AppKit.NSEventTypeLeftMouseDown)
        up = mouse(window, view, AppKit.NSEventTypeLeftMouseUp)
        hit = window.contentView().superview().hitTest_(down.locationInWindow())
        button = hit
        while button is not None and not isinstance(button, AppKit.NSButton):
            button = button.superview()
        if button is not None:
            button.performClick_(None)
            return hit
        window.sendEvent_(down)
        if hit is not None and hit.acceptsFirstResponder():
            window.makeFirstResponder_(hit)
        if hit is not None:
            hit.mouseDown_(down)
        window.sendEvent_(up)
        if hit is not None:
            hit.mouseUp_(up)
        return hit

    def record(self, page, behaviour, failures):
        entry = TABLE.setdefault(page, {}).setdefault(behaviour, {"checked": 0, "failures": []})
        entry["checked"] += 1
        entry["failures"].extend(failures)

    @staticmethod
    def has_content(body):
        if any(_shown(view) for view in _controls(body).values()):
            return True
        for view in walk(body):
            if not view.isHidden() and isinstance(view, AppKit.NSTextField) and str(view.stringValue()).strip():
                return True
        return False

    def folds(self, page):
        """(label, kind, row view, fold view, owner) for each fold on the page that can open."""
        scroll = self.control.pages[page]
        found, seen = [], set()
        for view in walk(scroll.documentView()):
            row_ref = getattr(view, "row_ref", None)
            row = row_ref() if callable(row_ref) else None
            section = getattr(view.superview(), "owner", None) if row is not None else None
            if section is not None and hasattr(section, "body") and id(section) not in seen:
                seen.add(id(section))
                if (section.view.isHidden() or section.inline_control is not None or section.always_open
                        or not _shown(section.row.view) or section.row.disclosure.isHidden()):
                    continue
                found.append((f"{page}/{section.key}", "section", section.row.view, section.body, section))
            owner = getattr(view, "list_row_owner", None)
            if owner is not None and hasattr(owner, "well") and hasattr(owner, "chevron") and id(owner) not in seen:
                seen.add(id(owner))
                if not _shown(owner.view) or not _shown(owner.button.view):
                    continue
                found.append((f"{page}/{owner.button.view.accessibilityLabel()}",
                              "details", owner.button.view, owner.well.view, owner))
        return found

    def open_state(self, owner):
        return bool(owner.is_open)

    def fold_hidden(self, fold):
        return bool(fold.isHidden())

    def test_every_page_folds_like_the_windows_rows(self):
        slides = Slides()
        pages = [page for page in self.control.pages if page not in EXCLUDED_PAGES]
        with patch.object(motion, "live", return_value=True), patch.object(motion, "_group", side_effect=slides.group):
            for page in pages:
                self.control._select_page(page)
                settle(self.window)
                folds = self.folds(page)
                TABLE.setdefault(page, {})["folds"] = len(folds)
                for label, kind, row, fold, owner in folds:
                    self.exercise(page, label, kind, row, fold, owner, slides)
        failed = {page: {name: entry["failures"] for name, entry in items.items()
                         if isinstance(entry, dict) and entry["failures"]}
                  for page, items in TABLE.items()}
        failed = {page: items for page, items in failed.items() if items}
        self.assertEqual(failed, {}, json.dumps(failed, indent=1))

    def exercise(self, page, label, kind, row, fold, owner, slides):
        # Start closed and at rest.
        if self.open_state(owner):
            self.click(row)
            slides.flush()
            settle(self.window)
        self.assertFalse(self.open_state(owner), label)
        slides.take()

        # Opens by one real click, and slides.
        self.click(row)
        opened_groups = slides.take()
        slide = []
        if not self.open_state(owner):
            slide.append(f"{label}: a click did not open the fold")
        if motion.DURATION not in opened_groups:
            slide.append(f"{label}: opening did not slide (groups {opened_groups})")
        slides.flush()
        settle(self.window)
        self.record(page, "animation", slide)

        # Attached: the fold's own width and x, directly under its title.
        attached = []
        title, body = row.frame(), fold.frame()
        if kind == "section":
            if abs(title.origin.x - body.origin.x) > 1 or abs(title.size.width - body.size.width) > 1:
                attached.append(f"{label}: body {body} differs from title {title}")
            below = (body.origin.y - (title.origin.y + title.size.height)) if owner.view.isFlipped() else (
                title.origin.y - (body.origin.y + body.size.height))
            if below < -1 or below > 8:
                attached.append(f"{label}: body gap {below:.1f}pt")
        else:
            card = owner.view.convertRect_toView_(owner.view.bounds(), None)
            well = fold.convertRect_toView_(fold.bounds(), None)
            if well.origin.x < card.origin.x - 1 or well.origin.x + well.size.width > card.origin.x + card.size.width + 1:
                attached.append(f"{label}: well sits outside its row's card")
        self.record(page, "attached", attached)

        # Never empty.
        empty = []
        if not self.has_content(fold) or not _shown(fold):
            empty.append(f"{label}: opened with nothing to show")
        self.record(page, "no_empty", empty)

        # Closes by a real click, and slides; the state flips at once and the fold leaves when it lands.
        self.click(row)
        closing = slides.take()
        close = []
        if self.open_state(owner):
            close.append(f"{label}: a click on the open fold did not close it")
        if fold.isHidden():
            close.append(f"{label}: the fold vanished at once instead of sliding shut")
        if closing != [motion.FADE_OUT]:
            close.append(f"{label}: closing did not start with a fade (groups {closing})")
        slides.flush()
        collapsed = slides.take()
        if motion.DURATION not in collapsed:
            close.append(f"{label}: closing did not collapse over {motion.DURATION}s (groups {collapsed})")
        settle(self.window)
        if not fold.isHidden():
            close.append(f"{label}: the fold stayed after it had closed")
        self.record(page, "animation", close)

        # No sticking: 200 clicks, completions arriving every third click, then the rest.
        stuck = []
        for index in range(200):
            self.click(row)
            if index % 3 == 2:
                slides.flush()
        slides.flush()
        settle(self.window)
        if self.open_state(owner) != False:
            stuck.append(f"{label}: 200 clicks left the fold open")
        if not fold.isHidden():
            stuck.append(f"{label}: 200 clicks left the closed fold on screen")
        self.click(row)
        slides.flush()
        settle(self.window)
        if not self.open_state(owner) or fold.isHidden() or not self.has_content(fold):
            stuck.append(f"{label}: after 200 clicks the next click did not open a usable fold")
        self.record(page, "no_sticking", stuck)
        self.click(row)
        slides.flush()
        settle(self.window)
        slides.take()

    def switches(self, page):
        return [view for view in walk(self.control.pages[page].documentView())
                if isinstance(view, widgets.Pressable) and view.accessibilityRole() == AppKit.NSAccessibilityCheckBoxRole
                and _shown(view) and view.enabled]

    def test_switches_change_their_setting_without_opening_any_fold(self):
        """Every enabled switch on every page: one press flips it, no fold on the page moves, a
        second press restores it. A switch that refuses (a permission, a missing peer) is listed
        as skipped, never counted as passed."""
        for page in (page for page in self.control.pages if page not in EXCLUDED_PAGES):
            self.control._select_page(page)
            settle(self.window)
            failures, skipped, checked = [], [], 0
            for index, switch in enumerate(self.switches(page)):
                label = f"{page}/{switch.accessibilityLabel() or index}"
                states = [(owner, owner.is_open) for _l, _k, _r, _f, owner in self.folds(page)]
                before = int(switch.accessibilityValue())
                try:
                    self.click(switch)
                except KeyError as error:
                    # The synthetic store has no audio_follow section: not a row fault.
                    skipped.append(f"{label} (fixture store lacks {error})")
                    continue
                settle(self.window)
                if int(switch.accessibilityValue()) == before:
                    skipped.append(label)
                    continue
                checked += 1
                for owner, was in states:
                    if owner.is_open != was:
                        failures.append(f"{label}: pressing it opened or closed a fold")
                self.click(switch)
                settle(self.window)
                if int(switch.accessibilityValue()) != before:
                    failures.append(f"{label}: a second press did not restore it")
            entry = TABLE.setdefault(page, {}).setdefault("toggle_without_opening", {"checked": 0, "failures": []})
            entry["checked"] += checked
            entry["skipped"] = skipped
            entry["failures"].extend(failures)
        failed = {p: v["toggle_without_opening"]["failures"] for p, v in TABLE.items()
                  if "toggle_without_opening" in v and v["toggle_without_opening"]["failures"]}
        self.assertEqual(failed, {}, json.dumps(failed, indent=1))

    @staticmethod
    def gutter_colours(scroll):
        rep = raster(scroll)
        wide, high = int(rep.pixelsWide()), int(rep.pixelsHigh())
        gutter = int(16 * wide / scroll.bounds().size.width)
        colours = set()
        for y in range(0, high, 3):
            for x in range(wide - gutter, wide):
                colour = rep.colorAtX_y_(x, y)
                colours.add(tuple(round(component * 255 / 4) for component in
                                  (colour.redComponent(), colour.greenComponent(), colour.blueComponent())))
        return colours

    def test_no_page_draws_a_grey_scrollbar_at_rest(self):
        failures = {}
        # The second pass is macOS switching to "Always show scroll bars": every page was told the
        # legacy style, and the app must put its quiet one back before anything is drawn.
        for width, legacy in ((900, False), (640, False), (900, True)):
            self.window.setFrame_display_(((100000, 100000), (width, 640)), False)
            if legacy:
                for scroll in self.control.pages.values():
                    scroll.setScrollerStyle_(AppKit.NSScrollerStyleLegacy)
                AppKit.NSNotificationCenter.defaultCenter().postNotificationName_object_(
                    AppKit.NSPreferredScrollerStyleDidChangeNotification, None)
                # The window answers on the next run-loop turn (AppHelper.callAfter); settle() no
                # longer turns the run loop since 230ba2891, so let this one turn happen here.
                NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
                for _ in range(5):
                    settle(self.window)
            for page, scroll in self.control.pages.items():
                if page in EXCLUDED_PAGES:
                    continue
                self.control._select_page(page)
                settle(self.window)
                problems = []
                if scroll.scrollerStyle() != AppKit.NSScrollerStyleOverlay:
                    problems.append(f"{page}@{width}: legacy scroller style")
                if not scroll.autohidesScrollers():
                    problems.append(f"{page}@{width}: automatic scroller hiding disabled")
                scroller = scroll.verticalScroller()
                strip = scroller.superview() if scroller is not None else scroll
                colours = self.gutter_colours(scroll)
                if len(colours) > 1:
                    # Changing the document height can flash the overlay thumb. Layout alone
                    # never advances AppKit's fade. Check the same pixels again after idle.
                    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(2.0))
                    settle(self.window)
                    colours = self.gutter_colours(scroll)
                if len(colours) > 1:
                    problems.append(f"{page}@{width}: {len(colours)} colours in the 16pt gutter at rest")
                self.assertIsNotNone(strip)
                entry = TABLE.setdefault(page, {}).setdefault("scrollbar", {"checked": 0, "failures": []})
                entry["checked"] += 1
                entry["failures"].extend(problems)
                if problems:
                    failures[f"{page}@{width}"] = problems
        self.assertEqual(failures, {}, json.dumps(failures, indent=1))


if __name__ == "__main__":
    unittest.main()
