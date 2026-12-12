"""Live crossing effects on a real Mac display: CPU, display-link deadlines, GPU and WindowServer cost.

Unlike measure_effect_frames.py this opens the app's own EffectsOverlay and EdgeGlow panels on the
real screen, paced by the real display link, so it is run only on a Mac whose screen nobody is
watching closely. It never reads settings, starts input capture, hides the cursor, takes a screen
image or asks for a permission: the cursor hooks are replaced with no-ops and the controller is a
synthetic stand-in. Every case plays push, crossing and arrival (or a switch) on the main display.

    mac_app/.venv/bin/python -B tools/measure_live_crossing_mac.py --output out.json
        [--styles glow,beam,rupture] [--scenarios edge,corner,notch,switch] [--palettes default,custom1,custom8]

Per case it records, per completed frame, generation and native replay (time.perf_counter, the
overlay's own counters), the commit time against the display link's target timestamp, the peak
backing reserved, the frame budget's rate, display-link ticks after the effect ended (the idle
clock must stop), this process's GPU time and CPU time, WindowServer CPU time and the system GPU
device utilisation. GPU utilisation is system-wide and sampled; it is evidence of cost, not a
per-frame GPU timing. Present is inferred from the deadline: a frame committed after its
display-link target cannot have been composited for that refresh.
"""
import argparse
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
WORK_MS = 8.0
SURFACE_MIB = 32.0
MIN_FRAMES = 120


def percentile(values, fraction):
    values = sorted(values)
    return values[max(0, math.ceil(len(values) * fraction) - 1)] if values else None


def summarise(frames, ticks, refresh, tail_ticks, active_seconds):
    """Pure arithmetic over one case. `frames` holds dicts with gen_ms, total_ms and margin_ms (the
    display-link target minus commit time, negative when late); `ticks` is the count of display-link
    callbacks while the effect played."""
    totals = [f["total_ms"] for f in frames]
    margins = [f["margin_ms"] for f in frames if f.get("margin_ms") is not None]
    late = sum(1 for m in margins if m < 0)
    delivered = (len(frames) / active_seconds) if active_seconds > 0 else 0.0
    return {
        "frames": len(frames),
        "ticks": ticks,
        "gen_p95_ms": _round(percentile([f["gen_ms"] for f in frames], .95)),
        "total_p50_ms": _round(percentile(totals, .5)),
        "total_p95_ms": _round(percentile(totals, .95)),
        "total_max_ms": _round(max(totals) if totals else None),
        "thread_cpu_p95_ms": _round(percentile([f["cpu_ms"] for f in frames if f.get("cpu_ms") is not None], .95)),
        "deadline_margin_p5_ms": _round(percentile(margins, .05)),
        "late_frames": late,
        "late_fraction": round(late / len(margins), 4) if margins else None,
        "active_seconds": round(active_seconds, 3),
        "delivered_fps": round(delivered, 2),
        "refresh_hz": refresh,
        "delivered_fraction_of_refresh": round(delivered / refresh, 3) if refresh else None,
        "ticks_after_idle": tail_ticks,
        "within_8ms": bool(totals) and percentile(totals, .95) <= WORK_MS,
        "idle_stops": tail_ticks == 0,
    }


def verdict(row, min_frames=MIN_FRAMES):
    failures = []
    if row["frames"] < min_frames:
        failures.append(f"frames {row['frames']} < {min_frames}")
    if not row["within_8ms"]:
        failures.append(f"p95 {row['total_p95_ms']} ms > {WORK_MS}")
    if row.get("peak_backing_mib") is not None and row["peak_backing_mib"] > SURFACE_MIB:
        failures.append(f"backing {row['peak_backing_mib']} MiB > {SURFACE_MIB}")
    if not row["idle_stops"]:
        failures.append(f"{row['ticks_after_idle']} ticks after the effect ended")
    if row.get("disabled"):
        failures.append("overlay disabled itself")
    return failures


def _round(value, places=3):
    return None if value is None else round(value, places)


def parse_gpu_utilisation(text):
    match = re.search(r'"Device Utilization %"\s*=\s*(\d+)', text)
    return int(match.group(1)) if match else None


class GpuSampler(threading.Thread):
    """System GPU device utilisation from the IOAccelerator's PerformanceStatistics, every 0.25 s."""

    def __init__(self):
        super().__init__(daemon=True)
        self.samples = []
        self.running = True

    def run(self):
        while self.running:
            try:
                out = subprocess.run(["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"],
                                     capture_output=True, text=True, timeout=2).stdout
                value = parse_gpu_utilisation(out)
                if value is not None:
                    self.samples.append((time.perf_counter(), value))
            except Exception:
                pass
            time.sleep(.25)

    def mean(self, start, end):
        values = [v for t, v in self.samples if start <= t <= end]
        return round(sum(values) / len(values), 2) if values else None


def window_server_pid():
    out = subprocess.run(["pgrep", "-x", "WindowServer"], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None


def cpu_seconds_of(pid):
    """Cumulative CPU of another process from ps, which needs no privilege; 10 ms resolution."""
    if pid is None:
        return None
    text = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return parse_ps_time(text) if text else None


def parse_ps_time(text):
    """ps `time` as seconds: [[days-]hours:]minutes:seconds.hundredths."""
    days, _, clock = text.strip().rpartition("-")
    seconds = 0.0
    for part in clock.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds + (int(days) * 86400 if days else 0)


def task_power():
    """This task's GPU time and wakeups from task_info(TASK_POWER_INFO_V2)."""
    import ctypes

    class Info(ctypes.Structure):
        _fields_ = [("total_user", ctypes.c_uint64), ("total_system", ctypes.c_uint64),
                    ("interrupt_wakeups", ctypes.c_uint64), ("platform_idle_wakeups", ctypes.c_uint64),
                    ("timer_wakeups_bin_1", ctypes.c_uint64), ("timer_wakeups_bin_2", ctypes.c_uint64),
                    ("gpu_utilisation", ctypes.c_uint64), ("gpu_r0", ctypes.c_uint64),
                    ("gpu_r1", ctypes.c_uint64), ("gpu_r2", ctypes.c_uint64),
                    ("task_energy", ctypes.c_uint64), ("task_ptime", ctypes.c_uint64),
                    ("pset_switches", ctypes.c_uint64)]
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    libc.mach_task_self.restype = ctypes.c_uint32
    libc.task_info.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    info = Info()
    count = ctypes.c_uint32(ctypes.sizeof(info) // 4)
    if libc.task_info(libc.mach_task_self(), 26, ctypes.byref(info), ctypes.byref(count)):
        return None
    return {"gpu_ns": info.gpu_utilisation, "interrupt_wakeups": info.interrupt_wakeups,
            "timer_wakeups": info.timer_wakeups_bin_1 + info.timer_wakeups_bin_2}


def resident_bytes():
    sys.path.insert(0, str(ROOT / "tools"))
    from measure_idle_resources import resident_bytes as probe
    return probe()


# --- the live run -------------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--styles", default="")
    parser.add_argument("--scenarios", default="edge,corner,notch,switch")
    parser.add_argument("--palettes", default="default")
    parser.add_argument("--min-frames", type=int, default=MIN_FRAMES)
    parser.add_argument("--max-cycles", type=int, default=4)
    args = parser.parse_args()

    sys.path[:0] = [str(ROOT / "mac_app"), str(ROOT)]
    import AppKit
    import Foundation
    import Quartz
    import resource
    from types import SimpleNamespace
    from unittest import mock

    import crossing
    import desktop_mac
    from core import design_policy, effects
    import effects_overlay

    # Never touch the real cursor or ask for anything: Dissolve gets no snapshot and skips its cursor.
    desktop_mac.capture_pointer = lambda: None
    desktop_mac.hide_pointer = lambda reason: None
    desktop_mac.show_pointer = lambda reason: None
    import kvm_bridge_app

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
    app.finishLaunching()

    screen = AppKit.NSScreen.mainScreen()
    refresh = int(screen.maximumFramesPerSecond())
    scale = float(screen.backingScaleFactor())
    main = desktop_mac.monitors()[0]
    left, top, width, height = main.x, main.y, main.width, main.height
    box = tuple(float(v) for v in (min(m.x for m in desktop_mac.monitors()), min(m.y for m in desktop_mac.monitors()),
                                   max(m.x + m.width for m in desktop_mac.monitors()),
                                   max(m.y + m.height for m in desktop_mac.monitors())))
    notch = effects_overlay.notch_island.notch_geometry()

    class Controller:
        def __init__(self):
            self.cfg = SimpleNamespace(crossing=dict(crossing.DEFAULT_CROSSING))
            self.level = 0.0
            self.cursor_dissolve = None

        def _current_desktop_bounds(self):
            return box

        def crossing_pressure_now(self):
            return self.level

    import logging
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(levelname)s %(message)s")
    logger = logging.getLogger("live-crossing")
    controller = Controller()
    overlay = effects_overlay.EffectsOverlay(controller, logger)
    glow = kvm_bridge_app.EdgeGlow(controller, logger)

    state = {"frames": [], "ticks": 0, "target": None, "backing": 0, "tail": None, "draw_started": None}

    def link_target(timer):
        link = getattr(timer, "source", None)
        try:
            return float(link.targetTimestamp())
        except Exception:
            return None

    # EffectsOverlay: generation in _draw, replay in each panel's _paint; a frame is complete when its
    # last panel paints, which happens in the window's display pass at the end of the run-loop turn.
    original_tick, original_paint, original_check = overlay._tick, overlay._paint, design_policy.check_surfaces

    def tick(timer_arg):
        if state["tail"] is not None:
            state["tail"] += 1
        state["ticks"] += 1
        state["target"] = link_target(overlay.timer)
        began = time.thread_time()
        original_tick(timer_arg)
        state["cpu"] = time.thread_time() - began

    def paint(ctx, pens, origin, key=(0, 0), size=None):
        last = key in overlay._remaining_paints and len(overlay._remaining_paints) == 1
        began = time.thread_time()
        original_paint(ctx, pens, origin, key, size)
        state["cpu"] = state.get("cpu", 0.0) + time.thread_time() - began
        if last:
            now = Quartz.CACurrentMediaTime()
            target = state["target"]
            # Thread CPU as well as elapsed: on a loaded host elapsed time includes waiting to run.
            state["frames"].append({"gen_ms": overlay._generation_elapsed * 1000, "total_ms": overlay._frame_elapsed * 1000,
                                    "cpu_ms": state["cpu"] * 1000,
                                    "margin_ms": None if target is None else (target - now) * 1000})

    def check(surfaces):
        total = sum(design_policy.surface_bytes(*surface) for surface in surfaces)
        state["backing"] = max(state["backing"], total)
        return original_check(surfaces)

    overlay._tick = tick
    overlay.timer.callback = lambda: overlay._tick(None)
    overlay._paint = paint
    design_policy.check_surfaces = check

    # EdgeGlow: CALayer bands, so the Python side is its whole _draw; Core Animation renders it.
    original_glow_draw = glow._draw

    def glow_tick(_timer):
        if state["tail"] is not None:
            state["tail"] += 1
        state["ticks"] += 1
        target = link_target(glow.timer)
        started, began = time.perf_counter(), time.thread_time()
        original_glow_draw()
        elapsed = (time.perf_counter() - started) * 1000
        now = Quartz.CACurrentMediaTime()
        state["frames"].append({"gen_ms": elapsed, "total_ms": elapsed, "cpu_ms": (time.thread_time() - began) * 1000,
                                "margin_ms": None if target is None else (target - now) * 1000})

    glow.timer.callback = lambda: glow_tick(None)

    def pump(seconds):
        until = Foundation.NSDate.dateWithTimeIntervalSinceNow_(seconds)
        while Foundation.NSDate.date().compare_(until) < 0:
            event = app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                AppKit.NSEventMaskAny, Foundation.NSDate.dateWithTimeIntervalSinceNow_(1 / 480),
                Foundation.NSDefaultRunLoopMode, True)
            if event is not None:
                app.sendEvent_(event)
            app.updateWindows()

    def geometry(scenario):
        """(via, mac_edge, region in global points, pin, landing point, arrival edge)."""
        mid_y = top + height * .45
        if scenario == "corner":
            return "corner", "right", (left + width - 8, top, 8, 8), (left + width - 1, top), (left + 2, top + 4), "left"
        if scenario == "notch" and notch is not None:
            nl, nr, _nt, _nh = notch
            return "notch", "top", (nl, top, nr - nl, 1), ((nl + nr) / 2, top), ((nl + nr) / 2 + 10, top + height - 2), "bottom"
        return "edge", "right", (left + width - 1, top, 1, height), (left + width - 1, mid_y), (left + 2, mid_y), "left"

    def busy():
        return overlay.timer.is_alive() or glow.timer.is_alive() or overlay.player.busy

    def play(style, scenario, palette_name):
        feel = controller.cfg.crossing
        feel.update(glow=True, glow_style=style if style not in ("locator", "home_fold", "key_imprint") else "rupture",
                    glow_colour=palette_name, shortcut_arrival=True,
                    shortcut_arrival_style=style if scenario == "switch" else "match")
        # As the app routes them: default-palette Glow and Beam are EdgeGlow's layers, a custom
        # palette's are EffectsOverlay's replayed classic styles.
        use_glow = style in ("glow", "beam") and not palette_name.startswith("custom:")
        if scenario == "switch":
            overlay.switched(left + width / 2, top + height / 2)
            return
        via, mac_edge, region, pin, land, edge = geometry(scenario)
        ramp = int(.4 * refresh)
        for index in range(ramp):
            controller.level = (index + 1) / ramp
            step = crossing.Step(pressure=controller.level, hold=True, pin=pin, mac_edge=mac_edge, region=region, via=via)
            if use_glow:
                glow.update("pressure", step)
            else:
                overlay.departure("pressure", step)
            pump(1 / refresh)
        controller.level = 0.0
        step = crossing.Step(pressure=1.0, crossed=True, pin=pin, mac_edge=mac_edge, region=region, via=via)
        if use_glow:
            glow.update("cross", step)
        else:
            overlay.departure("cross", step)
            overlay.arrival("edge", land[0], land[1], edge)

    def palette_value(name):
        from core import custom_colours
        if name == "default":
            return crossing.DEFAULT_CROSSING["glow_colour"]
        stops = ["#58c8f0"] if name == "custom1" else ["#58c8f0", "#6fe0b0", "#e8d24a", "#f08a4a",
                                                         "#f05e8a", "#a673ec", "#4a6cf0", "#d0d0d0"]
        return custom_colours.make(stops, 45)

    styles = [s for s in args.styles.split(",") if s] or ["glow", "beam"] + [
        e for e in effects.EFFECT_IDS if e not in ("glow", "beam")]
    rows = []
    gpu = GpuSampler()
    gpu.start()
    ws = window_server_pid()
    rss_start = resident_bytes()
    usage_start = resource.getrusage(resource.RUSAGE_SELF)
    time.sleep(1.0)
    idle_gpu = gpu.mean(0, time.perf_counter())
    for palette_name in args.palettes.split(","):
        for scenario in args.scenarios.split(","):
            if scenario == "notch" and notch is None:
                continue
            case_styles = (["locator", "home_fold", "key_imprint"] + styles) if scenario == "switch" else styles
            for style in case_styles:
                if scenario in ("switch", "notch") and style in ("glow", "beam"):
                    continue
                if palette_name != "default" and style not in ("glow", "beam"):
                    continue
                overlay.disabled = glow.disabled = False
                overlay.budget = design_policy.FrameBudget()
                state.update(frames=[], ticks=0, target=None, backing=0, tail=None)
                controller.cfg.crossing = dict(crossing.DEFAULT_CROSSING)
                colour = palette_value(palette_name)
                power0, ws0, usage0, began = task_power(), cpu_seconds_of(ws), resource.getrusage(resource.RUSAGE_SELF), time.perf_counter()
                active = 0.0
                cycles = 0
                rates = []
                error = None
                while len(state["frames"]) < args.min_frames and cycles < args.max_cycles:
                    cycles += 1
                    cycle_start = time.perf_counter()
                    try:
                        play(style, scenario, colour)
                    except Exception as exc:  # recorded, never hidden
                        error = repr(exc)
                        break
                    deadline = time.perf_counter() + 10
                    while busy() and time.perf_counter() < deadline:
                        pump(1 / 240)
                    active += time.perf_counter() - cycle_start
                    rates.append(overlay.budget.rate)
                    pump(.15)
                ended = time.perf_counter()
                state["tail"] = 0
                pump(1.5)
                tail = state["tail"]
                state["tail"] = None
                power1, ws1, usage1 = task_power(), cpu_seconds_of(ws), resource.getrusage(resource.RUSAGE_SELF)
                row = {"style": style, "scenario": scenario, "palette": palette_name, "cycles": cycles,
                       "engine": "EdgeGlow" if (style in ("glow", "beam") and palette_name == "default") else "EffectsOverlay"}
                row.update(summarise(state["frames"], state["ticks"], refresh, tail, active))
                row.update(peak_backing_mib=round(state["backing"] / 1048576, 2) if row["engine"] == "EffectsOverlay" else None,
                           budget_rates=rates, omitted=bool(getattr(overlay.budget, "omitted", False)),
                           disabled=overlay.disabled or glow.disabled, error=error,
                           process_cpu_ms=round(((usage1.ru_utime + usage1.ru_stime) - (usage0.ru_utime + usage0.ru_stime)) * 1000, 1),
                           process_gpu_ms=None if not (power0 and power1) else round((power1["gpu_ns"] - power0["gpu_ns"]) / 1e6, 2),
                           tail_timer_wakeups=None,
                           windowserver_cpu_ms=None if ws0 is None or ws1 is None else round((ws1 - ws0) * 1000),
                           system_gpu_util_mean=gpu.mean(began, ended))
                row["failures"] = verdict(row, args.min_frames)
                rows.append(row)
                print(f"{style:>16} {scenario:<7} {palette_name:<8} frames={row['frames']:>4} p95={row['total_p95_ms']} "
                      f"late={row['late_fraction']} fps={row['delivered_fps']} mib={row['peak_backing_mib']} "
                      f"gpu%={row['system_gpu_util_mean']} ws={row['windowserver_cpu_ms']}ms tail={tail} {row['failures']}",
                      flush=True)
    gpu.running = False
    usage_end = resource.getrusage(resource.RUSAGE_SELF)
    report = {
        "host": platform.node(), "platform": platform.platform(), "python": sys.version.split()[0],
        "source": subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(),
        "display": {"points": [width, height], "scale": scale, "refresh_hz": refresh, "notch": notch},
        "load_average": os.getloadavg(), "idle_system_gpu_util_mean": idle_gpu,
        "process_rss_start_bytes": rss_start, "process_rss_end_bytes": resident_bytes(),
        "process_cpu_total_s": round((usage_end.ru_utime + usage_end.ru_stime) - (usage_start.ru_utime + usage_start.ru_stime), 3),
        "note": __doc__.split("\n\n")[0],
        "rows": rows,
    }
    args.output.write_text(json.dumps(report, indent=1))
    fails = [r for r in rows if r["failures"]]
    print(f"rows={len(rows)} fails={len(fails)} refresh={refresh} scale={scale}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
