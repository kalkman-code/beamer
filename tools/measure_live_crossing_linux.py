#!/usr/bin/env python3
"""Live crossing cost of the real win_app EffectOverlay on a Linux X server, and the Wayland helper matrix.

`overlay` mode runs the real overlay in this process on DISPLAY (Xvfb, a nested XWayland or a
desktop's XWayland) and plays each style through the real Qt event loop: a 0.4 s push, the
crossing and an arrival, or a switch. It records per frame the generation time (`_tick`) and the
native replay (`paintEvent`) with time.perf_counter, the paint completion times, the delivered
rate against the screen refresh, the frame budget's rate, the surface reservations, and that the
frame clock stops afterwards. `--fixed` builds the overlay exactly as the XWayland helper does
(effect_overlay_x11.create_overlays: one desktop-sized surface). Paint completion is not present
time: Qt hands the frame to X after paintEvent returns.

`matrix` mode is the Wayland side: it drives the real EffectOverlayX11Proxy, whose helper is this
tool's `helper` mode (the real effect_overlay_x11.run_helper with the same counters). Cases: helper
available, XWayland missing (no DISPLAY), helper missing, helper failed at start and helper killed
mid-crossing. A heartbeat timer shows the GUI loop (and so input switching) stays live.

    python tools/measure_live_crossing_linux.py overlay --output out.json [--fixed] [--styles a,b]
        [--scenarios edge,corner,switch] [--palettes default,custom1,custom8] [--frames 120] [--gpu]
    python tools/measure_live_crossing_linux.py matrix --output out.json [--style rupture]

It starts only its own processes (the helper and, with --gpu, `sudo -n intel_gpu_top`) and stops
only those. It reads no settings and writes only --output.
"""

import argparse
import json
import math
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
COLOURS = {"default": "signal", "custom1": "custom:45:#58c8f0",
           "custom8": "custom:45:#58c8f0,#6fe0b0,#e8d24a,#f08a4a,#f05e8a,#a673ec,#4a6cf0,#d0d0d0"}


def percentile(values, fraction):
    values = sorted(values)
    return values[max(0, math.ceil(len(values) * fraction) - 1)] if values else 0.0


def delivered_hz(stamps, gap=0.25):
    """Frames per second over the runs of paint completions; a pause longer than `gap` starts a new run."""
    frames = seconds = 0.0
    run = []
    for stamp in list(stamps) + [None]:
        if run and (stamp is None or stamp - run[-1] > gap):
            if len(run) > 1:
                frames += len(run) - 1
                seconds += run[-1] - run[0]
            run = []
        if stamp is not None:
            run.append(stamp)
    return frames / seconds if seconds > 0 else 0.0


def json_stream(text):
    """The complete objects of intel_gpu_top -J output, which a stopped run leaves unterminated."""
    decoder, objects, index = json.JSONDecoder(), [], 0
    while True:
        start = min((i for i in (text.find("{", index),) if i >= 0), default=-1)
        if start < 0:
            return objects
        try:
            value, index = decoder.raw_decode(text, start)
        except ValueError:
            return objects
        objects.append(value)


def gpu_windows(samples, started, windows):
    """Mean engine busy % and requested/actual frequency per (name, begin, end) wall-clock window.
    Sample i covers [started + sum(periods before it), + its own period]."""
    edges, at = [], started
    for sample in samples:
        period = sample.get("period", {}).get("duration", 0.0) / 1000.0
        edges.append((at, at + period, sample))
        at += period
    def mean(values):
        values = list(values)
        return round(sum(values) / len(values), 3) if values else None

    out = {}
    for name, begin, end in windows:
        inside = [s for a, b, s in edges if a >= begin and b <= end]
        engines, clients = {}, {}
        for sample in inside:
            for engine, values in sample.get("engines", {}).items():
                engines.setdefault(engine, []).append(values.get("busy", 0.0))
            # Per-client Render/3D busy, by process name (the compositor, XWayland, this probe).
            seen = {}
            for client in sample.get("clients", {}).values():
                busy = float(client.get("engine-classes", {}).get("Render/3D", {}).get("busy", 0.0))
                seen[client.get("name", "?")] = seen.get(client.get("name", "?"), 0.0) + busy
            for client, busy in seen.items():
                clients.setdefault(client, []).append(busy)
        out[name] = {"samples": len(inside),
                     "busy_percent": {k: round(sum(v) / len(v), 2) for k, v in engines.items()},
                     "render_busy_by_client": {k: round(sum(v) / len(inside), 2) for k, v in clients.items()
                                               if sum(v) > 0},
                     "freq_actual_mhz": mean(s.get("frequency", {}).get("actual", 0.0) for s in inside),
                     "rc6_percent": mean(s.get("rc6", {}).get("value", 0.0) for s in inside),
                     "power_gpu_w": mean(s.get("power", {}).get("GPU", 0.0) for s in inside),
                     "power_package_w": mean(s.get("power", {}).get("Package", 0.0) for s in inside)}
    return out


def rss_bytes(pid="self"):
    try:
        return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except OSError:
        return None


def instrument():
    """Counters around the real overlay's frame work. Patched on the classes before any overlay
    exists, so subclasses (the helper's MappedOverlay) and Qt's virtual dispatch both see them."""
    import effect_overlay
    from core import design_policy
    stats = {"ticks": 0, "generated": 0, "gen": [], "replay": [], "total": [], "paint_done": [],
             "render_limits": 0, "surface_peak_bytes": 0, "rates": [], "omitted": 0}
    pending = [None]
    tick, paint = effect_overlay.EffectOverlay._tick, effect_overlay.EffectOverlay.paintEvent
    check, reserve = design_policy.check_surfaces, design_policy.SURFACES.reserve

    def timed_tick(self):
        stats["ticks"] += 1
        before = self._generation_elapsed
        tick(self)
        # The overlay stores each frame's generation time just before it asks for a paint; a new
        # value means this tick generated a frame. Its own value is what FrameBudget sees.
        if self._generation_elapsed != before:
            stats["generated"] += 1
            pending[0] = self._generation_elapsed

    def timed_paint(self, event):
        began = time.perf_counter()
        paint(self, event)
        done = time.perf_counter()
        if self._pens and pending[0] is not None:
            stats["gen"].append(pending[0])
            stats["replay"].append(done - began)
            stats["total"].append(pending[0] + done - began)
            stats["paint_done"].append(done)
        pending[0] = None
        rate = self._budget.rate
        if not stats["rates"] or stats["rates"][-1] != rate:
            stats["rates"].append(rate)
        stats["omitted"] += int(bool(self._budget.omitted))

    def counted_check(surfaces):
        try:
            check(surfaces)
        except design_policy.RenderLimit:
            stats["render_limits"] += 1
            raise

    def counted_reserve(owner, surfaces):
        reserve(owner, surfaces)
        stats["surface_peak_bytes"] = max(stats["surface_peak_bytes"], design_policy.SURFACES.used)

    effect_overlay.EffectOverlay._tick = timed_tick
    effect_overlay.EffectOverlay.paintEvent = timed_paint
    design_policy.check_surfaces = counted_check
    design_policy.SURFACES.reserve = counted_reserve
    return stats


def summarise(stats, refresh):
    total = stats["total"]
    return {"frames": len(total), "ticks": stats["ticks"], "generated": stats["generated"],
            "gen_p95_ms": round(percentile(stats["gen"], .95) * 1e3, 3),
            "replay_p95_ms": round(percentile(stats["replay"], .95) * 1e3, 3),
            "total_p50_ms": round(percentile(total, .5) * 1e3, 3),
            "total_p95_ms": round(percentile(total, .95) * 1e3, 3),
            "total_max_ms": round(max(total) * 1e3, 3) if total else 0.0,
            "delivered_hz": round(delivered_hz(stats["paint_done"]), 2), "refresh_hz": refresh,
            "render_limits": stats["render_limits"],
            "surface_peak_mib": round(stats["surface_peak_bytes"] / 1048576, 2),
            "budget_rates": stats["rates"], "omitted_frames": stats["omitted"]}


def reset(stats):
    for key, value in stats.items():
        stats[key] = [] if isinstance(value, list) else 0


def pump(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.001)


def play(app, overlay, style, scenario, desk, refresh):
    """One crossing (or switch) through the real overlay API at pointer-event pace."""
    from PySide6.QtCore import QPointF
    x0, y0, w, h = desk
    step = 1.0 / refresh
    if scenario == "switch":
        overlay.switched(QPointF(x0 + w / 2, y0 + h / 2), style)
    else:
        part = "top_right" if scenario == "corner" else None
        at = QPointF(x0 + w - 1, y0 if part else y0 + h * .45)
        land = QPointF(x0 + 2, y0 + 4 if part else y0 + h * .45)
        ramp = int(.4 * refresh)
        for index in range(ramp):
            overlay.push("right", (index + 1) / ramp, False, cursor=at, part=part)
            pump(app, step)
        overlay.push("right", 1.0, True, cursor=at, part=part)
        overlay.arrive("edge", "left", land)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and (overlay._timer.isActive() or overlay.player.busy):
        pump(app, .01)
    return time.monotonic() < deadline


def overlay_mode(args):
    os.environ["QT_QPA_PLATFORM"] = "xcb"
    if not os.environ.get("DISPLAY"):
        raise SystemExit("overlay mode needs DISPLAY")
    sys.path[:0] = [str(ROOT / "win_app"), str(ROOT)]
    stats = instrument()
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QGuiApplication
    from core import effects
    import effect_overlay
    import effect_overlay_x11
    import theme
    app = QApplication([])
    theme.init_fonts()
    gpu = start_gpu(args) if args.gpu else None

    def make():
        # A fresh overlay per row keeps rows independent: a RenderLimit leaves an overlay's budget
        # at rate 0 for the rest of its life (see the sticky row below).
        return effect_overlay_x11.create_overlays() if args.fixed else (effect_overlay.EffectOverlay(), None)

    def discard(pair):
        pair[0].stop()
        for widget in pair:
            if widget is not None:
                widget.close()
                widget.deleteLater()
        pump(app, .05)

    box = effect_overlay.desktop_box()
    desk = (box.x(), box.y(), box.width(), box.height())
    screens = QGuiApplication.screens()
    refresh = round(max(s.refreshRate() for s in screens), 2)
    styles = [s for s in args.styles.split(",") if s] or list(effects.EFFECT_IDS)
    switch_styles = ["locator"] + list(effects.SWITCH_ONLY_EFFECT_IDS) + styles
    pump(app, 2.0)
    idle_begin = time.time()
    pump(app, 2.0)
    windows = [("idle-before", idle_begin, time.time())]
    rows = []

    def run_row(overlay, style, scenario, palette, label=None):
        overlay.configure("rupture" if scenario == "switch" else style, COLOURS[palette])
        reset(stats)
        cpu0, rss0, began = time.process_time(), rss_bytes(), time.time()
        crossings, clean = 0, True
        while crossings < args.max_crossings and (crossings == 0 or len(stats["total"]) < args.frames):
            crossings += 1
            clean = play(app, overlay, style, scenario, desk, refresh) and clean
            if not stats["total"] and (stats["render_limits"] or not overlay._budget.rate):
                break
        active_end = time.time()
        ticks_before = stats["ticks"]
        pump(app, args.idle_seconds)
        row = dict(style=label or style, scenario=scenario, palette=palette, crossings=crossings,
                   **summarise(stats, refresh), idle_ticks_after=stats["ticks"] - ticks_before,
                   timer_active_after=overlay._timer.isActive(), finished=clean,
                   cpu_seconds=round(time.process_time() - cpu0, 4),
                   cpu_percent_row=round(100 * (time.process_time() - cpu0) / max(1e-9, time.time() - began), 2),
                   rss_before_mib=round(rss0 / 1048576, 1), rss_after_mib=round(rss_bytes() / 1048576, 1))
        row["within_8ms"] = row["frames"] > 0 and row["total_p95_ms"] <= 8.0
        row["surface_ok"] = row["render_limits"] == 0 and row["surface_peak_mib"] <= 32
        rows.append(row)
        windows.append((f"{row['style']}/{scenario}/{palette}", began, active_end))
        print(json.dumps({k: row[k] for k in ("style", "scenario", "palette", "frames", "total_p95_ms",
                                              "delivered_hz", "render_limits", "idle_ticks_after")}), flush=True)
        return row

    for palette in args.palettes.split(","):
        for scenario in args.scenarios.split(","):
            names = switch_styles if scenario == "switch" and palette == "default" else styles
            if palette != "default":
                names = [s for s in ("glow", "beam") if s in (args.custom_styles or "glow,beam").split(",")]
                if scenario == "switch":
                    continue
            for style in names:
                pair = make()
                run_row(pair[0], style, scenario, palette)
                discard(pair)
    limited = next((r for r in rows if r["render_limits"]), None)
    if limited is not None and args.sticky_style:
        # Same overlay: the over-budget style, then a small one. Frames > 0 on the second means
        # a RenderLimit does not outlive its crossing.
        pair = make()
        run_row(pair[0], limited["style"], limited["scenario"], limited["palette"],
                label=f"sticky-first:{limited['style']}")
        run_row(pair[0], args.sticky_style, "edge", "default", label=f"sticky-then:{args.sticky_style}")
        discard(pair)
    idle_begin = time.time()
    pump(app, 2.0)
    windows.append(("idle-after", idle_begin, time.time()))
    report = dict(mode="overlay", fixed=args.fixed, display=os.environ.get("DISPLAY"),
                  session=os.environ.get("XDG_SESSION_TYPE"), desk=desk, refresh_hz=refresh,
                  device_pixel_ratio=max(s.devicePixelRatio() for s in screens),
                  screens=[[s.geometry().x(), s.geometry().y(), s.geometry().width(), s.geometry().height(),
                            s.refreshRate()] for s in screens],
                  label=args.label, load_average=os.getloadavg(),
                  max_rss_mib=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
                  note="perf_counter generation (_tick) and replay (paintEvent); paint completion, not present",
                  rows=rows)
    if gpu is not None:
        report["gpu"] = stop_gpu(gpu, windows)
    Path(args.output).write_text(json.dumps(report, indent=1) + "\n")
    fails = [r for r in rows if not (r["within_8ms"] and r["surface_ok"] and r["finished"]
                                     and r["frames"] >= args.frames and not r["timer_active_after"]
                                     and not r["idle_ticks_after"])]
    print(f"rows={len(rows)} fails={len(fails)}")
    return 1 if fails else 0


def start_gpu(args):
    path = Path(args.output).with_suffix(".gpu.json")
    stream = path.open("w")
    process = subprocess.Popen(["sudo", "-n", "intel_gpu_top", "-J", "-s", str(args.gpu_period_ms)],
                               stdout=stream, stderr=subprocess.DEVNULL, start_new_session=True)
    time.sleep(.3)
    return process, stream, path, time.time()


def stop_gpu(gpu, windows):
    process, stream, path, started = gpu
    # sudo forwards SIGINT to its own intel_gpu_top child; this tool started both.
    if process.poll() is None:
        process.send_signal(signal.SIGINT)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    stream.close()
    samples = json_stream(path.read_text())
    if not samples:
        return {"error": "intel_gpu_top produced no samples", "raw": str(path)}
    return {"raw": str(path), "started": started, "windows": gpu_windows(samples, started, windows)}


def helper_mode(args):
    """The real XWayland helper with the overlay counters; writes them when its input closes."""
    sys.path[:0] = [str(ROOT / "win_app"), str(ROOT)]
    stats = instrument()
    import effect_overlay_x11
    code = effect_overlay_x11.run_helper()
    Path(args.stats).write_text(json.dumps(dict(summarise(stats, None), max_rss_mib=round(
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1))) + "\n")
    return code


def matrix_mode(args):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path[:0] = [str(ROOT / "win_app"), str(ROOT)]
    from PySide6.QtCore import QRect, QTimer
    from PySide6.QtWidgets import QApplication
    from core import design_policy
    import effect_overlay
    import effect_overlay_x11
    app = QApplication([])
    out = Path(args.output)
    display = os.environ.get("DISPLAY")
    desk = QRect(0, 0, 1920, 1080)
    beats = []
    heartbeat = QTimer()
    heartbeat.setInterval(10)
    heartbeat.timeout.connect(lambda: beats.append(time.monotonic()))
    heartbeat.start()
    in_process = []
    original_init = effect_overlay.EffectOverlay.__init__

    def counting_init(self, *a, **k):
        in_process.append(1)
        original_init(self, *a, **k)
    effect_overlay.EffectOverlay.__init__ = counting_init

    def case(name, environ, popen_factory, kill_after=None, terminate_at_start=False):
        failures, spawned, calls = [], [], []
        stats_path = out.with_name(f"{out.stem}-{name}-helper.json")
        stats_path.unlink(missing_ok=True)

        def popen(argv, **kwargs):
            proc = popen_factory(argv, stats_path, kwargs)
            spawned.append(proc)
            return proc
        saved = dict(os.environ)
        os.environ.clear()
        os.environ.update(environ)
        try:
            wayland = True
            offered = effect_overlay_x11.available(wayland, os.environ)
            beats.clear()
            began = time.monotonic()
            helper_rss = []
            if offered:
                proxy = effect_overlay_x11.EffectOverlayX11Proxy(on_failure=lambda: failures.append(time.monotonic()),
                                                                 popen=popen)
                for crossing in range(args.crossings):
                    proxy.configure(args.style, "signal")
                    if terminate_at_start and spawned:
                        spawned[-1].terminate()
                    for index in range(24):
                        t = time.perf_counter()
                        proxy.push("right", (index + 1) / 24, False, cursor=QRect(1919, 486, 1, 1).topLeft(),
                                   desk=desk)
                        calls.append(time.perf_counter() - t)
                        pump(app, 1 / 60)
                        if kill_after is not None and crossing == 0 and index == kill_after and spawned:
                            spawned[-1].kill()
                        if spawned and spawned[-1].poll() is None:
                            helper_rss.append(rss_bytes(spawned[-1].pid) or 0)
                    t = time.perf_counter()
                    proxy.push("right", 1.0, True, cursor=QRect(1919, 486, 1, 1).topLeft(), desk=desk)
                    proxy.arrive("edge", "left", 2.0, 486.0, [0, 0, 1920, 1080])
                    calls.append(time.perf_counter() - t)
                    for _ in range(150):
                        pump(app, .01)
                        if spawned and spawned[-1].poll() is None:
                            helper_rss.append(rss_bytes(spawned[-1].pid) or 0)
                    t = time.perf_counter()
                    proxy.switched(960.0, 540.0, [0, 0, 1920, 1080], "locator")
                    calls.append(time.perf_counter() - t)
                    pump(app, 1.5)
                failed = proxy.failed
                proxy.stop()
                for proc in spawned:
                    if proc.stdin is not None and not proc.stdin.closed:
                        proc.stdin.close()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                timer_after = proxy._timer.isActive() if proxy._timer is not None else False
            else:
                failed, timer_after = None, False
                pump(app, 2.0)
            gaps = [b - a for a, b in zip(beats, beats[1:])]
            helper = json.loads(stats_path.read_text()) if stats_path.exists() else None
            return dict(case=name, display=os.environ.get("DISPLAY"), helper_offered=offered,
                        helpers_started=len(spawned), helper_exit=[p.returncode for p in spawned],
                        proxy_failed=failed, on_failure_calls=len(failures), proxy_timer_active_after=timer_after,
                        in_process_overlays=len(in_process), parent_surface_bytes=design_policy.SURFACES.used,
                        proxy_call_max_ms=round(max(calls) * 1e3, 3) if calls else None,
                        heartbeat_max_gap_ms=round(max(gaps) * 1e3, 1) if gaps else None,
                        heartbeats=len(beats), seconds=round(time.monotonic() - began, 2),
                        helper_rss_peak_mib=round(max(helper_rss) / 1048576, 1) if helper_rss else None,
                        helper=helper)
        finally:
            os.environ.clear()
            os.environ.update(saved)

    def real_helper(argv, stats_path, kwargs):
        return subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), "helper",
                                 "--stats", str(stats_path)], **kwargs)

    def missing_helper(argv, stats_path, kwargs):
        raise FileNotFoundError(argv[0])

    base = dict(os.environ)
    base.pop("WAYLAND_DISPLAY", None)
    cases = []
    if display:
        cases.append(case("available", dict(base, DISPLAY=display), real_helper))
        cases.append(case("killed-mid-crossing", dict(base, DISPLAY=display), real_helper, kill_after=12))
    cases.append(case("xwayland-missing", {k: v for k, v in base.items() if k != "DISPLAY"}, real_helper))
    cases.append(case("helper-missing", dict(base, DISPLAY=display or ":0"), missing_helper))
    if display:
        # SIGTERM before its first frame; an unreachable DISPLAY would make Qt abort() and dump core.
        cases.append(case("helper-fails-at-start", dict(base, DISPLAY=display), real_helper,
                          terminate_at_start=True))
    heartbeat.stop()
    report = dict(mode="matrix", style=args.style, crossings=args.crossings, label=args.label,
                  helper_display=display, load_average=os.getloadavg(), cases=cases)
    out.write_text(json.dumps(report, indent=1) + "\n")
    for row in cases:
        print(json.dumps({k: v for k, v in row.items() if k != "helper"}), flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="mode", required=True)
    over = sub.add_parser("overlay")
    over.add_argument("--output", required=True)
    over.add_argument("--fixed", action="store_true")
    over.add_argument("--styles", default="")
    over.add_argument("--custom-styles", default="glow,beam")
    over.add_argument("--scenarios", default="edge,corner,switch")
    over.add_argument("--palettes", default="default,custom1,custom8")
    over.add_argument("--frames", type=int, default=120)
    over.add_argument("--max-crossings", type=int, default=6)
    over.add_argument("--idle-seconds", type=float, default=1.0)
    over.add_argument("--gpu", action="store_true")
    over.add_argument("--gpu-period-ms", type=int, default=100)
    over.add_argument("--sticky-style", default="thread",
                      help="after any RenderLimit row, play this style on the same overlay; empty skips")
    over.add_argument("--label", default="")
    helper = sub.add_parser("helper")
    helper.add_argument("--stats", required=True)
    matrix = sub.add_parser("matrix")
    matrix.add_argument("--output", required=True)
    matrix.add_argument("--style", default="rupture")
    matrix.add_argument("--crossings", type=int, default=2)
    matrix.add_argument("--label", default="")
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.error("Linux only")
    return {"overlay": overlay_mode, "helper": helper_mode, "matrix": matrix_mode}[args.mode](args)


if __name__ == "__main__":
    sys.exit(main())
