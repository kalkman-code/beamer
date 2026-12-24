"""Native Qt sidebar event, layout and full raster, with no desktop window."""
import os
import statistics
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from PySide6.QtCore import Qt, QCoreApplication, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
from tools.page_switch_benchmark import assert_budget, instructions, measure
import pages_win
import theme

WORK = {"overview": (135, 100), "crossing": (265, 170), "features": (170, 105), "design": (280, 165),
        "transfers": (155, 100), "audio": (220, 150), "computers": (200, 105), "readiness": (75, 65), "app": (210, 135)}
ALLOWANCE = 1.25


class PageSwitchLatencyTests(unittest.TestCase):
    def test_sidebar_click_to_full_paint_under_100_ms(self):
        app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        with tempfile.TemporaryDirectory() as folder:
            constructing = time.perf_counter()
            window = SyntheticWindow(write_synthetic_settings(Path(folder)), start_after_first_paint=False)
            constructed = time.perf_counter()
            window.full_screen_timer.stop()
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            window.resize(int(os.environ.get("BEAMER_PAGE_SWITCH_WIDTH", "900")), 700)
            window._select_page("app")
            window.show()
            app.processEvents()
            shown = time.perf_counter()
            # The shipped window rasters once on opening, before any click; the first offscreen
            # grab also warms the raster backend before the measured sidebar events.
            window.grab()
            painted = time.perf_counter()
            startup = {"construction_ms": (constructed - constructing) * 1000,
                       "first_show_ms": (shown - constructed) * 1000,
                       "first_paint_ms": (painted - shown) * 1000,
                       "prewarm": os.environ.get("BEAMER_PAGE_SWITCH_PREWARM", "1") == "1"}
            if startup["prewarm"]:
                # start() arms the idle prewarm in the shipped app and it has run by the time a
                # page is clicked; run it to completion here instead of waiting its idle delay.
                window._theme_prewarm_armed = True
                window._schedule_theme_prewarm()
                window._begin_theme_prewarm()
                while window._theme_prewarm_timer.isActive():
                    app.processEvents()
                    time.sleep(.001)
                for _turn in range(3):
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                    app.processEvents()
                startup["prewarm_ms"] = (time.perf_counter() - painted) * 1000
            print(startup, flush=True)
            cold_profiled = False

            def cold_state(stage):
                fit = window.stack.widget(window._page_indexes["crossing"]).column_fit
                signature = fit._content_signature()
                print(dict(cold_crossing_stage=stage, available=fit._available_size(),
                           last=fit._last_fit_size, ledger_fit=fit._ledger_fit,
                           expired=fit._content_expired, remeasure=fit._remeasure,
                           settled=fit.settled_in, fitted_content_matches=signature == fit._fitted_content,
                           decided_content_matches=signature == fit._decided_content), flush=True)

            if os.environ.get("BEAMER_PAGE_SWITCH_COLD_PROFILE") == "1":
                cold_state("prewarm-complete")

            def click_and_paint(key):
                nonlocal cold_profiled
                profile_cold = (key == "crossing" and not cold_profiled
                                and os.environ.get("BEAMER_PAGE_SWITCH_COLD_PROFILE") == "1")
                if profile_cold:
                    cold_state("before-click")
                start, before = time.perf_counter(), instructions()
                button = window.sidebar._buttons[key]
                window.sidebar.navigation_scroll.ensureWidgetVisible(button)
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                dispatched = time.perf_counter()
                if profile_cold:
                    cold_state("after-dispatch")
                queued_phases = {}
                # Include zero-delay fits queued by selection and the resulting layout/paint.
                for turn in range(3):
                    began = time.perf_counter()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                    laid = time.perf_counter()
                    if (key == "crossing" and turn == 0 and not cold_profiled
                            and os.environ.get("BEAMER_PAGE_SWITCH_COLD_PROFILE") == "1"):
                        import cProfile
                        import pstats
                        profiler = cProfile.Profile()
                        profiler.runcall(app.processEvents)
                        pstats.Stats(profiler).sort_stats("cumulative").print_stats(35)
                        cold_profiled = True
                    else:
                        app.processEvents()
                    queued_phases[f"posted_layout_{turn + 1}_ms"] = (laid - began) * 1000
                    queued_phases[f"events_{turn + 1}_ms"] = (time.perf_counter() - laid) * 1000
                laid_out = time.perf_counter()
                image = window.grab()
                painted = time.perf_counter()
                if before is not None:
                    work[key].append((instructions() - before) / 1e6)
                self.assertEqual(window._page, key)
                self.assertTrue(window.stack.currentWidget().isVisible())
                self.assertFalse(image.isNull())
                return dict(dispatch_ms=(dispatched - start) * 1000,
                            queued_layout_ms=(laid_out - dispatched) * 1000,
                            raster_ms=(painted - laid_out) * 1000, **queued_phases)

            work = {key: [] for key in pages_win.KEYS}

            def idle(seconds):
                window.hide()
                app.processEvents()
                end = time.perf_counter() + seconds
                while time.perf_counter() < end:
                    app.processEvents()
                    time.sleep(.01)

            try:
                report = measure(pages_win.KEYS, click_and_paint, idle,
                                 initial_page="app", startup=startup)
                self.assertEqual(set(report["pages"]), set(pages_win.KEYS))
                if not all(work.values()):
                    assert_budget(self, report, median_pages=pages_win.KEYS)
                    return
                spent = {key: (max(values), statistics.median(values)) for key, values in work.items()}
                print("Qt switch million instructions, worst and median:",
                      {key: tuple(map(round, value)) for key, value in spent.items()}, flush=True)
                for key, measured in spent.items():
                    for name, value, limit in zip(("worst", "median"), measured, WORK[key]):
                        with self.subTest(page=key, visit=name):
                            self.assertLessEqual(value, limit * ALLOWANCE)
            finally:
                window.server.stop()
                window.close()
                window.deleteLater()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
