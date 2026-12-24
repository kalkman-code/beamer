from contextlib import ExitStack
import os
import statistics
import time
import unittest
from types import GeneratorType

from Foundation import NSDate, NSRunLoop

from core.tests import waiting
from mac_app.tests.test_window_geometry import offscreen_control_window, kvm_bridge_app
from tools.page_switch_benchmark import instructions

AppKit = kvm_bridge_app.AppKit
FRAME_MS = 1000 / 60
WORK = {
    "overview":  (445, 340, 437, 447),
    "crossing":  (6440, 1400, 765, 770),
    "features":  (2500, 420, 260, 270),
    "design":    (5290, 2070, 1530, 1550),
    "mobile":    (740, 740, 200, 200),
    "transfers": (1860, 345, 195, 200),
    "audio":     (1830, 580, 275, 315),
    "computers": (3360, 1105, 350, 360),
    "readiness": (1500, 380, 180, 185),
    "app":       (4460, 800, 470, 480),
}
DISPATCH_WORK = 20
ALLOWANCE = 1.25
REPEATS = 5


def drain(seconds=0):
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))


def wall(phases):
    return sum(value for name, value in phases.items() if name.endswith("_ms") and name != "cpu_ms")


def raster(content):
    rep = content.bitmapImageRepForCachingDisplayInRect_(content.bounds())
    content.cacheDisplayInRect_toBitmapImageRep_(content.bounds(), rep)
    return rep


class PageSwitchLatencyTests(unittest.TestCase):
    def make_control(self, cleanup):
        control = offscreen_control_window(paired=True, cleanup=cleanup, preload=False)
        window = control.window
        cleanup(control.appearance_watch.stop)
        cleanup(window.close)
        width = int(os.environ.get("BEAMER_PAGE_SWITCH_WIDTH", "900"))
        window.setFrame_display_(((100000, 100000), (width, 700)), False)
        window.contentView().layoutSubtreeIfNeeded()
        self.assertGreater(raster(window.contentView()).pixelsWide(), 0)
        self.assertFalse(window.isVisible())
        self.assertIsNotNone(instructions())
        warm = control._warm_page

        def counted(timer):
            if control._requested_page is not None:
                return warm(timer)
            before = instructions()
            warm(timer)
            self.background += instructions() - before

        self.background = 0
        control._warm_page = counted
        return control

    def wait_until(self, condition):
        waiting.until(lambda: drain(.002) or condition(), "the native run loop never got there")

    def click_and_paint(self, control, key):
        window = control.window
        cpu = time.process_time()
        before, background = instructions(), self.background
        start = time.perf_counter()
        row = control.sidebar.rows[key][1]
        event = AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
            AppKit.NSEventTypeLeftMouseDown, row.convertPoint_toView_((8, 8), None),
            0, 0, window.windowNumber(), None, 1, 1, 1
        )
        row.mouseDown_(event)
        row.mouseUp_(event)
        answered = instructions()
        dispatched = time.perf_counter()
        self.wait_until(lambda: control._requested_page is None)
        drain()
        queued = time.perf_counter()
        content = window.contentView()
        content.layoutSubtreeIfNeeded()
        laid_out = time.perf_counter()
        rep = raster(content)
        painted = time.perf_counter()
        work = instructions() - before - (self.background - background)
        self.assertEqual(control.page, key)
        self.assertFalse(control.pages[key].isHiddenOrHasHiddenAncestor())
        self.assertEqual(control.pages[key].window(), window)
        self.assertGreater(rep.pixelsWide(), 0)
        self.assertFalse(window.isVisible())
        return dict(dispatch_ms=(dispatched - start) * 1000,
                    queued_ms=(queued - dispatched) * 1000,
                    layout_ms=(laid_out - queued) * 1000,
                    raster_ms=(painted - laid_out) * 1000,
                    cpu_ms=(time.process_time() - cpu) * 1000,
                    dispatch_work=(answered - before) / 1e6,
                    work=work / 1e6)

    def check_work(self, label, key, value, column):
        limit = WORK[key][column] * ALLOWANCE
        with self.subTest(visit=label, page=key):
            self.assertLessEqual(value, limit, f"{value:.0f} million instructions")

    def check_dispatch(self, label, key, value):
        with self.subTest(dispatch=label, page=key):
            self.assertLessEqual(value, DISPATCH_WORK * ALLOWANCE, f"{value:.1f} million instructions before the click returned")

    def test_sidebar_click_to_full_paint_within_budget(self):
        control = self.make_control(self.addCleanup)
        keys, initial_page = kvm_bridge_app.pages.KEYS, control.page
        drain()
        control._start_page_warming()
        self.assertEqual(control.page, initial_page)
        work, dispatch = {key: [] for key in keys}, {key: [] for key in keys}

        def visit(key):
            phases = self.click_and_paint(control, key)
            work[key].append(phases["work"])
            dispatch[key].append(phases["dispatch_work"])

        for key in keys:
            visit(key)
        self.wait_until(lambda: control._prepared_pages == set(control._page_text))
        for _ in range(REPEATS):
            for key in keys:
                visit(key)
        for key in keys:
            first, repeats = work[key][0], work[key][1:]
            print(f"Mac switch page={key} first={first:.0f} repeat_median={statistics.median(repeats):.0f} "
                  f"repeat_worst={max(repeats):.0f} dispatch_worst={max(dispatch[key]):.1f} million instructions",
                  flush=True)
            if key != initial_page:
                self.check_work("first", key, first, 0)
            self.check_work("repeat median", key, statistics.median(repeats), 2)
            self.check_work("repeat worst", key, max(repeats), 3)
            self.check_dispatch("sidebar", key, max(dispatch[key]))

    def test_first_click_each_page_before_and_during_warming(self):
        for warming in (False, True):
            for key in kvm_bridge_app.pages.KEYS:
                with ExitStack() as stack:
                    control = self.make_control(stack.callback)
                    control._start_page_warming()
                    if warming:
                        self.wait_until(lambda: bool(control._page_steps))
                    phases = self.click_and_paint(control, key)
                    print(f"Mac early click warming={warming} page={key} "
                          f"paint_ms={wall(phases):.2f} phases={phases}", flush=True)
                    self.check_work(f"warming={warming}", key, phases["work"], 0)
                    self.check_dispatch(f"warming={warming}", key, phases["dispatch_work"])

    def test_first_click_each_page_after_warming(self):
        control = self.make_control(self.addCleanup)
        control._start_page_warming()
        self.wait_until(lambda: control._prepared_pages == set(control._page_text))
        self.assertEqual(control._visited_pages, {control.page})
        for key in kvm_bridge_app.pages.KEYS:
            phases = self.click_and_paint(control, key)
            print(f"Mac ready click page={key} paint_ms={wall(phases):.2f} phases={phases}", flush=True)
            self.check_work("after warming", key, phases["work"], 1)
            self.check_dispatch("after warming", key, phases["dispatch_work"])

    def test_idle_prepares_every_page_within_frame_slices(self):
        from mac_app.tests.test_page_deck import IDLE_TURN
        control = self.make_control(self.addCleanup)
        turns, blocks, block_cpu, steps, paint_steps = [], [], [], [], []
        warm_page, step_page = control._warm_page, control._step_page
        prepare_paint = control._prepare_page_paint

        def measured_step(key):
            work = control._page_steps.get(key)
            while isinstance(work, GeneratorType):
                child = work.gi_yieldfrom or work.gi_frame.f_locals.get("steps")
                if not isinstance(child, GeneratorType):
                    break
                work = child
            location = (work.gi_code.co_name, work.gi_frame.f_lineno) if work else ("start", 0)
            started = time.perf_counter()
            pending = step_page(key)
            steps.append(((time.perf_counter() - started) * 1000, key, location))
            return pending

        def measured_block(timer):
            cpu = time.thread_time()
            started = time.perf_counter()
            before = instructions()
            warm_page(timer)
            turns.append((instructions() - before) / 1e6)
            blocks.append((time.perf_counter() - started) * 1000)
            block_cpu.append((time.thread_time() - cpu) * 1000)

        def measured_paint(key):
            work = prepare_paint(key)
            while True:
                line = work.gi_frame.f_lineno
                started = time.perf_counter()
                try:
                    next(work)
                except StopIteration:
                    return
                finally:
                    paint_steps.append(((time.perf_counter() - started) * 1000, key, line))
                yield

        control._step_page = measured_step
        control._prepare_page_paint = measured_paint
        control._warm_page = measured_block
        first_paint = time.perf_counter()
        control._start_page_warming()
        try:
            self.wait_until(lambda: control._prepared_pages == set(control._page_text))
        finally:
            ready_ms = (time.perf_counter() - first_paint) * 1000
            print(f"Mac idle build pages={len(control.pages)} prepared={len(control._prepared_pages)} "
                  f"ready_ms={ready_ms:.2f} worst_main_thread_ms={max(blocks, default=0):.2f} "
                  f"worst_main_thread_cpu_ms={max(block_cpu, default=0):.2f}", flush=True)
            print("Mac build slowest steps:", sorted(steps, reverse=True)[:20], flush=True)
            print("Mac paint preparation slowest steps:", sorted(paint_steps, reverse=True)[:10], flush=True)
        worst = max(blocks)
        if worst > FRAME_MS:
            print(f"Mac idle slice over a frame: {worst:.1f} ms wall", flush=True)
        print(f"Mac idle turns {len(turns)}: longest={max(turns):.0f} million instructions", flush=True)
        self.assertLessEqual(max(turns), IDLE_TURN * ALLOWANCE)


if __name__ == "__main__":
    unittest.main()
