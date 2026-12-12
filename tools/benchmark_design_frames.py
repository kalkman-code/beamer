#!/usr/bin/env python3
"""Repeatable offscreen Qt Design-page and preview timings on Windows or Linux.

The fixture never loads the installed application's settings, tray or input hooks.
Use the same script, scale, source roots and arguments for before/after comparisons.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import cProfile
import io
import json
import math
import os
from pathlib import Path
import platform
import pstats
import subprocess
import sys
import tempfile
import time
from unittest import mock


def distribution(values):
    values = sorted(values)
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "mean": round(sum(values) / len(values), 3),
        "p50": round(values[math.ceil(len(values) * .5) - 1], 3),
        "p95": round(values[math.ceil(len(values) * .95) - 1], 3),
        "p99": round(values[math.ceil(len(values) * .99) - 1], 3),
        "max": round(values[-1], 3),
        "over_16_ms": sum(value > 16 for value in values),
        "over_25_ms": sum(value > 25 for value in values),
        "over_34_ms": sum(value > 34 for value in values),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=float, default=3.0)
    parser.add_argument("--resize-frames", type=int, default=160)
    parser.add_argument("--scale", default="1.5")
    parser.add_argument("--effects", default="glow,beam,filings,jacquard")
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--paint-events", action="store_true",
                        help="instrument every native paint event; use only for diagnosis, not the frame budget")
    parser.add_argument("--assert-resize-budget", action="store_true")
    args = parser.parse_args()
    if sys.platform == "darwin":
        parser.error("GUI Python must not run on a busy Mac; run this on Windows or Linux")
    if args.seconds <= 0 or args.resize_frames < 2:
        parser.error("seconds must be positive and resize-frames at least two")
    root = args.source_root.resolve()
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_SCALE_FACTOR"] = args.scale
    os.environ["BEAMER_NO_AUTOSTART"] = "1"
    sys.path[:0] = [str(root / "win_app"), str(root / "win_app" / "tests"), str(root)]

    from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer, Qt
    from PySide6.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget
    from PySide6 import __version__ as qt_version
    from core import design_policy
    import effect_previews
    import kvm_bridge_win as kvm
    import theme
    from test_settings_layout_acceptance import SyntheticWindow, responder_harness, write_synthetic_settings

    class Meter:
        def __init__(self):
            self.active = False
            self.clear()

        def clear(self):
            self.times = defaultdict(list)
            self.counts = defaultdict(int)
            self.previous_paints = {}

        def wrap(self, owner, name, metric):
            original = getattr(owner, name)

            def measured(*call_args, **kwargs):
                if not self.active:
                    return original(*call_args, **kwargs)
                started = time.perf_counter()
                if metric == "preview_paint" and getattr(call_args[0], "playing_since", None) is not None:
                    previous = self.previous_paints.get(call_args[0])
                    if previous is not None:
                        self.times["preview_frame_interval"].append((started - previous) * 1000)
                    self.previous_paints[call_args[0]] = started
                try:
                    return original(*call_args, **kwargs)
                finally:
                    self.times[metric].append((time.perf_counter() - started) * 1000)

            setattr(owner, name, measured)

        def report(self):
            return {"timings_ms": {name: distribution(values) for name, values in self.times.items()},
                    "counts": dict(self.counts)}

    meter = Meter()

    class TimedApplication(QApplication):
        def notify(self, receiver, event):
            if not meter.active or event.type() != QEvent.Type.Paint:
                return super().notify(receiver, event)
            started = time.perf_counter()
            try:
                return super().notify(receiver, event)
            finally:
                meter.times["native_paint_event"].append((time.perf_counter() - started) * 1000)

    app = (TimedApplication if args.paint_events else QApplication)([])
    theme.init_fonts()
    app.setFont(theme.font(theme.TYPE["body"]))
    meter.wrap(effect_previews.EffectStill, "paintEvent", "preview_paint")
    meter.wrap(effect_previews.EffectStill, "_paint_still", "scene_generation_and_replay")
    meter.wrap(effect_previews, "replay", "native_replay")
    meter.wrap(effect_previews, "_feather", "feather")
    meter.wrap(effect_previews, "_shadow", "shadow")
    meter.wrap(kvm.ColumnFit, "fit", "column_fit")
    original_scene = effect_previews.effects.preview_still_scene

    def scene(*call_args, **kwargs):
        started = time.perf_counter()
        result = original_scene(*call_args, **kwargs)
        if meter.active:
            meter.times["scene_generation"].append((time.perf_counter() - started) * 1000)
            meter.counts["recorded_operations"] += sum(len(pen.ops) for pen in result["pens"])
            meter.counts["recorded_segments"] += sum(len(op[1]) for pen in result["pens"] for op in pen.ops)
        return result

    effect_previews.effects.preview_still_scene = scene

    def settle(milliseconds=300):
        loop = QEventLoop()
        QTimer.singleShot(milliseconds, loop.quit)
        loop.exec()

    def measure(duration, action=None, interval=16):
        meter.clear()
        loop = QEventLoop()
        clock = QTimer()
        clock.setTimerType(Qt.TimerType.PreciseTimer)
        last = None
        frames = 0

        def tick():
            nonlocal last, frames
            now = time.perf_counter()
            if last is not None:
                meter.times["callback_interval"].append((now - last) * 1000)
            last = now
            if action is not None:
                started = time.perf_counter()
                action(frames)
                meter.times["request_work"].append((time.perf_counter() - started) * 1000)
            frames += 1
            if action is not None and frames >= args.resize_frames:
                loop.quit()

        clock.timeout.connect(tick)
        clock.start(interval)
        QTimer.singleShot(round(duration * 1000), loop.quit)
        meter.active = True
        started, cpu = time.perf_counter(), time.process_time()
        loop.exec()
        meter.active = False
        clock.stop()
        result = meter.report()
        result["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        # Process CPU time per wall second, in ms: 1000 is one core kept busy.
        result["cpu_ms_per_s"] = round((time.process_time() - cpu) * 1000 / result["elapsed_seconds"], 1)
        return result

    scratch = root / "win_app" / ".test-tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    results = {}
    with tempfile.TemporaryDirectory(prefix="design-frame-benchmark-", dir=scratch) as fixture:
        with mock.patch.object(responder_harness, "free_port", return_value=24820):
            window = SyntheticWindow(write_synthetic_settings(Path(fixture)))
        window.full_screen_timer.stop()
        window.refresh_timer.stop()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        window.resize(1100, 900)
        window._select_page("design")
        window.show()
        settle()
        results["design_page_idle"] = measure(1.0)

        def resize(frame):
            # Cross the 640/800 DIP sidebar breakpoints and the capped page-column width.
            width = round(850 + 300 * math.sin(frame * 2 * math.pi / 80))
            window.resize(width, 900)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            app.processEvents()

        results["design_page_resize"] = measure(args.resize_frames * .1 + 2, resize)
        window.resize(1100, 900)
        settle()
        page = max((area for area in window.findChildren(QScrollArea) if area.isVisible()),
                   key=lambda area: area.verticalScrollBar().maximum())
        bar = page.verticalScrollBar()

        def scroll(frame):
            # Down and back through the whole page, a wheel notch's worth per frame.
            span = max(1, bar.maximum())
            bar.setValue(round(span * (1 - abs(1 - 2 * (frame * 40 % (2 * span)) / (2 * span)))))
            app.processEvents()

        results["design_page_scroll"] = measure(args.resize_frames * .1 + 2, scroll)
        bar.setValue(0)
        settle()
        if hasattr(window, "_open_design_picker"):
            window._open_design_picker()
            settle()
            results["design_picker_idle"] = measure(1.0)
            library = window.glow_style_choice
            library._on_audition(library._family_groups[0][1][0][0])
            settle(200)
            results["design_picker_preview"] = measure(args.seconds)
            library._on_audition(None)
            settle(100)
        window.hide()
        window.tile_hover.stop()
        window.preview_loop.run(False)
        settle(100)

        stage = QWidget()
        stage.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        stage.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        stage.resize(620, 200)
        layout = QVBoxLayout(stage)
        preview = effect_previews.LibraryPreview("glow", ("#66d5ff", "#9d88ff"))
        layout.addWidget(preview)
        stage.show()
        settle()
        hover = effect_previews.TileHover(window.preview_loop)
        for effect in args.effects.split(","):
            preview.set_effect(effect, effect, False)
            preview._frame_budget = design_policy.FrameBudget(preview=True)
            settle(100)
            hover.enter(preview)
            # Exclude the explicit hover-intent delay from steady-state frame timing.
            settle(200)
            result = measure(args.seconds)
            result["remaining_rate"] = preview._frame_budget.rate
            result["preview_size_dip"] = [preview.width(), preview.height()]
            result["device_pixel_ratio"] = preview.devicePixelRatioF()
            results[f"preview_{effect}"] = result
            hover.stop()
            settle(200)
        stage.close()
        window.server.stop()
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()

    try:
        revision = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        revision = "unknown"
    report = {"schema": 1, "source_revision": revision, "platform": platform.platform(),
              "python": platform.python_version(), "pyside": qt_version, "scale": args.scale,
              "rendering": "offscreen Qt raster; no desktop compositor or display scanout",
              "reduced_motion": effect_previews.system_reduced_motion(),
              "arguments": {"seconds_per_effect": args.seconds, "resize_frames": args.resize_frames,
                            "resize_request_interval_ms": 16, "effects": args.effects.split(","),
                            "paint_event_instrumentation": args.paint_events},
              "results": results}
    resize_work = results["design_page_resize"]["timings_ms"]["request_work"]
    report["resize_budget"] = {"p95_limit_ms": 16, "max_limit_ms": 25,
                               "passed": resize_work["p95"] < 16 and resize_work["max"] < 25}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"source={revision} platform={sys.platform} scale={args.scale} output={args.output}")
    for phase, result in results.items():
        timings = result["timings_ms"]
        print(phase, json.dumps({key: timings[key] for key in
                               ("callback_interval", "preview_frame_interval", "preview_paint", "column_fit")
                               if key in timings}, separators=(",", ":")))
    print("cpu_ms_per_s", json.dumps({phase: result["cpu_ms_per_s"] for phase, result in results.items()},
                                     separators=(",", ":")))
    print("resize_budget", json.dumps(report["resize_budget"], separators=(",", ":")))
    if args.assert_resize_budget and not report["resize_budget"]["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    if "--profile" in sys.argv:
        profiler = cProfile.Profile()
        profiler.enable()
        main()
        profiler.disable()
        buffer = io.StringIO()
        pstats.Stats(profiler, stream=buffer).sort_stats("cumulative").print_stats(30)
        print(buffer.getvalue())
    else:
        main()
