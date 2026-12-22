"""Hidden settings pages cost the window nothing: not on a switch, a resize or a zoom step."""
from contextlib import ExitStack
import time
import unittest
from unittest import mock

import AppKit

from mac_app.tests.test_window_geometry import kvm_bridge_app, offscreen_control_window
from mac_app.tests.test_page_switch_latency import drain, raster
from tools.page_switch_benchmark import instructions
import closed_rows
import page_deck
from core import ui_font

KEYS = kvm_bridge_app.pages.KEYS
ENTERED = tuple(key for key in KEYS if key != "overview")

# Million instructions retired to change the page and paint it, offscreen at 900 x 700 on an M-series
# mini, 16-12-2026; "was" is 1.6.2 at dc5bfaed4. Unlike time they do not move with the machine's
# load, so the allowance is for the system's own changes: a quarter above what was measured. Most of
# what is left on Design and Audio is AppKit blurring slider shadows, which a screen has the GPU do.
#                first visit       repeat        zoom step     visit before the page is built
#                was   now         was   now     was   now     was   now
WORK = {
    "overview":  ((294, 332), (383, 366), (1907, 575), None),
    "crossing":  ((2887, 1240), (611, 594), (2388, 1195), (7880, 6600)),
    "features":  ((956, 365), (232, 212), (1667, 430), (2857, 2530)),
    "design":    ((3070, 1860), (1466, 1455), (3509, 2360), (6081, 5450)),
    "mobile":    ((740, 740), (200, 200), (360, 360), (1700, 1700)),
    "transfers": ((694, 285), (180, 165), (1744, 368), (1820, 1640)),
    "audio":     ((2809, 2230), (2005, 1990), (3700, 2485), (3947, 3870)),
    "computers": ((1788, 860), (203, 325), (1805, 660), (3656, 2900)),
    "readiness": ((665, 325), (171, 152), (1596, 310), (1305, 1300)),
    "app":       ((1859, 640), (405, 395), (2060, 975), (3798, 3780)),
}
# The longest turn the idle window spends on preparing pages: 477 in 1.6.2, 457 now.
IDLE_TURN = 480
ALLOWANCE = 1.25


class _Probe(AppKit.NSView):
    def viewWillMoveToWindow_(self, window):
        self.moves = [*getattr(self, "moves", ()), window]


def views(root):
    pending = [root]
    while pending:
        view = pending.pop()
        yield view
        pending.extend(view.subviews())


def picture(root):
    """Every view's place in the tree, kind, frame and constraint count. Hidden views have no
    settled frame, so only what shows is measured."""
    found, pending = [], [(root, "0", False)]
    while pending:
        view, path, hidden = pending.pop()
        hidden = hidden or bool(view.isHidden())
        (x, y), (width, height) = view.frame()
        found.append((path, type(view).__name__, hidden,
                      None if hidden else tuple(round(value, 1) for value in (x, y, width, height))))
        pending.extend((child, f"{path}.{index}", hidden) for index, child in enumerate(view.subviews()))
    return found


class PageDeckCase(unittest.TestCase):
    def make(self, cleanup=None):
        cleanup = cleanup or self.addCleanup
        control = offscreen_control_window(paired=True, cleanup=cleanup, preload=False)
        cleanup(control.appearance_watch.stop)
        cleanup(control.window.close)
        control.window.setFrame_display_(((100000, 100000), (900, 700)), False)
        self.layout(control)
        return control

    def layout(self, control):
        control.window.contentView().layoutSubtreeIfNeeded()

    def until(self, condition, seconds=30):
        deadline = time.monotonic() + seconds
        while not condition() and time.monotonic() < deadline:
            drain(.005)
        self.assertTrue(condition())

    def settled(self, control):
        deck = control.page_deck
        return (control._prepared_pages == set(control._page_text) and control._page_tidy is None
                and not deck.left_behind() and not deck.stale())

    def warm(self, control):
        control._start_page_warming()
        self.until(lambda: self.settled(control))
        self.assertFalse(control.window.isVisible())


class EnteringTests(PageDeckCase):
    def test_a_page_entered_in_pieces_is_the_page_entered_whole(self):
        pictures = {}
        for pieces in (False, True):
            with ExitStack() as stack:
                stack.enter_context(mock.patch.object(page_deck, "PIECE_VIEWS",
                                                      page_deck.PIECE_VIEWS if pieces else 0))
                stack.enter_context(mock.patch.object(closed_rows, "LEAST_VIEWS",
                                                      closed_rows.LEAST_VIEWS if pieces else 10 ** 9))
                control = self.make(stack.callback)
                for key in ENTERED:
                    control._ensure_page(key)
                    steps = 0
                    while control.page_deck.enter(key, control.pages[key]):
                        steps += 1
                    closed = [view for view in self.closed(control.pages[key])]
                    if pieces:
                        self.assertGreater(steps, 1, key)
                    else:
                        self.assertEqual(closed, [])
                    control._select_page(key)
                    self.layout(control)
                    closed_rows.bring_back_all(control.pages[key])
                    self.layout(control)
                    pictures[pieces, key] = picture(control.pages[key])
        for key in ENTERED:
            with self.subTest(page=key):
                self.assertEqual(pictures[True, key], pictures[False, key])

    def closed(self, root):
        for view in views(root):
            if isinstance(view, AppKit.NSStackView):
                yield from (piece.view for piece in closed_rows._held(view))

    def test_a_refresh_part_way_in_finds_every_row_in_its_page(self):
        control = self.make()
        control._ensure_page("computers")
        page = control.pages["computers"]
        whole = sum(1 for _ in views(page))
        for _ in range(12):
            self.assertTrue(control.page_deck.enter("computers", page))
        self.assertLess(sum(1 for _ in views(page)), whole)
        control.refresh()
        self.assertFalse(control.page_deck._entering)
        self.assertEqual(page.window(), control.window)
        closed_rows.bring_back_all(page)
        self.assertGreaterEqual(sum(1 for _ in views(page)), whole)


class HiddenPageTests(PageDeckCase):
    def test_zoom_and_resize_reach_only_the_shown_page(self):
        control = self.make()
        self.warm(control)
        content = control.window.contentView()
        for change in ("zoom", "resize"):
            with self.subTest(change=change):
                for key in KEYS:
                    self.assertFalse(control.pages[key].needsLayout(), key)
                if change == "zoom":
                    content.set_zoom(1.1)
                else:
                    control.window.setFrame_display_(((100000, 100000), (1000, 700)), False)
                for key in KEYS:
                    if key != control.page:
                        touched = [type(view).__name__ for view in views(control.pages[key])
                                   if view.needsUpdateConstraints()]
                        self.assertEqual(touched, [], key)
                self.layout(control)

    def test_hidden_pages_take_the_new_size_and_zoom_while_idle(self):
        control = self.make()
        self.warm(control)
        control._change_zoom(1)
        control.window.setFrame_display_(((100000, 100000), (1040, 700)), False)
        width = control.page_host.bounds().size.width
        self.assertAlmostEqual(control.pages[control.page].frame().size.width, width, delta=1)
        self.assertEqual(set(control.page_deck.stale()), set(ENTERED))
        self.until(lambda: self.settled(control))
        for key in ENTERED:
            page = control.pages[key]
            self.assertTrue(page.isHidden(), key)
            self.assertAlmostEqual(page.frame().size.width, width, delta=1, msg=key)
            self.assertAlmostEqual(page.documentView().frame().size.width, width, delta=1, msg=key)

    def test_a_page_shown_before_it_caught_up_has_the_current_width(self):
        control = self.make()
        for key in KEYS:
            control._select_page(key)
            self.layout(control)
        for zoom, width in ((1, 900), (1, 1040), (-1, 760)):
            kept = control.page
            control._change_zoom(zoom)
            control.window.setFrame_display_(((100000, 100000), (width, 700)), False)
            for key in KEYS:
                with self.subTest(page=key, zoom=control._ui_zoom, width=width):
                    control._select_page(key)
                    self.layout(control)
                    page, host = control.pages[key], control.page_host.bounds().size.width
                    self.assertEqual(page.superview(), control.page_host)
                    self.assertAlmostEqual(page.frame().size.width, host, delta=1)
                    # Told of the new zoom, or its sizes stay rounded to the pixels of the old one.
                    if key != kept:
                        self.assertEqual(control.page_deck._slots[key].lens.zoom, control._ui_zoom)
                    # Design holds its document 11 points wider than a 641 point host, as in 1.6.0.
                    self.assertAlmostEqual(page.documentView().frame().size.width, host, delta=12)

    def test_a_kept_page_never_leaves_the_window(self):
        control = self.make()
        self.warm(control)
        probe = _Probe.alloc().initWithFrame_(((0, 0), (1, 1)))
        control.pages["features"].documentView().addSubview_(probe)
        probe.moves = []
        for key in ("features", "design", "features", "overview"):
            control._select_page(key)
            self.layout(control)
            self.until(lambda: self.settled(control))
        control._change_zoom(1)
        control._select_page("features")
        # AppKit announces a move within the window too; leaving it is a move to no window, and has
        # every constraint of the page solved again.
        self.assertNotIn(None, probe.moves)
        self.assertEqual(probe.window(), control.window)

    def test_search_shows_the_page_again_where_it_was(self):
        control = self.make()
        self.warm(control)
        control._select_page("app")
        self.layout(control)
        clip = control.pages["app"].contentView()
        clip.scrollToPoint_((0, 200))
        search = control.settings_filter
        search.set_query("resistance")
        self.assertTrue(control.pages["app"].isHidden())
        search.set_query("")
        self.layout(control)
        self.assertEqual(control.pages["app"].superview(), control.page_host)
        self.assertFalse(control.pages["app"].isHiddenOrHasHiddenAncestor())
        self.assertEqual(clip.bounds().origin.y, 200)


class ArrivingTests(PageDeckCase):
    """A click on a page that is not built yet is answered at once, then filled in."""

    def title_rect(self, control, label):
        rect = label.convertRect_toView_(label.bounds(), control.page_host)
        return rect.origin.x, control.page_host.bounds().size.height - AppKit.NSMaxY(rect), rect.size.height

    def test_the_title_is_where_the_page_will_have_it(self):
        for width in (640, 900, 1500):
            with ExitStack() as stack:
                control = self.make(stack.callback)
                control.window.setFrame_display_(((100000, 100000), (width, 700)), False)
                control._page_warming = True
                for key in ENTERED:
                    with self.subTest(page=key, width=width):
                        before = control.page
                        control._sidebar_select(key)
                        self.layout(control)
                        arriving = control.arriving_page
                        self.assertNotIn(key, control.pages)
                        self.assertEqual(control.page, before)
                        self.assertFalse(arriving.view.isHiddenOrHasHiddenAncestor())
                        self.assertEqual(arriving.view.frame(), control.page_host.frame())
                        self.assertEqual(control.sidebar.selected, key)
                        answered = arriving.title.text, self.title_rect(control, arriving.title.view)
                        self.until(lambda: control._requested_page is None)
                        self.layout(control)
                        self.assertEqual(control.page, key)
                        self.assertTrue(arriving.view.isHidden())
                        title = control.page_titles[key]
                        self.assertEqual(answered[0], title.text)
                        for was, now in zip(answered[1], self.title_rect(control, title.view)):
                            self.assertAlmostEqual(was, now, delta=0.5)

    def test_the_answer_is_light_and_a_built_page_needs_none(self):
        control = self.make()
        control._page_warming = True
        content = control.window.contentView()
        raster(content)
        before = instructions()
        started = time.process_time()
        control._sidebar_select("crossing")
        content.layoutSubtreeIfNeeded()
        raster(content)
        spent = (time.process_time() - started) * 1000
        if before is not None:
            print(f"Mac cold click answered: {(instructions() - before) / 1e6:.0f} million instructions, "
                  f"{spent:.0f} CPU ms", flush=True)
        self.assertLess(spent, 100)
        self.until(lambda: control._requested_page is None)
        control._sidebar_select("overview")
        self.assertTrue(control.arriving_page.view.isHidden())
        self.until(lambda: control.page == "overview")

    def test_a_second_click_and_a_failed_build_leave_nothing_behind(self):
        control = self.make()
        control._page_warming = True
        control._sidebar_select("design")
        control._sidebar_select("app")
        self.assertEqual(control.arriving_page.title.text, control._page_text["app"][0])
        self.until(lambda: control._requested_page is None)
        self.assertEqual((control.page, control.sidebar.selected), ("app", "app"))
        control._sidebar_select("audio")
        with mock.patch.object(control, "_advance_page_slice", side_effect=RuntimeError("synthetic")):
            with self.assertRaises(RuntimeError):
                control._warm_page(None)
        self.assertEqual((control.page, control.sidebar.selected), ("app", "app"))
        self.assertTrue(control.arriving_page.view.isHidden())
        control._sidebar_select("audio")
        self.until(lambda: control._requested_page is None)
        self.assertEqual(control.page, "audio")


class WorkBudgetTests(PageDeckCase):
    def test_first_visit_repeat_and_zoom_stay_within_their_work(self):
        if instructions() is None:
            self.skipTest("this Mac does not count instructions")
        control = self.make()
        self.warm(control)
        content = control.window.contentView()

        def work(change):
            before = instructions()
            change()
            content.layoutSubtreeIfNeeded()
            raster(content)
            return (instructions() - before) / 1e6

        def median(values):
            return sorted(values)[len(values) // 2]

        spent = {key: [work(lambda: control._select_page(key))] for key in KEYS}
        repeats = {key: [] for key in KEYS}
        for _ in range(5):
            for key in KEYS:
                repeats[key].append(work(lambda: control._select_page(key)))
        for key in KEYS:
            spent[key].append(median(repeats[key]))
            control._select_page(key)
            self.until(lambda: self.settled(control))
            spent[key].append(median([work(lambda: control._change_zoom(step)) for step in (1, 1, -1, -1, 0)]))
        for key, measured in spent.items():
            print(f"Mac page work {key}: first={measured[0]:.0f} repeat={measured[1]:.0f} "
                  f"zoom={measured[2]:.0f} million instructions", flush=True)
            for name, value, (_was, now) in zip(("first visit", "repeat", "zoom step"), measured, WORK[key][:3]):
                with self.subTest(page=key, work=name):
                    self.assertLessEqual(value, now * ALLOWANCE)

    def test_a_visit_before_the_page_is_built_stays_within_its_work(self):
        if instructions() is None:
            self.skipTest("this Mac does not count instructions")
        for key in ENTERED:
            with self.subTest(page=key), ExitStack() as stack:
                control = self.make(stack.callback)
                content = control.window.contentView()
                raster(content)
                before = instructions()
                control._select_page(key)
                content.layoutSubtreeIfNeeded()
                raster(content)
                spent = (instructions() - before) / 1e6
                print(f"Mac page work {key}: unbuilt={spent:.0f} million instructions", flush=True)
                self.assertLessEqual(spent, WORK[key][3][1] * ALLOWANCE)

    def test_idle_turns_stay_short(self):
        if instructions() is None:
            self.skipTest("this Mac does not count instructions")
        control = self.make()
        turns, warm = [], control._warm_page

        def measured(timer):
            before = instructions()
            warm(timer)
            turns.append((instructions() - before) / 1e6)

        control._warm_page = measured
        self.warm(control)
        control._change_zoom(1)
        self.until(lambda: self.settled(control))
        print(f"Mac idle turns {len(turns)}: longest={max(turns):.0f} total={sum(turns):.0f} million instructions",
              flush=True)
        self.assertLessEqual(max(turns), IDLE_TURN * ALLOWANCE)


if __name__ == "__main__":
    unittest.main()
