#!/usr/bin/env python3
"""Live crossing cost through the real Qt overlays on the real desktop (Windows first).

Plays each crossing style through win_app's EffectOverlay (and EdgeGlow, which draws the default
Glow and Beam crossings), fed as kvm_bridge_win feeds them: the departing PC's configure + push
ramp and crossing, the receiving PC's arrival, or a switch ("bounce" plays a departure and an
arrival on one overlay). It never reads installed settings: HOME/APPDATA point at a synthetic
folder and the overlays are configured directly. A case whose overlay disables itself (`failed`,
or the rate-0 state a refused surface leaves) is flagged `disabled`, and a fresh overlay serves
the next case.

Per active frame it records, with time.perf_counter: pen generation (the overlay's own
_generation_elapsed), native replay (paintEvent), the UpdateRequest that paints and flushes the
layered window, the work the overlay's FrameBudget observed and the rate it settles on. After each
effect it records whether the frame clock stopped and counts ticks and paints for --after seconds.

Windows extras: DwmGetCompositionTimingInfo(NULL) before and after each effect; a separate sampler
process reads "\\GPU Engine(*)\\Utilization Percentage" through PDH for this process and dwm.exe;
process CPU time and RSS before and after the run.

The overlays are visible on the console. The run waits until the console input has been idle for
--require-idle seconds, no full-screen or presentation app is running and the input desktop is
Default; it re-checks every --recheck seconds for up to --wait-minutes, then writes BLOCKED. It
stops early (INTERRUPTED) if console input arrives during the run.

    python tools/measure_live_crossing_qt.py --output DIR [--styles a,b] [--cases edge,corner,switch]
    python tools/measure_live_crossing_qt.py --output DIR --offscreen-smoke   # harness check only
"""

import argparse
import csv
from datetime import datetime
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CUSTOM = {
    "custom1": "custom:45:#58c8f0",
    "custom8": "custom:45:#58c8f0,#6fe0b0,#e8d24a,#f08a4a,#f05e8a,#a673ec,#4a6cf0,#d0d0d0",
}
DEFAULT_COLOUR = "colourful"  # app_config.Config.glow_colour
RAMP_SECONDS = 0.4
DWM_FIELDS = ("cRefresh", "cFrame", "cFramesDisplayed", "cFramesDropped", "cFramesMissed",
              "cFramesLate", "cRefreshFrameDisplayed", "cRefreshesDisplayed", "cRefreshesPresented",
              "cDXPresent", "cDXRefresh")
# SHQueryUserNotificationState: not present (locked/screensaver), busy (full-screen app),
# Direct3D full screen, presentation mode.
BLOCKING_NOTIFICATION_STATES = {1: "not present", 2: "full-screen app", 3: "D3D full screen",
                                4: "presentation mode"}


# ---- pure arithmetic: no Qt, any host (tools/tests/test_measure_live_crossing_qt.py) ----

def percentile(values, fraction):
    """Nearest-rank percentile, as tools/measure_effect_frames.py takes it."""
    values = sorted(values)
    return values[max(0, math.ceil(len(values) * fraction) - 1)] if values else 0.0


def delivered_rate(stamps):
    """Completed paints per second between the first and the last completion."""
    if len(stamps) < 2 or stamps[-1] <= stamps[0]:
        return 0.0
    return (len(stamps) - 1) / (stamps[-1] - stamps[0])


def late_intervals(stamps, refresh, tolerance=1.5):
    """Gaps between successive completions longer than `tolerance` refresh periods."""
    if not refresh:
        return 0
    limit = tolerance / refresh
    return sum(1 for a, b in zip(stamps, stamps[1:]) if b - a > limit)


def pair_work(ticks, paints):
    """Per painted frame: the latest frame-producing tick that ended before the paint started,
    plus the paint. `ticks` are (start, end, produced) and `paints` (start, end)."""
    out = []
    index, latest = 0, None
    produced = sorted((t for t in ticks if t[2]), key=lambda t: t[1])
    for start, end in sorted(paints):
        while index < len(produced) and produced[index][1] <= start:
            latest = produced[index]
            index += 1
        out.append((latest[1] - latest[0] if latest else 0.0) + (end - start))
    return out


def dwm_delta(before, after):
    """Counter differences between two DWM timing snapshots; None where either is missing."""
    if not before or not after:
        return None
    return {key: after[key] - before[key] for key in DWM_FIELDS if key in before and key in after}


def gpu_instance(name):
    """(pid, engine type) from a GPU Engine instance such as
    pid_1234_luid_0x0_0x1_phys_0_eng_0_engtype_3D; None when it is not one."""
    parts = name.split("_")
    if len(parts) < 2 or parts[0] != "pid" or not parts[1].isdigit():
        return None
    engtype = name.split("engtype_", 1)[1] if "engtype_" in name else ""
    return int(parts[1]), engtype


def gpu_totals(items, pids):
    """Sum of utilisation per pid, 3D engine and all engines, from (instance name, value) pairs."""
    totals = {pid: {"3d": 0.0, "all": 0.0, "instances": 0} for pid in pids}
    for name, value in items:
        parsed = gpu_instance(name)
        if parsed is None or parsed[0] not in totals:
            continue
        row = totals[parsed[0]]
        row["instances"] += 1
        row["all"] += value
        if parsed[1].lower() == "3d":
            row["3d"] += value
    return totals


def gpu_window(samples, start, end, key):
    """Mean and maximum of samples[i][key] whose time falls in [start, end]."""
    values = [row[key] for row in samples if start <= row["t"] <= end and row.get(key) is not None]
    if not values:
        return {"n": 0, "mean": None, "max": None}
    return {"n": len(values), "mean": round(sum(values) / len(values), 3), "max": round(max(values), 3)}


def _parse_presentmon_time(value):
    if not value:
        return None
    text = value.strip()
    try:
        # PresentMon --date_time format: YYYY-MM-DD HH:MM:SS.nnnnnnnnn
        if "." in text:
            head, frac = text.split(".", 1)
            text = f"{head}.{frac[:6].ljust(6, '0')}"
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _float_or_none(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.upper() in ("NA", "N/A", "NAN"):
        return None
    try:
        parsed = float(text)
        return parsed if math.isfinite(parsed) else None
    except ValueError:
        return None


def decode_presentmon_log(raw):
    """Decode PresentMon console output, which is UTF-16LE with BOM on Windows."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace").strip()
    return raw.decode("utf-8", errors="replace").strip()


def parse_presentmon_csv(path):
    """Read PresentMon 2.x CSV rows into lightweight dicts with wall-clock timestamps."""
    rows = []
    if not Path(path).exists():
        return rows
    with open(path, "r", encoding="utf-8", errors="replace", newline="") as handle:
        for row in csv.DictReader(handle):
            pid_text = (row.get("ProcessID") or row.get("ProcessId") or "").strip()
            pid = int(pid_text) if pid_text.isdigit() else None
            stamp = _parse_presentmon_time(row.get("CPUStartDateTime") or row.get("TimeInSeconds"))
            rows.append({
                "t": stamp,
                "pid": pid,
                "app": (row.get("Application") or "").strip(),
                "mode": (row.get("PresentMode") or "").strip(),
                "dropped": str(row.get("Dropped") or "0").strip() in ("1", "true", "True"),
                "ms_between": _float_or_none(row.get("MsBetweenPresents") or row.get("FrameTime")),
                "ms_display": _float_or_none(row.get("MsUntilDisplayed") or row.get("DisplayLatency")),
            })
    return rows


def presentmon_window(rows, start, end, pids=None):
    """Summarise PresentMon rows in [start, end], optionally filtered to `pids`."""
    matched = [r for r in rows if r["t"] is not None and start <= r["t"] <= end
               and (pids is None or r["pid"] in pids)]
    between = [r["ms_between"] for r in matched if r["ms_between"] is not None]
    display = [r["ms_display"] for r in matched if r["ms_display"] is not None]
    modes = sorted({r["mode"] for r in matched if r["mode"]})
    return {
        "frames": len(matched),
        "dropped": sum(1 for r in matched if r["dropped"]),
        "ms_between_p50": round(percentile(between, 0.5), 3) if between else None,
        "ms_between_p95": round(percentile(between, 0.95), 3) if between else None,
        "ms_display_p95": round(percentile(display, 0.95), 3) if display else None,
        "present_modes": modes,
    }


def idle_gate(idle_seconds, notification_state, input_desktop, required):
    """(ok, reason) for starting a visible run on the console."""
    if input_desktop != "Default":
        return False, f"input desktop is {input_desktop!r}, not Default"
    if notification_state in BLOCKING_NOTIFICATION_STATES:
        return False, f"user notification state {notification_state} ({BLOCKING_NOTIFICATION_STATES[notification_state]})"
    if idle_seconds < required:
        return False, f"console input idle {idle_seconds:.0f} s, under {required:.0f} s"
    return True, "idle"


def summarise(rec, refresh):
    """One row from a case's recorder."""
    paints = [(start, end) for start, end, drawn in rec["paints"] if drawn]
    flushed = [end for start, end, drawn in rec["flushes"] if drawn]
    # A paint outside an UpdateRequest (an expose, or a platform that repaints from its window) has
    # no flush; then the paint's own completion is the delivered frame.
    stamps = flushed if len(flushed) >= len(paints) else [end for start, end in paints]
    gen = [g for g in rec["generation"] if g is not None]
    replay = [end - start for start, end in paints]
    flush = [end - start for start, end, drawn in rec["flushes"] if drawn]
    work = rec["work"] or pair_work(rec["ticks"], paints)
    rates = rec["rates"]
    over_8 = sum(1 for w in work if w > 0.008)
    return {
        "frames": len(paints),
        "gen_p95_ms": round(percentile(gen, 0.95) * 1000, 3),
        "replay_p95_ms": round(percentile(replay, 0.95) * 1000, 3),
        "work_p50_ms": round(percentile(work, 0.5) * 1000, 3),
        "work_p95_ms": round(percentile(work, 0.95) * 1000, 3),
        "work_max_ms": round(max(work) * 1000, 3) if work else 0.0,
        "work_over_8ms": over_8,
        "flush_p95_ms": round(percentile(flush, 0.95) * 1000, 3),
        "delivered_hz": round(delivered_rate(stamps), 2),
        "refresh_hz": refresh,
        "delivered_fraction": round(delivered_rate(stamps) / refresh, 3) if refresh else None,
        "late_intervals": late_intervals(stamps, refresh),
        "active_seconds": round(stamps[-1] - stamps[0], 3) if len(stamps) > 1 else 0.0,
        "budget_rate_first": rates[0] if rates else None,
        "budget_rate_last": rates[-1] if rates else None,
        "budget_rate_min": min(rates) if rates else None,
        "budget_downgrades": sum(1 for a, b in zip(rates, rates[1:]) if b < a),
        "ticks": len(rec["ticks"]),
        "flushed_frames": len(flushed),
    }


def raw_frames(rec):
    """Per-frame evidence in milliseconds from the case's first tick."""
    origin = min([t[0] for t in rec["ticks"]] + [p[0] for p in rec["paints"]], default=0.0)

    def ms(value):
        return round((value - origin) * 1000, 3)
    return {"ticks": [[ms(a), ms(b), int(c)] for a, b, c in rec["ticks"]],
            "paints": [[ms(a), ms(b), int(c)] for a, b, c in rec["paints"]],
            "flushes": [[ms(a), ms(b), int(c)] for a, b, c in rec["flushes"]],
            "generation_ms": [round(g * 1000, 3) for g in rec["generation"]],
            "work_ms": [round(w * 1000, 3) for w in rec["work"]], "rates": list(rec["rates"])}


# ---- Windows probes (ctypes) ----

def _windows():
    import ctypes
    from ctypes import wintypes
    return ctypes, wintypes


def last_input_idle_seconds():
    ctypes, wintypes = _windows()

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        raise ctypes.WinError()
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000.0


def notification_state():
    ctypes, _ = _windows()
    value = ctypes.c_int(0)
    if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(value)) != 0:
        return None
    return value.value


def input_desktop():
    ctypes, wintypes = _windows()
    user32 = ctypes.windll.user32
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    handle = user32.OpenInputDesktop(0, False, 0)
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD()
        if not user32.GetUserObjectInformationW(wintypes.HANDLE(handle), 2, buffer, ctypes.sizeof(buffer),
                                                ctypes.byref(needed)):
            return None
        return buffer.value
    finally:
        user32.CloseDesktop(wintypes.HANDLE(handle))


def console_readings():
    return {"at": time.time(), "idle_seconds": round(last_input_idle_seconds(), 1),
            "notification_state": notification_state(), "input_desktop": input_desktop()}


def _dwm_struct():
    ctypes, _ = _windows()
    u32, u64 = ctypes.c_uint32, ctypes.c_uint64
    fields = [("cbSize", u32), ("rateRefreshN", u32), ("rateRefreshD", u32), ("qpcRefreshPeriod", u64),
              ("rateComposeN", u32), ("rateComposeD", u32), ("qpcVBlank", u64), ("cRefresh", u64),
              ("cDXRefresh", u32), ("qpcCompose", u64), ("cFrame", u64), ("cDXPresent", u32),
              ("cRefreshFrame", u64), ("cFrameSubmitted", u64), ("cDXPresentSubmitted", u32),
              ("cFrameConfirmed", u64), ("cDXPresentConfirmed", u32), ("cRefreshConfirmed", u64),
              ("cDXRefreshConfirmed", u32), ("cFramesLate", u64), ("cFramesOutstanding", u32),
              ("cFrameDisplayed", u64), ("qpcFrameDisplayed", u64), ("cRefreshFrameDisplayed", u64),
              ("cFrameComplete", u64), ("qpcFrameComplete", u64), ("cFramePending", u64),
              ("qpcFramePending", u64), ("cFramesDisplayed", u64), ("cFramesComplete", u64),
              ("cFramesPending", u64), ("cFramesAvailable", u64), ("cFramesDropped", u64),
              ("cFramesMissed", u64), ("cRefreshNextDisplayed", u64), ("cRefreshNextPresented", u64),
              ("cRefreshesDisplayed", u64), ("cRefreshesPresented", u64), ("cRefreshStarted", u64),
              ("cPixelsReceived", u64), ("cPixelsDrawn", u64), ("cBuffersEmpty", u64)]

    class DWM_TIMING_INFO(ctypes.Structure):
        _pack_ = 1  # dwmapi.h wraps it in pshpack1.h
        _fields_ = fields

    return DWM_TIMING_INFO


def dwm_timing():
    """Global composition timing (hwnd NULL), or {'error': hresult}."""
    ctypes, _ = _windows()
    struct = _dwm_struct()
    info = struct()
    info.cbSize = ctypes.sizeof(struct)
    result = ctypes.windll.dwmapi.DwmGetCompositionTimingInfo(None, ctypes.byref(info))
    if result != 0:
        return {"error": result & 0xFFFFFFFF, "cbSize": info.cbSize}
    out = {name: getattr(info, name) for name, _ in struct._fields_}
    out["t"] = time.time()
    return out


def session_dwm_pid():
    ctypes, wintypes = _windows()
    session = wintypes.DWORD()
    ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    listing = subprocess.run(["tasklist", "/FI", "IMAGENAME eq dwm.exe", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    for line in listing.splitlines():
        cells = [cell.strip('"') for cell in line.split('","')]
        if len(cells) >= 4 and cells[0].lower().startswith("dwm") and cells[3].strip('"') == str(session.value):
            return int(cells[1])
    return None


def gpu_sampler(args):
    """Separate process: PDH GPU Engine utilisation for the given pids, one JSON line per sample."""
    ctypes, wintypes = _windows()
    pdh = ctypes.WinDLL("pdh")
    query, counter = wintypes.HANDLE(), wintypes.HANDLE()
    if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)):
        raise OSError("PdhOpenQueryW failed")
    status = pdh.PdhAddEnglishCounterW(query, "\\GPU Engine(*)\\Utilization Percentage", 0, ctypes.byref(counter))
    if status:
        raise OSError(f"PdhAddEnglishCounterW failed 0x{status & 0xFFFFFFFF:08x}")

    class VALUE(ctypes.Structure):
        _fields_ = [("CStatus", wintypes.DWORD), ("doubleValue", ctypes.c_double)]

    class ITEM(ctypes.Structure):
        _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", VALUE)]

    pdh.PdhCollectQueryData(query)
    stop = Path(args.stop_file)
    with open(args.gpu_sampler, "w", encoding="utf-8") as out:
        while not stop.exists():
            time.sleep(args.interval)
            pdh.PdhCollectQueryData(query)
            size, count = wintypes.DWORD(0), wintypes.DWORD(0)
            status = pdh.PdhGetFormattedCounterArrayW(counter, 0x8200, ctypes.byref(size), ctypes.byref(count), None)
            if status & 0xFFFFFFFF != 0x800007D2:
                out.write(json.dumps({"t": time.time(), "error": status & 0xFFFFFFFF}) + "\n")
                continue
            buffer = (ctypes.c_byte * size.value)()
            status = pdh.PdhGetFormattedCounterArrayW(counter, 0x8200, ctypes.byref(size), ctypes.byref(count), buffer)
            if status:
                out.write(json.dumps({"t": time.time(), "error": status & 0xFFFFFFFF}) + "\n")
                continue
            items = ctypes.cast(buffer, ctypes.POINTER(ITEM))
            pairs = [(items[i].szName, items[i].FmtValue.doubleValue) for i in range(count.value)
                     if items[i].FmtValue.CStatus in (0, 1)]
            totals = gpu_totals(pairs, args.pid)
            row = {"t": time.time(), "engines": len(pairs)}
            for name, pid in zip(("ours", "dwm"), args.pid):
                row[f"{name}_3d"] = round(totals[pid]["3d"], 3)
                row[f"{name}_all"] = round(totals[pid]["all"], 3)
                row[f"{name}_instances"] = totals[pid]["instances"]
            row["total_3d"] = round(sum(v for n, v in pairs if (gpu_instance(n) or (0, ""))[1].lower() == "3d"), 3)
            out.write(json.dumps(row) + "\n")
            out.flush()
    pdh.PdhCloseQuery(query)


def resident():
    ctypes, _ = _windows()

    class COUNTERS(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32)] + [
            (name, ctypes.c_size_t) for name in ("peak_rss", "rss", "peak_paged", "paged",
                                                "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]
    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    psapi = ctypes.WinDLL("psapi")
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    info = COUNTERS(cb=ctypes.sizeof(COUNTERS))
    psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(info), info.cb)
    return {"rss_bytes": info.rss, "peak_rss_bytes": info.peak_rss}


# ---- the live run ----

def isolate(folder):
    home = folder / "home"
    for sub in ("tmp", "roaming", "local"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    os.environ.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "roaming"),
                      LOCALAPPDATA=str(home / "local"), TEMP=str(home / "tmp"), TMP=str(home / "tmp"),
                      PYTHONDONTWRITEBYTECODE="1")
    sys.path[:0] = [str(ROOT / "win_app"), str(ROOT)]


def cases_for(styles, kinds, include_glow=True, include_custom=True, include_switch_only=True,
              switch_only=("locator", "home_fold", "key_imprint")):
    """edge/corner: the departing PC's push and crossing; arrival: the receiving PC's landing;
    switch: input switched here; bounce: a departure and an arrival on one overlay at once.
    Default Glow and Beam crossings are EdgeGlow's and have no arrival artwork (crossed_in)."""
    out = []
    for style in styles:
        for kind in kinds:
            case = {"engine": "effects", "style": style, "palette": "default",
                    "kind": "edge" if kind == "bounce" else kind}
            if kind == "bounce":
                case["bounce"] = True
            out.append(case)
    if include_switch_only and "switch" in kinds:
        for choice in switch_only:
            out.append({"engine": "effects", "style": "glow", "palette": "default", "kind": "switch",
                        "choice": choice})
    for style in ("glow", "beam"):
        if include_glow:
            for kind in ("edge", "corner"):
                if kind in kinds:
                    out.append({"engine": "edge_glow", "style": style, "palette": "default", "kind": kind})
        if include_custom:
            for palette in ("custom1", "custom8"):
                for kind in ("edge", "corner", "arrival"):
                    if kind in kinds:
                        out.append({"engine": "effects", "style": style, "palette": palette, "kind": kind})
    return out


def live(args):
    folder = args.output
    folder.mkdir(parents=True, exist_ok=True)
    isolate(folder)
    windows = sys.platform == "win32" and not args.offscreen_smoke
    if args.offscreen_smoke:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    report = {"schema": 1, "tool": "tools/measure_live_crossing_qt.py", "python": sys.version,
              "platform": sys.platform, "offscreen_smoke": args.offscreen_smoke,
              "reduced_motion": bool(args.reduced_motion), "gate": [],
              "status": None, "rows": []}
    out_path = folder / "live-crossing.json"

    def save():
        out_path.write_text(json.dumps(report, indent=1) + "\n")

    if windows:
        deadline = time.time() + args.wait_minutes * 60
        while True:
            reading = console_readings()
            ok, reason = idle_gate(reading["idle_seconds"], reading["notification_state"],
                                   reading["input_desktop"], args.require_idle)
            reading.update(ok=ok, reason=reason)
            report["gate"].append(reading)
            save()
            if ok:
                break
            if time.time() + args.recheck > deadline:
                report["status"] = "BLOCKED"
                save()
                return 3
            time.sleep(args.recheck)

    from PySide6.QtCore import QEvent, QEventLoop, QPointF, QTimer
    from PySide6.QtWidgets import QApplication
    import effect_overlay
    import edge_glow
    if args.reduced_motion:
        effect_overlay.system_reduced_motion = lambda: True
    from core import cursor_dissolve, effects
    from core import return_edge as crossing
    from frame_clock import refresh_rate

    import shiboken6
    flush_targets = {}
    flush_depth = [0]
    flush_types = (QEvent.Type.UpdateRequest, QEvent.Type.Expose, QEvent.Type.Paint)

    class MeasuredApp(QApplication):
        """Times the outermost UpdateRequest, Expose or Paint event to an overlay or its QWindow.
        Qt 6 repaints a top-level widget and flushes its backing store (UpdateLayeredWindow on
        Windows) inside one of them; a resize of a shown window takes the synchronous Expose path."""

        def notify(self, receiver, event):
            widget = None
            if event.type() in flush_types and not flush_depth[0]:
                try:
                    widget = flush_targets.get(shiboken6.getCppPointer(receiver)[0])
                except (TypeError, RuntimeError):
                    widget = None
            if widget is None:
                return super().notify(receiver, event)
            before = len(widget.rec["paints"])
            flush_depth[0] += 1
            started = time.perf_counter()
            try:
                return super().notify(receiver, event)
            finally:
                flush_depth[0] -= 1
                drawn = any(p[2] for p in widget.rec["paints"][before:])
                widget.rec["flushes"].append((started, time.perf_counter(), drawn))

    app = MeasuredApp([])
    app.setQuitOnLastWindowClosed(False)
    screen = app.primaryScreen()
    geometry = screen.geometry()
    report["screens"] = [{"name": s.name(), "geometry": [s.geometry().x(), s.geometry().y(), s.geometry().width(),
                                                         s.geometry().height()],
                          "dpr": s.devicePixelRatio(), "refresh": s.refreshRate(), "primary": s is screen}
                         for s in app.screens()]

    def recorder():
        return {"ticks": [], "paints": [], "flushes": [], "generation": [], "work": [], "rates": []}

    def measured(base):
        class Measured(base):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.rec = recorder()

            def _tick(self):
                marker = -1.0
                previous = getattr(self, "_generation_elapsed", None)
                if hasattr(self, "_generation_elapsed"):
                    self._generation_elapsed = marker
                started = time.perf_counter()
                super()._tick()
                ended = time.perf_counter()
                generated = getattr(self, "_generation_elapsed", None)
                produced = bool(getattr(self, "_pens", True)) and self.isVisible()
                if generated == marker:
                    self._generation_elapsed = previous
                    generated = None
                self.rec["ticks"].append((started, ended, produced))
                if generated is not None:
                    self.rec["generation"].append(generated)

            def paintEvent(self, event):
                drawn = bool(getattr(self, "_pens", True))
                started = time.perf_counter()
                super().paintEvent(event)
                self.rec["paints"].append((started, time.perf_counter(), drawn))

            def showEvent(self, event):
                super().showEvent(event)
                flush_targets[shiboken6.getCppPointer(self)[0]] = self
                handle = self.windowHandle()
                if handle is not None:
                    flush_targets[shiboken6.getCppPointer(handle)[0]] = self
        return Measured

    import logging
    from core import design_policy

    class Captured(logging.Handler):
        """Every overlay log record, with its traceback, goes to overlay.log and onto its row."""

        def __init__(self):
            super().__init__(logging.DEBUG)
            self.records = []

        def emit(self, record):
            self.records.append({"level": record.levelname, "logger": record.name, "message": record.getMessage(),
                                 "traceback": self.format(record) if record.exc_info else None})

    captured = Captured()
    captured.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    file_log = logging.FileHandler(folder / "overlay.log", encoding="utf-8")
    file_log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.WARNING, handlers=[file_log, captured, logging.StreamHandler(sys.stderr)])

    # Record (not change) every surface refusal the overlay meets.
    limits = []
    real_check = design_policy.check_surfaces

    def check_surfaces(surfaces, *a, **k):
        try:
            return real_check(surfaces, *a, **k)
        except design_policy.RenderLimit as exc:
            limits.append({"check": [list(x) for x in surfaces], "error": str(exc)})
            raise
    design_policy.check_surfaces = check_surfaces
    real_reserve = design_policy.SURFACES.reserve

    def reserve(owner, surfaces, *a, **k):
        try:
            return real_reserve(owner, surfaces, *a, **k)
        except design_policy.RenderLimit as exc:
            limits.append({"reserve": [list(x) for x in surfaces], "used": design_policy.SURFACES.used,
                           "error": str(exc)})
            raise
    design_policy.SURFACES.reserve = reserve

    pixels = bytes([255, 255, 255, 255]) * (32 * 32)

    def new_overlay():
        made = measured(effect_overlay.EffectOverlay)()
        # Dissolve hides the real pointer by swapping the system cursors, which outlives this
        # process. Keep the real Lifetime logic with a synthetic snapshot and no-op hide/show.
        made._cursor = cursor_dissolve.Lifetime(
            lambda: cursor_dissolve.Snapshot(32, 32, pixels), lambda _reason: None, lambda _reason: None)
        original_observe = made._budget.observe

        def observe(seconds):
            changed = original_observe(seconds)
            made.rec["work"].append(seconds)
            made.rec["rates"].append(made._budget.rate)
            return changed

        made._budget.observe = observe
        return made

    overlay = new_overlay()
    glow = measured(edge_glow.EdgeGlow)()
    report["overlays_created"] = 1

    sampler = None
    presentmon_proc = None
    presentmon_session = f"BeamerDESJ1-{os.getpid()}"
    presentmon_csv = folder / "presentmon.csv"
    presentmon_log = folder / "presentmon.log"
    stop_file = folder / "gpu.stop"
    gpu_path = folder / "gpu-samples.jsonl"
    dwm_pid = None
    if windows:
        dwm_pid = session_dwm_pid()
        report["pids"] = {"ours": os.getpid(), "dwm": dwm_pid}
        if stop_file.exists():
            stop_file.unlink()
        sampler = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), "--gpu-sampler",
                                    str(gpu_path), "--stop-file", str(stop_file), "--pid", str(os.getpid()),
                                    "--pid", str(dwm_pid or 0), "--interval", str(args.gpu_interval)],
                                   creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
        report["pids"]["gpu_sampler"] = sampler.pid
        if args.presentmon:
            exe = shutil.which("presentmon") or shutil.which("presentmon.exe")
            if not exe:
                report["presentmon"] = {"status": "not_installed"}
            else:
                log_handle = open(presentmon_log, "w", encoding="utf-8")
                presentmon_proc = subprocess.Popen(
                    [exe, "--session_name", presentmon_session, "--stop_existing_session",
                     "--v2_metrics", "--date_time", "--no_console_stats",
                     "--output_file", str(presentmon_csv)],
                    stdout=log_handle, stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                )
                time.sleep(0.5)
                rc = presentmon_proc.poll()
                if rc is not None:
                    log_handle.close()
                    text = decode_presentmon_log(presentmon_log.read_bytes())
                    status = "access_denied" if "access denied" in text.lower() else "failed"
                    report["presentmon"] = {"status": status, "returncode": rc, "exe": exe, "output": text}
                    presentmon_proc = None
                else:
                    report["presentmon"] = {"status": "recording", "exe": exe, "session": presentmon_session,
                                            "pid": presentmon_proc.pid}
                    report["pids"]["presentmon"] = presentmon_proc.pid
                    presentmon_proc._log_handle = log_handle

    def wait(seconds):
        loop = QEventLoop()
        QTimer.singleShot(round(seconds * 1000), loop.quit)
        loop.exec()

    def wait_until(condition, limit, poll=0.02):
        began = time.perf_counter()
        while not condition():
            if time.perf_counter() - began > limit:
                return False
            wait(poll)
        return True

    run_started = time.time()
    cpu_start, mem_start = time.process_time(), resident() if windows else {}
    report["process_before"] = dict(cpu_seconds=cpu_start, **mem_start)
    if windows:
        wait(1.0)
        report["baseline"] = {"start": time.time()}
        dwm_before = dwm_timing()
        wait(args.baseline)
        report["baseline"].update(end=time.time(), dwm=dwm_delta(dwm_before, dwm_timing()), dwm_first=dwm_before)

    right = QPointF(geometry.x() + geometry.width() - 1, geometry.y() + geometry.height() * 0.45)
    corner = QPointF(geometry.x() + geometry.width() - 1, geometry.y())
    land = QPointF(geometry.x() + 2, geometry.y() + geometry.height() * 0.45)
    centre = QPointF(geometry.x() + geometry.width() / 2, geometry.y() + geometry.height() / 2)
    owner = crossing.Rect(geometry.x(), geometry.y(), geometry.width(), geometry.height())
    refresh = refresh_rate(overlay)
    report["refresh_rate"] = refresh
    styles = [s for s in args.styles.split(",") if s] or list(effects.EFFECT_IDS)
    kinds = [k for k in args.cases.split(",") if k]
    extras = args.extras or not args.styles
    cases = cases_for(styles, kinds, include_glow=extras, include_custom=extras, include_switch_only=extras)
    if args.limit:
        cases = cases[:args.limit]
    report["status"] = "RUNNING"
    save()
    interrupted = None
    for case in cases:
        if windows:
            idle = last_input_idle_seconds()
            if idle < time.time() - run_started - 1:
                interrupted = {"case": case, "idle_seconds": idle}
                break
        widget = glow if case["engine"] == "edge_glow" else overlay
        widget.rec = recorder()
        logs_before, limits_before = len(captured.records), len(limits)
        colour = CUSTOM.get(case["palette"], DEFAULT_COLOUR)
        part = "top_right" if case["kind"] == "corner" else None
        at = corner if case["kind"] == "corner" else right
        row = dict(case)
        row["dwm_before"] = dwm_timing() if windows else None
        row["t_start"] = time.time()
        error = None
        try:
            if case["engine"] == "edge_glow":
                widget.configure(case["style"], colour)
                steps = max(1, round(RAMP_SECONDS * refresh))
                for index in range(steps):
                    widget.set_pressure("right", (index + 1) / steps * 0.99, False, part, owner=owner)
                    wait(1.0 / refresh)
                widget.set_pressure("right", 1.0, True, part, owner=owner)
                stopped = wait_until(lambda: not widget._timer.isActive() and widget.isHidden(), args.limit_seconds)
            elif case["kind"] == "switch":
                widget.configure(case["style"], colour)
                widget.switched(centre, case.get("choice", "match"))
                stopped = wait_until(lambda: not widget.player.busy and not widget._timer.isActive(),
                                     args.limit_seconds)
            elif case["kind"] == "arrival":
                # The receiving PC's half: kvm_bridge_win._on_arrival configures, then arrive().
                widget.configure(case["style"], colour)
                widget.arrive("edge", "left", land)
                stopped = wait_until(lambda: not widget.player.busy and not widget._timer.isActive(),
                                     args.limit_seconds)
            else:
                # The departing PC's half: pressure ramp, then the crossing. Its arrival plays on the
                # other PC ("arrival" case), so one overlay never holds both.
                steps = max(1, round(RAMP_SECONDS * refresh))
                for index in range(steps):
                    widget.configure(case["style"], colour)
                    widget.push("right", (index + 1) / steps * 0.99, False, cursor=at, part=part)
                    wait(1.0 / refresh)
                widget.configure(case["style"], colour)
                widget.push("right", 1.0, True, cursor=at, part=part)
                if case.get("bounce"):
                    widget.arrive("edge", "left", land)
                stopped = wait_until(lambda: not widget.player.busy and not widget._timer.isActive(),
                                     args.limit_seconds)
        except Exception as exc:  # recorded per row; the run continues
            error, stopped = repr(exc), False
        row["t_end"] = time.time()
        row["dwm_after"] = dwm_timing() if windows else None
        active = widget.rec
        row.update(summarise(active, refresh))
        row["clock_stopped"] = stopped
        row["failed_flag"] = bool(getattr(widget, "failed", False))
        budget = getattr(widget, "_budget", None)
        row["budget_rate_after"] = budget.rate if budget is not None else None
        row["budget_omitted_after"] = budget.omitted if budget is not None else None
        # Rate 0 without `omitted` is the state a RenderLimit leaves: EffectOverlay._start never
        # resets it, so the overlay ignores every later crossing.
        row["render_limit_dead"] = bool(budget is not None and not budget.rate and not budget.omitted)
        row["surface_refusals"] = limits[limits_before:]
        row["log"] = captured.records[logs_before:]
        row["disabled"] = row["failed_flag"] or row["render_limit_dead"]
        row["error"] = error
        # Idle-clock state: ticks and paints after the effect ended.
        ticks_before, paints_before = len(active["ticks"]), len(active["paints"])
        wait(args.after)
        row["after_ticks"] = len(active["ticks"]) - ticks_before
        row["after_paints"] = len(active["paints"]) - paints_before
        row["after_timer_active"] = widget._timer.isActive()
        row["dwm"] = dwm_delta(row["dwm_before"], row["dwm_after"]) if windows else None
        row["raw"] = raw_frames(active)
        report["rows"].append(row)
        if widget is overlay and row["disabled"]:
            # A FAIL on this row. A fresh overlay lets later styles be measured, where the app
            # would stay dark until it restarts.
            overlay.stop()
            overlay.hide()
            overlay.deleteLater()
            overlay = new_overlay()
            report["overlays_created"] += 1
            row["overlay_replaced_after"] = True
        save()
        if args.verbose:
            print(json.dumps({k: row[k] for k in ("style", "kind", "palette", "frames", "work_p95_ms",
                                                   "delivered_hz", "clock_stopped", "after_ticks", "disabled",
                                                   "render_limit_dead", "failed_flag")}), flush=True)
    overlay.stop()
    overlay.hide()
    glow.hide()
    report["process_after"] = dict(cpu_seconds=time.process_time(), **(resident() if windows else {}))
    report["run_seconds"] = time.time() - run_started
    if sampler is not None:
        stop_file.write_text("stop")
        try:
            sampler.wait(timeout=10)
        except subprocess.TimeoutExpired:
            sampler.kill()
        samples = [json.loads(line) for line in gpu_path.read_text().splitlines() if line.strip()]
        report["gpu_errors"] = sum(1 for s in samples if "error" in s)
        samples = [s for s in samples if "error" not in s]
        base = report.get("baseline", {})
        report["baseline"]["gpu"] = {key: gpu_window(samples, base.get("start", 0), base.get("end", 0), key)
                                     for key in ("ours_3d", "dwm_3d", "total_3d")}
        for row in report["rows"]:
            row["gpu"] = {key: gpu_window(samples, row["t_start"], row["t_end"], key)
                          for key in ("ours_3d", "dwm_3d", "total_3d")}
    if presentmon_proc is not None:
        exe = report["presentmon"]["exe"]
        subprocess.run([exe, "--session_name", presentmon_session, "--terminate_existing_session"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=10, check=False)
        try:
            presentmon_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            presentmon_proc.kill()
        presentmon_proc._log_handle.close()
        pm_rows = parse_presentmon_csv(presentmon_csv)
        target_pids = {pid for pid in (os.getpid(), dwm_pid) if pid}
        report["presentmon"]["status"] = "recorded"
        report["presentmon"]["total_rows"] = len(pm_rows)
        report["presentmon"]["ours_rows"] = sum(1 for r in pm_rows if r["pid"] == os.getpid())
        report["presentmon"]["dwm_rows"] = sum(1 for r in pm_rows if dwm_pid and r["pid"] == dwm_pid)
        for row in report["rows"]:
            row["presentmon"] = {
                "ours": presentmon_window(pm_rows, row["t_start"], row["t_end"], {os.getpid()}),
                "dwm": presentmon_window(pm_rows, row["t_start"], row["t_end"], {dwm_pid}) if dwm_pid else None,
                "all": presentmon_window(pm_rows, row["t_start"], row["t_end"], None),
            }
    for row in report["rows"]:
        row.pop("dwm_before", None)
        row.pop("dwm_after", None)
    report["status"] = "INTERRUPTED" if interrupted else "COMPLETE"
    report["interrupted"] = interrupted
    save()
    print(f"status={report['status']} rows={len(report['rows'])} output={out_path}", flush=True)
    return 4 if interrupted else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--styles", default="")
    parser.add_argument("--cases", default="edge,corner,arrival,switch",
                        help="edge, corner, arrival, switch; bounce plays a departure and an arrival together")
    parser.add_argument("--limit", type=int, default=0, help="only the first N cases")
    parser.add_argument("--extras", action="store_true",
                        help="with --styles, still add switch-only, EdgeGlow and custom-palette cases")
    parser.add_argument("--require-idle", type=float, default=600)
    parser.add_argument("--wait-minutes", type=float, default=60)
    parser.add_argument("--recheck", type=float, default=600)
    parser.add_argument("--after", type=float, default=3.0)
    parser.add_argument("--baseline", type=float, default=5.0)
    parser.add_argument("--limit-seconds", type=float, default=10.0)
    parser.add_argument("--gpu-interval", type=float, default=0.1)
    parser.add_argument("--offscreen-smoke", action="store_true")
    parser.add_argument("--reduced-motion", action="store_true",
                        help="run live cases with EffectOverlay reduced motion enabled")
    parser.add_argument("--presentmon", action="store_true",
                        help="attach PresentMon ETW capture during the Windows live run")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--gpu-sampler", help=argparse.SUPPRESS)
    parser.add_argument("--stop-file", help=argparse.SUPPRESS)
    parser.add_argument("--pid", type=int, action="append", help=argparse.SUPPRESS)
    parser.add_argument("--interval", type=float, default=0.1, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.gpu_sampler:
        gpu_sampler(args)
        return 0
    if args.output is None:
        parser.error("--output is required")
    if sys.platform != "win32" and not args.offscreen_smoke:
        parser.error("the live run is Windows-only so far; use --offscreen-smoke elsewhere")
    args.output = args.output.resolve()
    return live(args)


if __name__ == "__main__":
    sys.exit(main())
