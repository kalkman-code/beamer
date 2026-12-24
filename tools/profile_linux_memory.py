"""Soak an isolated Xvfb Beamer with native and Python heap instrumentation.

Run only with a synthetic HOME, private X server, and heaptrack. Platform input
in the loopback fixtures is synthetic; Qt clipboard ownership is real X11.
"""
import keychain_guard  # noqa: F401
import argparse
import collections
import gc
import json
import os
from pathlib import Path
import sys
import threading
import time
import tracemalloc
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=3600)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--report-every", type=float, default=300)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not os.environ.get("LINUXLEAK_ISOLATED") or not os.environ.get("DISPLAY"):
        parser.error("requires LINUXLEAK_ISOLATED and a private DISPLAY")
    args.output.mkdir(parents=True, exist_ok=True)
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QTimer
    from PySide6.QtWidgets import QApplication, QWidget
    from win_app.tests.test_pages_win import CrossingPageTest
    from core.tests.test_crossing_e2e import Sides
    from core.tests.test_clipboard_stress import ClipboardWireStress
    from core.tests.test_file_transfer import TransfersTest
    import clipboard_x11
    import capture_x11
    import inject_x11

    fixture = CrossingPageTest()
    os.environ["QT_QPA_PLATFORM"] = "xcb"
    try:
        fixture.setUp()
    except BaseException:
        fixture.doCleanups()
        raise
    app = QApplication.instance()
    if app.platformName() != "xcb":
        fixture.doCleanups()
        raise RuntimeError(app.platformName())
    window = fixture.page
    window.setAttribute(__import__("PySide6.QtCore", fromlist=["Qt"]).Qt.WidgetAttribute.WA_DontShowOnScreen, False)
    window.show()
    counts = collections.Counter()
    start = time.monotonic()
    baseline = None
    next_report = 0
    tracemalloc.start(10)

    def events():
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def report(final=False):
        nonlocal baseline
        events()
        gc.collect()
        snapshot = tracemalloc.take_snapshot()
        source = snapshot.filter_traces((tracemalloc.Filter(True, str(ROOT / "core") + "/*"),
                                           tracemalloc.Filter(True, str(ROOT / "win_app") + "/*")))
        if baseline is None:
            baseline = source
        growth = source.compare_to(baseline, "lineno")
        status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
        receipt = {"elapsed": round(time.monotonic() - start, 3), "final": final,
                   "platform": app.platformName(), "version": (ROOT / "VERSION").read_text().strip(),
                   "counts": dict(counts), "rss_kib": int(status["VmRSS"].split()[0]),
                   "fd": len(list(Path("/proc/self/fd").iterdir())),
                   "threads": threading.active_count(), "widgets": len(app.allWidgets()),
                   "children": len(window.findChildren(QWidget)),
                   "python_bytes": tracemalloc.get_traced_memory()[0],
                   "application_bytes": sum(item.size for item in source.statistics("filename")),
                   "growth": [str(item) for item in growth[:15]]}
        print(json.dumps(receipt), flush=True)
        with (args.output / "samples.jsonl").open("a") as out:
            out.write(json.dumps(receipt) + "\n")
        if final:
            source.dump(str(args.output / "final.tracemalloc"))

    def case(cls, method, label):
        result = unittest.TestResult()
        cls(method).run(result)
        if not result.wasSuccessful() or result.skipped:
            raise RuntimeError((label, result.errors, result.failures, result.skipped))
        counts[label] += 1

    try:
        # Warm-up crosses the same paths as the measured phase.
        while True:
            tick = time.monotonic()
            for side in ("left", "right", "top", "bottom"):
                fixture.ways(methods=("edge",), side=side)
                window._refresh_window()
                events()
                counts["ui_refresh"] += 1
            text = f"Linux leak loop {counts['clipboard_native']}: café 日本語" * 20
            assert clipboard_x11.set_contents(text, None)
            assert clipboard_x11.read_contents()[0] == text
            counts["clipboard_native"] += 1
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: app.activePopupWidget().close() if app.activePopupWidget() else None)
            for show_menu in (window._show_profile_delete_menu,
                              lambda: window._profile_tab_menu("desk", window.profile_choice, QPoint())):
                timer.start(0)
                try:
                    show_menu()
                finally:
                    timer.stop()
                events()
                counts["profile_menu"] += 1
            native_capture = capture_x11._Connection()
            try:
                native_injector = inject_x11._Connection()
                try:
                    native_injector.move_to(100, 100)
                    native_capture.keymap.reload()
                    native_capture.events(.001)
                finally:
                    native_injector.close()
            finally:
                native_capture.close()
            counts["native_input_lifetime"] += 1
            case(Sides, "test_each_side_from_the_macs_map", "crossing")
            case(ClipboardWireStress, "test_rapid_successive_unicode_copies_keep_order_and_reach_the_newest_copy", "clipboard_wire")
            case(TransfersTest, "test_explicit_accept_and_empty_folders_and_bounded_stop_wait", "transfer")
            events()
            elapsed = time.monotonic() - start
            if elapsed >= next_report:
                report()
                next_report = elapsed + args.report_every
            if elapsed >= args.seconds:
                report(final=True)
                break
            while time.monotonic() - tick < args.interval:
                events()
                time.sleep(.02)
    finally:
        fixture.doCleanups()
        events()
        tracemalloc.stop()


if __name__ == "__main__":
    main()
