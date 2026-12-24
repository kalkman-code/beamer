"""Profile the Mac app's 0.4 s status tick with its settings window visible or hidden.

    mac_app/.venv/bin/python3 tools/profile_mac_idle.py {visible,hidden} --out DIR [--seconds 900] [--profile]

Parent mode (default) runs the measurement in a child process, then checks the exit status and that
no new crash report appeared in ~/Library/Logs/DiagnosticReports. The child builds the real
ControlWindow and WakingController from the crossing-page test fixture, with two synthetic paired
machines whose links are never started, on a temporary HOME/TMPDIR inside DIR. Nothing here starts
input capture or injection, a listener, the pasteboard, a network connection or the app's main().

The window is built but never ordered onto the screen. "visible" and "hidden" therefore only flip
what TrayApp.refresh_status sees from `window.isVisible()`: visible runs ControlWindow.refresh
every tick (the production redraw path, AppKit setters and all), hidden runs only retry_capture.
It measures that Python/AppKit work, not a compositor drawing a displayed window.

The 1 s full-screen check is left out: it asks Accessibility about the user's frontmost app.

--profile runs the same loop under cProfile for a short time and is never part of the primary
measurement, whose tick cost comes from process_time around each tick.
"""
import keychain_guard  # noqa: F401
import argparse
from contextlib import ExitStack
import cProfile
import json
import math
import os
import pstats
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATUS_SECONDS = 0.4  # kvm_bridge_app.TrayApp: rumps.Timer(self.refresh_status, 0.4)
REPORTS = Path.home() / "Library" / "Logs" / "DiagnosticReports"


def newest_report():
    files = [entry for entry in os.scandir(REPORTS) if entry.is_file()] if REPORTS.is_dir() else []
    latest = max(files, key=lambda entry: entry.stat().st_mtime, default=None)
    return (latest.name, latest.stat().st_mtime) if latest else None


def rss_kib():
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())], text=True))


def emit(handle, **record):
    line = json.dumps(record)
    print(line, flush=True)
    handle.write(line + "\n")
    handle.flush()


def parent(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    before = newest_report()
    command = [sys.executable, __file__, args.mode, "--out", str(out), "--seconds", str(args.seconds), "--child"]
    if args.profile:
        command.append("--profile")
    print("child:", " ".join(command), flush=True)
    status = subprocess.run(command).returncode
    after = newest_report()
    result = {"event": "checks", "child_exit": status, "aborted": status < 0 or status == 134,
              "newest_report_before": before, "newest_report_after": after, "new_crash_report": before != after}
    print(json.dumps(result), flush=True)
    (out / f"{args.mode}{'-profile' if args.profile else ''}-checks.json").write_text(json.dumps(result, indent=1))
    return 1 if status or result["new_crash_report"] else 0


def child(args):
    with ExitStack() as cleanup:
        return measure(args, cleanup)


def measure(args, cleanup):
    out = Path(args.out)
    home = out / f"home-{args.mode}"
    (home / "tmp").mkdir(parents=True, exist_ok=True)
    os.environ["HOME"] = str(home)
    os.environ["TMPDIR"] = str(home / "tmp")
    sys.path[:0] = [str(ROOT), str(ROOT / "mac_app"), str(ROOT / "mac_app" / "tests")]

    from types import SimpleNamespace
    from unittest import mock

    import objc
    from Foundation import NSDate, NSRunLoop
    import AppKit
    AppKit.NSApplication.sharedApplication().setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)

    import kvm_bridge_app as app
    from test_crossing_page_machines import Page, BEE, SEA, token
    from windows_input import WindowsInput

    if Path.home() != home:
        raise RuntimeError("HOME was not redirected before the app was imported")
    visible = args.mode == "visible"

    fixture = Page()
    cleanup.callback(mock.patch.stopall)
    cleanup.callback(fixture.doCleanups)
    fixture.setUp()
    mock.patch.stopall()
    # The fixture queued every deferred call in a list; nothing here needs one to run.
    mock.patch.object(app.AppHelper, "callLater", lambda *_a: None).start()
    window = fixture.build([(BEE, token(100), "Bee"), (SEA, token(150), "Sea")])
    controller = fixture.controller
    controller.event_tap, controller.input_error = object(), None

    def forbidden_start(*_args, **_kwargs):
        raise SystemExit("The profiling harness must not start capture or a listener")

    controller.start_input_capture = forbidden_start
    mock.patch.object(app, "accessibility_granted", lambda: True).start()
    mock.patch.object(app, "input_monitoring_granted", lambda: True).start()

    # The listener's steady-state path, without binding a socket or injecting input.
    listener = WindowsInput(controller, controller.logger)
    listener.server.start = forbidden_start
    listener._running_for = controller.own_port
    listener.server._requested_running = True
    listener.server._thread = SimpleNamespace(is_alive=lambda: True)
    listener.server._port = controller.own_port
    window.windows_input = listener

    from tools.measure_idle_resources import mac_tray_fixture
    tray = mac_tray_fixture(app, window, controller, window.settings_store, listener, controller.logger,
                           lambda owner: app.TrayMenu.alloc().initWithOwner_menu_(owner, app.AppKit.NSMenu.new()),
                           "shown" if visible else "hidden")
    tray.gesture_overlay = app.GestureOverlay(controller, controller.logger)
    tray.display_watch = app.desktop_mac.watch_displays(lambda: None)
    cleanup.callback(tray.display_watch.stop)
    tray.measure_notch()

    suffix = "-profile" if args.profile else ""
    log = cleanup.enter_context(open(out / f"{args.mode}{suffix}.jsonl", "w"))
    profiler = cProfile.Profile() if args.profile else None
    tick_count, tick_cpu, tick_wall, tick_max = 0, 0.0, 0.0, 0.0
    checkpoints = [0.0, 300.0, 900.0] if not args.profile else []
    samples = []
    started_wall, started_cpu = time.monotonic(), time.process_time()
    emit(log, event="start", mode=args.mode, pid=os.getpid(), rss_kib=rss_kib(), seconds=args.seconds,
         status_seconds=STATUS_SECONDS, window_visible_branch=visible, profiled=bool(profiler))
    for mark in checkpoints[:1]:
        samples.append((mark, rss_kib()))
    next_report, last_wall, last_cpu = 60.0, started_wall, started_cpu
    deadline = started_wall
    if profiler:
        profiler.enable()
    while True:
        now = time.monotonic()
        elapsed = now - started_wall
        if elapsed >= args.seconds:
            break
        with objc.autorelease_pool():
            cpu_before, wall_before = time.process_time(), time.perf_counter()
            app.TrayApp.refresh_status(tray, None)
            cost = time.process_time() - cpu_before
            tick_count += 1
            tick_cpu += cost
            tick_wall += time.perf_counter() - wall_before
            tick_max = max(tick_max, cost)
        deadline += STATUS_SECONDS
        if deadline < time.monotonic():  # behind: do not burst to catch up, as a run-loop timer would not
            deadline = time.monotonic()
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(max(0.0, deadline - time.monotonic())))
        elapsed = time.monotonic() - started_wall
        if checkpoints and checkpoints[1] <= elapsed and len(samples) == 1:
            samples.append((300.0, rss_kib()))
            emit(log, event="rss", minute=5, rss_kib=samples[-1][1], elapsed=round(elapsed, 1))
        if elapsed >= next_report:
            cpu = time.process_time()
            emit(log, event="interval", elapsed=round(elapsed, 1), rss_kib=rss_kib(), ticks=tick_count,
                 cpu_percent=round(100 * (cpu - last_cpu) / (time.monotonic() - last_wall), 3))
            next_report += 60.0
            last_wall, last_cpu = time.monotonic(), cpu
    if profiler:
        profiler.disable()
    wall, cpu = time.monotonic() - started_wall, time.process_time() - started_cpu
    final_rss = rss_kib()
    emit(log, event="done", wall_seconds=round(wall, 2), cpu_seconds=round(cpu, 3), cpu_percent=round(100 * cpu / wall, 3),
         rss_kib_at={"0min": samples[0][1] if samples else None,
                     "5min": samples[1][1] if len(samples) > 1 else None, "end": final_rss},
         ticks=tick_count, tick_cpu_ms={"mean": round(1000 * tick_cpu / tick_count, 4) if tick_count else None,
                                       "max": round(1000 * tick_max, 4)},
         tick_wall_ms_mean=round(1000 * tick_wall / tick_count, 4) if tick_count else None,
         tick_cpu_share_of_process=round(tick_cpu / cpu, 4) if cpu else None)
    if profiler:
        stats = pstats.Stats(profiler)
        stats.dump_stats(str(out / f"{args.mode}-profile.prof"))
        with open(out / f"{args.mode}-profile.txt", "w") as handle:
            for order in ("tottime", "cumulative"):
                stats.stream = handle
                stats.sort_stats(order).print_stats(30)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("visible", "hidden"))
    parser.add_argument("--out", required=True)
    parser.add_argument("--seconds", type=float, default=900)
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--child", action="store_true")
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("--seconds must be a finite positive number")
    args.out = str(Path(args.out).resolve())
    sys.exit(child(args) if args.child else parent(args))


if __name__ == "__main__":
    main()
