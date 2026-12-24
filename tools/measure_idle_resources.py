"""Measure synthetic native settings fixtures or observe installed Windows PIDs.

Each mode runs in a fresh process for 600 seconds by default. Qt uses its offscreen
platform. Mac constructs the native controls but only patches their logical visibility:
it never orders a window onto the desktop and does not measure compositor rendering.
Synthetic fixtures forbid listeners, input capture, updates and network connections.
The installed-win backend only reads explicit PIDs; it never starts or changes Beamer.
"""
import keychain_guard  # noqa: F401
import argparse
import ast
from contextlib import ExitStack
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def resident_bytes():
    """Current resident memory, rather than the process's lifetime high-water mark."""
    if sys.platform == "darwin":
        class TaskInfo(ctypes.Structure):
            _fields_ = [("virtual", ctypes.c_uint64), ("resident", ctypes.c_uint64),
                        ("resident_max", ctypes.c_uint64), ("user", ctypes.c_int32 * 2),
                        ("system", ctypes.c_int32 * 2), ("policy", ctypes.c_int32),
                        ("suspend_count", ctypes.c_int32)]
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        libc.mach_task_self.restype = ctypes.c_uint32
        libc.task_info.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p,
                                   ctypes.POINTER(ctypes.c_uint32)]
        info = TaskInfo()
        count = ctypes.c_uint32(ctypes.sizeof(info) // ctypes.sizeof(ctypes.c_int32))
        status = libc.task_info(libc.mach_task_self(), 20, ctypes.byref(info), ctypes.byref(count))
        if status:
            raise OSError(f"task_info failed: {status}")
        return info.resident
    if sys.platform == "win32":
        class MemoryCounters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32)] + [
                (name, ctypes.c_size_t) for name in ("peak_rss", "rss", "peak_paged", "paged",
                                                    "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        info = MemoryCounters()
        info.cb = ctypes.sizeof(info)
        if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(info), info.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.rss
    return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")


class Samples:
    def __init__(self):
        self.rows = []
        self.started = time.monotonic()
        self.cpu_started = time.process_time()

    def take(self):
        self.rows.append(dict(elapsed_seconds=time.monotonic() - self.started,
                              cpu_seconds=time.process_time() - self.cpu_started,
                              rss_bytes=resident_bytes()))

    def result(self, counts):
        first, last = self.rows[0], self.rows[-1]
        return dict(duration_seconds=last["elapsed_seconds"], cpu_seconds=last["cpu_seconds"],
                    cpu_one_core_percent=100 * last["cpu_seconds"] / last["elapsed_seconds"],
                    rss_start_bytes=first["rss_bytes"], rss_end_bytes=last["rss_bytes"],
                    rss_max_bytes=max(row["rss_bytes"] for row in self.rows),
                    counts=dict(counts), samples=self.rows)


def installed_sample(pids):
    command = ("$ErrorActionPreference='Stop'; "
               "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); "
               "ConvertTo-Json -Compress -InputObject @("
               f"Get-Process -Id {','.join(str(int(pid)) for pid in pids)} | ForEach-Object {{"
               "[pscustomobject]@{pid=$_.Id; path=$_.Path; "
               "started=$_.StartTime.ToUniversalTime().Ticks.ToString(); "
               "cpu_seconds=$_.TotalProcessorTime.TotalSeconds; rss_bytes=$_.WorkingSet64; "
               "lifetime_peak_rss_bytes=$_.PeakWorkingSet64; session_id=$_.SessionId}})")
    completed = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                               capture_output=True, encoding='utf-8', check=True,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    return json.loads(completed.stdout)


def measure_installed(args):
    initial = installed_sample(args.pid)
    identities = {row['pid']: (row['path'], row['started']) for row in initial}
    if set(identities) != set(args.pid) or any(
            not row['path'] or Path(row['path']).name.lower() not in ('beamer.exe', 'beamerdrophelper.exe')
            for row in initial):
        raise ValueError('Every requested PID must identify a running Beamer.exe or BeamerDropHelper.exe')
    started = time.monotonic()
    cpu_start = sum(row['cpu_seconds'] for row in initial)
    rows = [dict(elapsed_seconds=0, cpu_seconds=0,
                 rss_bytes=sum(row['rss_bytes'] for row in initial), processes=initial)]
    while rows[-1]['elapsed_seconds'] < args.seconds:
        remaining = args.seconds - (time.monotonic() - started)
        if remaining > 0:
            time.sleep(min(args.sample_seconds, remaining))
        processes = installed_sample(args.pid)
        elapsed = time.monotonic() - started
        if {row['pid']: (row['path'], row['started']) for row in processes} != identities:
            raise ValueError('An observed process exited, restarted or changed executable')
        previous = {row['pid']: row['cpu_seconds'] for row in rows[-1]['processes']}
        if any(row['cpu_seconds'] < previous[row['pid']] for row in processes):
            raise ValueError('An observed process CPU counter moved backwards')
        rows.append(dict(elapsed_seconds=elapsed,
                         cpu_seconds=sum(row['cpu_seconds'] for row in processes) - cpu_start,
                         rss_bytes=sum(row['rss_bytes'] for row in processes), processes=processes))
    first, last = rows[0], rows[-1]
    return dict(mode='observed', duration_seconds=last['elapsed_seconds'], cpu_seconds=last['cpu_seconds'],
                cpu_one_core_percent=100 * last['cpu_seconds'] / last['elapsed_seconds'],
                rss_start_bytes=first['rss_bytes'], rss_end_bytes=last['rss_bytes'],
                rss_max_bytes=max(row['rss_bytes'] for row in rows), counts={}, samples=rows)


def forbidden(*_args, **_kwargs):
    raise RuntimeError("The idle fixture must not start a backend or open a network socket")


def status_interval(root):
    source = ast.parse((root / "mac_app" / "kvm_bridge_app.py").read_text())
    tray = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == "TrayApp")
    init = next(node for node in tray.body if isinstance(node, ast.FunctionDef) and node.name == "__init__")
    for node in ast.walk(init):
        if (isinstance(node, ast.Assign) and any(isinstance(target, ast.Attribute)
                and target.attr == "status_timer" for target in node.targets)):
            return float(ast.literal_eval(node.value.args[1]))
    raise ValueError("The selected source has no TrayApp status timer interval")


def count_call(counts, name, original):
    def called(*args, **kwargs):
        counts[name] += 1
        return original(*args, **kwargs)
    return called


def track_app_single_shot(original, root, counts, timer_sources, measuring):
    root = Path(root).resolve()
    probe_path = Path(__file__).resolve()

    def schedule(*args, **kwargs):
        if len(args) >= 2 and callable(args[-1]):
            caller = sys._getframe(1)
            filename = caller.f_globals.get('__file__')
            if filename:
                source = Path(filename).resolve()
                if source != probe_path and root in source.parents:
                    key = f'{source.name}:{caller.f_lineno}/{args[0]}ms'
                    callback = args[-1]

                    def fired(*callback_args, **callback_kwargs):
                        if measuring():
                            counts['ui_timer_fires'] += 1
                            timer_sources[key] = timer_sources.get(key, 0) + 1
                        return callback(*callback_args, **callback_kwargs)

                    args = (*args[:-1], fired)
        return original(*args, **kwargs)

    return schedule


def reset_measurement(counts):
    for key in counts:
        counts[key] = 0
    samples = Samples()
    samples.take()
    return samples


def mac_tray_fixture(app, window, controller, store, listener, logger, make_menu, mode):
    from types import MethodType, SimpleNamespace

    # No window is displayed, so native occlusion/session state cannot represent
    # the requested shown path. This overrides the fixture only, never Beamer.
    window._settings_window_active = lambda: mode == "shown"
    tray = SimpleNamespace(controller=controller, settings_store=store, logger=logger,
                           control_window=window, windows_input=listener,
                           _last_refusal="", _status_refresh_pending=False, _quitting=False,
                           _refusal_notices=SimpleNamespace(reset=lambda: None),
                           gesture_overlay=SimpleNamespace(sync=lambda: None),
                           home_pill=SimpleNamespace(sync=lambda: None), desktop_context=None,
                           _symbol="local", _notch_failed=False, display_watch=object(),
                           _nsapp=None)
    tray.tray_menu = make_menu(tray)
    for name in ("measure_notch", "set_menu_bar_symbol", "_refresh_tray_state", "_drive_status", "refresh_status",
                 "_sync_status_timer", "_sync_background_timer", "request_status_refresh", "_deliver_status_refresh",
                 "_sync_mobile_services"):
        if hasattr(app.TrayApp, name):
            setattr(tray, name, MethodType(getattr(app.TrayApp, name), tray))
    return tray


def thread_switches(pid):
    """Cumulative context switches per thread id of one Windows process (WMI raw counter)."""
    command = ("Get-CimInstance Win32_PerfRawData_PerfProc_Thread -Filter 'IDProcess=%d' | "
               "ForEach-Object { \"$($_.IDThread) $($_.ContextSwitchesPersec)\" }" % int(pid))
    # A temporary file, not a pipe: reading a pipe starts threads, which the fixture forbids.
    with tempfile.TemporaryFile('w+', encoding='utf-8') as output:
        subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                       stdout=output, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        output.seek(0)
        lines = output.read().splitlines()
    return {int(thread): int(count) for thread, count in (line.split() for line in lines if line.strip())}


def measure_qt(args, cleanup, folder):
    from unittest.mock import patch
    import threading
    from PySide6.QtCore import QEvent, QObject, QTimer
    from PySide6.QtWidgets import QApplication
    import app_config
    import kvm_bridge_win as kvm
    import theme
    from core.desktop_context import DesktopContextFeed

    wakeups = args.backend == 'qt-wakeups'
    counts = dict(window_refreshes=0, native_timer_events=0, sample_timer_fires=0, ui_timer_fires=0)
    timer_sources = {}
    visibility_samples = []
    visibility_events = []
    measurement_active = [False]
    # The real drop helper is the one native thread group the settings fixture otherwise hides,
    # so with --backend qt-wakeups its IPC threads may start. On Linux the constructor sets up
    # group storage on a one-shot thread (7814767e9, keyring wait off the GUI thread); it finds
    # no Secret Service behind the forbidden socket, leaves groups disabled and exits.
    allowed = ({'drop_helper_ipc'} if wakeups else set()) | (
        {'core.group_runtime'} if sys.platform.startswith('linux') else set())
    if allowed:
        real_start = threading.Thread.start

        def gated_start(thread):
            owner = getattr(thread._target, '__self__', None)
            module = getattr(thread._target, '__module__', '') or getattr(owner, '__module__', '')
            if module not in allowed:
                return forbidden()
            return real_start(thread)

        cleanup.enter_context(patch.object(threading.Thread, "start", gated_start))
    else:
        cleanup.enter_context(patch.object(threading.Thread, "start", forbidden))
    cleanup.enter_context(patch.object(kvm.feature_flags, 'AUDIO_FOLLOW_ENABLED', False))
    cleanup.enter_context(patch.object(kvm.WindowsApplication, "start", forbidden))
    # PySide 6.10/Python 3.13 crashes while registering bound slots if this
    # QObject subclass contains a MagicMock method. Keep its metadata native.
    cleanup.enter_context(patch.object(kvm.WindowsApplication, "_make_pairing", lambda self: None))
    cleanup.enter_context(patch.object(DesktopContextFeed, "start", return_value=None))
    cleanup.enter_context(patch.object(kvm.autostart_win, "installed_exe", return_value=None))
    if sys.platform.startswith('linux') and not kvm.platform_parts.WAYLAND:
        from core.return_edge import Rect
        monitors = [Rect(0, 0, 1920, 1080)]
        cleanup.enter_context(patch.object(kvm.platform_parts.desktop, 'monitors', return_value=monitors))
        cleanup.enter_context(patch.object(kvm.platform_parts.desktop, 'local_display_map',
                                          return_value={'0': monitors[0]}))
    cleanup.enter_context(patch.object(
        QTimer, 'singleShot', staticmethod(track_app_single_shot(
            QTimer.singleShot, args.root, counts, timer_sources, lambda: measurement_active[0]))))
    if sys.platform == 'win32':
        # SSH has no input desktop. Model an unlocked synthetic desktop without
        # relaxing the production visibility/exposure gates or touching the console.
        cleanup.enter_context(patch.object(kvm.secure_desktop_win, 'input_desktop_name', return_value='Default'))
        if not wakeups:
            from unittest.mock import Mock
            cleanup.enter_context(patch('file_drag_win.NativeFileDrag', return_value=Mock(
                handing_off=False, native_running=threading.Event())))
    cleanup.enter_context(patch.object(kvm.WindowsApplication, "_refresh_window", count_call(
        counts, "window_refreshes", kvm.WindowsApplication._refresh_window)))
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    theme.init_fonts()
    path = folder / "settings.json"
    saved = app_config.load_settings(path)
    saved.update(check_updates=False, appearance="dark", name="Idle probe")
    app_config.write_settings(path, saved)
    window = kvm.WindowsApplication(path, start_after_first_paint=False)
    window.full_screen_timer.stop()
    window.setVisible(args.mode == "shown")
    app.processEvents()
    settings_active = window._settings_window_active()
    if settings_active != (args.mode == 'shown'):
        raise RuntimeError('Synthetic settings visibility does not match the requested mode')

    class TimerCounter(QObject):
        def eventFilter(self, _object, event):
            if (measurement_active[0] and _object is window
                    and event.type() in (QEvent.Type.Show, QEvent.Type.Hide)):
                visibility_events.append(event.type().name)
            if event.type() == QEvent.Type.Timer:
                counts["native_timer_events"] += 1
                if _object not in (sampler, finisher):
                    chain = []
                    current = _object
                    belongs_to_window = False
                    while current is not None:
                        belongs_to_window |= current is window
                        if len(chain) < 5:
                            label = type(current).__name__
                            name = current.objectName()
                            if name:
                                label += f'[{name}]'
                            chain.append(label)
                        current = current.parent()
                    key = ' <- '.join(chain) + f'/timer-{event.timerId()}'
                    if belongs_to_window:
                        counts['ui_timer_fires'] += 1
                    if isinstance(_object, QTimer):
                        key += f'/{_object.interval()}ms'
                    timer_sources[key] = timer_sources.get(key, 0) + 1
            return False

    counter = TimerCounter()
    app.installEventFilter(counter)
    sampler = QTimer()
    sampler.setInterval(round(args.sample_seconds * 1000))
    finisher = QTimer()
    finisher.setSingleShot(True)
    samples = None
    result = None

    def sample():
        counts["sample_timer_fires"] += 1
        visibility_samples.append(window._settings_window_active())
        samples.take()

    def finish():
        nonlocal result
        sampler.stop()
        visibility_samples.append(window._settings_window_active())
        measurement_active[0] = False
        samples.take()
        extra = {}
        if wakeups:
            try:
                final = thread_switches(os.getpid())
                seconds = time.monotonic() - watched['began']
                helper_final = thread_switches(watched['helper_pid'])
            except Exception as exc:
                setup_error.append(f'Context-switch sampling failed: {exc}')
                app.quit()
                return
            ours = switches_since(final, watched['process'])
            theirs = switches_since(helper_final, watched['helper'])
            counts['context_switches_per_s'] = (ours + theirs) / seconds
            counts['native_timer_events_per_s'] = counts['native_timer_events'] / seconds
            names = {thread.native_id: thread.name for thread in threading.enumerate()}
            extra = dict(process_context_switches=ours, helper_context_switches=theirs, helper_pid=watched['helper_pid'],
                         thread_context_switches={str(thread): dict(name=names.get(thread, '(native)'), switches=count)
                                                  for thread, count in sorted(
                             ((t, c - watched['process'].get(t, 0)) for t, c in final.items()),
                             key=lambda item: -item[1])[:8]})
        result = samples.result(counts)
        result.update(extra)
        result['settings_active'] = window._settings_window_active()
        result['visibility_samples'] = list(visibility_samples)
        result['visibility_events'] = list(visibility_events)
        result['timer_sources'] = dict(timer_sources)
        app.quit()

    watched = dict(process={}, helper={}, helper_pid=None)
    setup_error = []

    def switches_since(now, start):
        return sum(count - start.get(thread, 0) for thread, count in now.items())

    def begin():
        nonlocal samples
        if wakeups:
            helper = getattr(window.file_drag, 'drop_helper', None)
            if helper is None or not getattr(helper, 'process', None):
                setup_error.append('The wakeup fixture requires the real drop helper to be running')
                app.quit()
                return
            try:
                import win32process
                watched['process'] = thread_switches(os.getpid())
                watched['began'] = time.monotonic()
                watched['helper_pid'] = win32process.GetProcessId(helper.process)
                watched['helper'] = thread_switches(watched['helper_pid'])
            except Exception as exc:
                setup_error.append(f'Context-switch sampling failed: {exc!r}')
                app.quit()
                return
        samples = reset_measurement(counts)
        timer_sources.clear()
        visibility_samples.clear()
        visibility_events.clear()
        visibility_samples.append(window._settings_window_active())
        measurement_active[0] = True
        sampler.start()
        finisher.start(round(args.seconds * 1000))

    sampler.timeout.connect(sample)
    finisher.timeout.connect(finish)
    QTimer.singleShot(round(args.warmup_seconds * 1000), begin)
    try:
        app.exec()
        if setup_error:
            raise RuntimeError(setup_error[0])
        return result
    finally:
        sampler.stop()
        finisher.stop()
        measurement_active[0] = False
        endpoint = window.beam_endpoint
        if endpoint is not None and endpoint.runtime is not None:
            endpoint.runtime.close()
        window.hide()
        if wakeups and window.file_drag is not None:
            window.file_drag.close()
        window.deleteLater()
        app.removeEventFilter(counter)
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def measure_mac(args, cleanup, folder):
    from types import SimpleNamespace
    from unittest import mock
    import logging
    import threading
    import AppKit
    from Foundation import NSDate, NSRunLoop, NSTimer
    import kvm_bridge_app as app
    import settings_store
    from wake import WakingController
    from windows_input import WindowsInput

    application = AppKit.NSApplication.sharedApplication()
    application.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
    cleanup.enter_context(mock.patch.object(threading.Thread, "start", forbidden))
    cleanup.enter_context(mock.patch("core.audio_service.library_path", return_value=None))
    cleanup.enter_context(mock.patch.object(app, "accessibility_granted", return_value=True))
    cleanup.enter_context(mock.patch.object(app, "input_monitoring_granted", return_value=True))
    store = settings_store.SettingsStore(folder / "settings.json")
    settings = store.current()
    settings["check_updates"] = False
    settings["name"] = "Idle probe"
    store.save_settings(settings)
    logger = logging.getLogger("idle-resource-probe")
    book, identity = app.bridge.links_from_store(store, (args.root / "VERSION").read_text().strip())
    controller = WakingController(store.load(), logger=logger, book=book, identity=identity)
    controller.event_tap, controller.input_error = object(), None
    controller._tap_enabled = lambda _tap: True
    controller.start_input_capture = forbidden
    window = app.ControlWindow.alloc().initWithController_settingsStore_logger_(controller, store, logger)
    cleanup.callback(window.appearance_watch.stop)
    cleanup.callback(window.window.orderOut_, None)
    window._apply_settings = lambda: None
    listener = WindowsInput(controller, logger)
    listener.server.start = forbidden
    listener._running_for = controller.own_port
    listener.server._requested_running = True
    listener.server._thread = SimpleNamespace(is_alive=lambda: True)
    listener.server._port = controller.own_port
    window.windows_input = listener
    cleanup.enter_context(mock.patch.object(window.window, "isVisible", return_value=args.mode == "shown"))
    cleanup.enter_context(mock.patch.object(window.window, "isMiniaturized", return_value=False))
    counts = dict(window_refreshes=0, status_timer_fires=0, sample_timer_fires=0)
    visibility_samples = []
    window.refresh = count_call(counts, "window_refreshes", window.refresh)
    tray = mac_tray_fixture(app, window, controller, store, listener, logger,
                           lambda owner: app.TrayMenu.alloc().initWithOwner_menu_(owner, app.AppKit.NSMenu.new()),
                           args.mode)

    def status(timer):
        counts["status_timer_fires"] += 1
        tray.refresh_status(timer)

    interval = status_interval(args.root)
    tray.status_timer = app.rumps.Timer(status, interval)
    cleanup.callback(tray.status_timer.stop)
    controller.on_status_change = (tray.request_status_refresh if hasattr(tray, "request_status_refresh")
                                   else lambda: app.AppHelper.callAfter(tray.refresh_status, None))
    store.on_change = controller.on_status_change
    tray.refresh_status(None)
    if hasattr(tray, "_sync_status_timer"):
        tray._sync_status_timer()
    else:
        tray.status_timer.start()
    loop = NSRunLoop.currentRunLoop()
    loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(args.warmup_seconds))
    samples = reset_measurement(counts)
    visibility_samples.append(window._settings_window_active())

    def sample(_timer):
        counts["sample_timer_fires"] += 1
        visibility_samples.append(window._settings_window_active())
        samples.take()

    sampler = NSTimer.scheduledTimerWithTimeInterval_repeats_block_(args.sample_seconds, True, sample)
    try:
        loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(args.seconds))
    finally:
        sampler.invalidate()
        tray.status_timer.stop()
        store.on_change = None
        controller.on_status_change = None
    samples.take()
    result = samples.result(counts)
    result['settings_active'] = window._settings_window_active()
    visibility_samples.append(result['settings_active'])
    result['visibility_samples'] = visibility_samples
    result['visibility_events'] = []
    result["status_timer_interval_seconds"] = interval
    return result




def diagnostic_reports_path():
    if sys.platform == 'darwin':
        import pwd
        return Path(pwd.getpwuid(os.getuid()).pw_dir) / 'Library/Logs/DiagnosticReports'
    return Path.home() / 'Library/Logs/DiagnosticReports'


def crash_report_snapshot():
    reports = diagnostic_reports_path()
    if sys.platform != "darwin" or not reports.is_dir():
        return {}
    snapshot = {}
    for path in reports.glob('*.ips'):
        if path.name.startswith('.'):
            continue
        try:
            snapshot[path.name] = path.stat().st_mtime_ns
        except FileNotFoundError:
            continue
    return snapshot


def crash_report_changes(before, after):
    return dict(new_files=sorted(after.keys() - before.keys()),
                rewritten_files=sorted(name for name in before.keys() & after.keys()
                                       if before[name] != after[name]))


def classify_crash_reports(names, worker_pids, *, parent_pids=()):
    result = dict(owned=[], unrelated=[], unknown=[])
    decoder = json.JSONDecoder()
    for name in names:
        pid = parent = None
        try:
            remaining = (diagnostic_reports_path() / name).read_text()
            while remaining.strip():
                document, end = decoder.raw_decode(remaining.lstrip())
                if isinstance(document, dict) and type(document.get('pid')) is int:
                    pid = document['pid']
                    parent = document.get('parentPid')
                    break
                remaining = remaining.lstrip()[end:]
        except (OSError, ValueError):
            pass
        group = ('unknown' if pid is None else 'owned'
                 if pid in worker_pids or parent in parent_pids else 'unrelated')
        result[group].append(name)
    return result


def run_worker(command):
    process = subprocess.Popen(command)
    return process.wait(), process.pid


def budget_failures(report, budgets):
    key = f"{report['platform']}/{report['backend']}"
    if key not in budgets:
        raise ValueError(f"No measured budget for {key}")
    if not report['results']:
        raise ValueError('No completed measurements')
    limits = budgets[key]
    failures = []

    def valid(value):
        return (type(value) in (int, float) and math.isfinite(value) and value >= 0)

    for row in report['results']:
        expected_visibility = row['mode'] == 'shown'
        visibility_samples = row.get('visibility_samples')
        visibility_events = row.get('visibility_events')
        if (type(row.get('settings_active')) is not bool
                or row['settings_active'] != expected_visibility
                or not isinstance(visibility_samples, list) or not visibility_samples
                or any(type(sample) is not bool or sample != expected_visibility
                       for sample in visibility_samples)
                or not isinstance(visibility_events, list) or visibility_events):
            failures.append(f"{row['mode']}: settings visibility did not hold throughout the measurement")
        if set(row['counts']) & set(row):
            raise ValueError('A counter cannot override a resource measurement')
        required = {'duration_seconds', 'rss_start_bytes', 'rss_end_bytes', 'rss_max_bytes',
                    *(field for field in limits if field not in ('min_seconds', 'rss_growth_bytes'))}
        measured = dict(row, **row['counts'])
        invalid = sorted(field for field in required if not valid(measured.get(field)))
        if invalid:
            failures.append(f"{row['mode']}: missing or invalid measurements: {', '.join(invalid)}")
            continue
        actual = dict(row, rss_growth_bytes=row['rss_end_bytes'] - row['rss_start_bytes'],
                      **row['counts'])
        if row['duration_seconds'] < limits['min_seconds']:
            failures.append(f"{row['mode']}: measurement shorter than {limits['min_seconds']} seconds")
        for field, ceiling in limits.items():
            if field != 'min_seconds' and actual[field] > ceiling:
                failures.append(f"{row['mode']}: {field} {actual[field]} exceeds {ceiling}")
    return failures


def startup_failures(result, limits):
    """Compare one startup_probe / startup_qt_probe result with its per-platform ceilings."""
    failures = []
    if result.get('errors'):
        failures.append(f"startup probe reported errors: {result['errors']}")
    if 'complete' in result and result['complete'] is not True:
        failures.append('startup did not reach a visible window')
    for field, ceiling in limits.items():
        value = result.get(field)
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            failures.append(f"startup: missing or invalid {field}")
        elif value > ceiling:
            failures.append(f"startup: {field} {value:.3f} exceeds {ceiling}")
    return failures


def worker(args):
    from unittest.mock import patch
    import socket

    sys.path[:0] = [str(args.root / ("mac_app" if args.backend == "mac" else "win_app")), str(args.root)]
    with tempfile.TemporaryDirectory(prefix="idle-probe-", dir=args.output.parent) as directory, ExitStack() as cleanup:
        folder = Path(directory)
        for key in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "LOCALAPPDATA", "APPDATA", "XDG_STATE_HOME",
                    "TMPDIR", "TEMP", "TMP"):
            os.environ[key] = directory
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        cleanup.enter_context(patch.object(socket, "socket", forbidden))
        result = (measure_mac if args.backend == "mac" else measure_qt)(args, cleanup, folder)
        result.update(mode=args.mode, pid=os.getpid())
        args.output.write_text(json.dumps(result, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("mac", "qt", "qt-wakeups", "installed-win"), required=True)
    parser.add_argument("--pid", type=int, action="append", help="Existing Beamer or BeamerDropHelper PID; repeat for each process")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=("hidden", "shown", "both"), default="both")
    parser.add_argument("--seconds", type=float, default=600)
    parser.add_argument("--sample-seconds", type=float, default=5)
    parser.add_argument("--warmup-seconds", type=float, default=2)
    parser.add_argument("--label", default="")
    parser.add_argument("--budget", type=Path, help="Enforce recorded synthetic-fixture budgets after measurement")
    parser.add_argument("--source-sha", help="Revision of an exported --root snapshot without its own Git checkout")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    for name in ("seconds", "sample_seconds", "warmup_seconds"):
        if not math.isfinite(getattr(args, name)) or getattr(args, name) <= 0:
            parser.error(f"--{name.replace('_', '-')} must be finite and positive")
    if args.backend == "mac" and sys.platform != "darwin":
        parser.error("--backend mac requires macOS")
    if args.backend == "qt-wakeups" and sys.platform != "win32":
        parser.error("--backend qt-wakeups requires Windows")
    args.root, args.output = args.root.resolve(), args.output.resolve()
    if args.backend == 'installed-win':
        if sys.platform != 'win32' or not args.pid or any(pid <= 0 for pid in args.pid):
            parser.error('--backend installed-win requires Windows and positive --pid values')
        if len(args.pid) != len(set(args.pid)) or args.budget or args.worker:
            parser.error('Installed measurements require unique PIDs and cannot use synthetic budgets or --worker')
        result = measure_installed(args)
        paths = sorted({row['path'] for row in result['samples'][0]['processes']})
        report = dict(schema=1, backend=args.backend, platform=sys.platform, label=args.label,
                      executable_sha256={},
                      limitations=['Observed installed processes; visibility and workload are uncontrolled',
                                   'Only requested PIDs; unlisted and short-lived processes are excluded',
                                   'Per-process lifetime peak RSS can predate this interval; peaks are not simultaneous',
                                   'RSS sums working sets and can count shared pages more than once',
                                   'RSS maximum is the maximum of the recorded samples; no synthetic budget applied'],
                      results=[result])
        for path in paths:
            with open(path, 'rb') as executable:
                report['executable_sha256'][path] = hashlib.file_digest(executable, 'sha256').hexdigest()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + '\n')
        print(f"Saved installed Windows measurement: {args.output}")
        return
    if args.pid:
        parser.error('--pid is only valid with --backend installed-win')
    if not (args.root / "VERSION").is_file():
        parser.error("--root must contain a Beamer source snapshot with VERSION")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.worker:
        worker(args)
        return
    before = crash_report_snapshot()
    if args.source_sha:
        sha, dirty = args.source_sha, None
    else:
        try:
            git_root = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=args.root,
                                              text=True, stderr=subprocess.DEVNULL).strip()
        except subprocess.CalledProcessError:
            git_root = ""
        if not git_root or Path(git_root).resolve() != args.root:
            parser.error("An exported --root snapshot needs --source-sha; its parent checkout is not its revision")
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=args.root, text=True).strip()
        dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=args.root, text=True).strip())
    version = (args.root / "VERSION").read_text().strip()
    results = []
    worker_pids = set()
    failure = None
    modes = ("hidden", "shown") if args.mode == "both" else (args.mode,)
    with tempfile.TemporaryDirectory(prefix="idle-results-", dir=args.output.parent) as directory:
        for mode in modes:
            output = Path(directory) / f"{mode}.json"
            command = [sys.executable, str(Path(__file__).resolve()), "--worker", "--backend", args.backend,
                       "--root", str(args.root), "--output", str(output), "--mode", mode,
                       "--seconds", str(args.seconds), "--sample-seconds", str(args.sample_seconds),
                       "--warmup-seconds", str(args.warmup_seconds)]
            returncode, pid = run_worker(command)
            worker_pids.add(pid)
            result_error = None
            if output.is_file():
                try:
                    result = json.loads(output.read_text())
                    if not isinstance(result, dict) or result.get('mode') != mode:
                        raise ValueError('Worker output does not identify the requested mode')
                    results.append(result)
                    checkpoint = args.output.with_name(f"{args.output.stem}-{mode}.json")
                    checkpoint.write_text(json.dumps(result, indent=2) + "\n")
                except (OSError, ValueError) as exc:
                    result_error = f"{mode} worker result unreadable: {exc}"
            else:
                result_error = f"{mode} worker result missing"
            changes = crash_report_changes(before, crash_report_snapshot())
            crashes = classify_crash_reports(changes['new_files'], worker_pids)
            if returncode or crashes['owned'] or result_error:
                failure = (f"{mode} fixture failed: exit {returncode}; "
                           f"crash attribution: {crashes}; result: {result_error}")
                break
    after = crash_report_snapshot()
    changes = crash_report_changes(before, after)
    crashes = classify_crash_reports(changes['new_files'], worker_pids)
    if crashes['owned'] and failure is None:
        failure = f"Worker crash files: {crashes}"
    report = dict(schema=1, backend=args.backend, label=args.label,
                  version=version, source_sha=sha,
                  source_dirty=dirty, source_root=str(args.root), python=sys.version,
                  platform=sys.platform, requested_seconds_per_mode=args.seconds,
                  sample_seconds=args.sample_seconds, warmup_seconds=args.warmup_seconds,
                  fixture="unpaired, permissions granted, synthetic settings; network and input capture disabled",
                  limitations=["No network, input capture, update checks or fullscreen service polling",
                               "Tray overlays and their independent animation clocks are excluded",
                               "Mac Audio Follow UI remains enabled; the native codec and audio services are excluded"
                               if args.backend == "mac" else "Qt audio forwarding and native audio services are excluded",
                               "Synthetic unlocked Qt desktop; native file-drag helper is excluded on Windows",
                               "RSS maximum is the maximum of the recorded samples",
                               "Mac logical visibility only; no displayed window or compositor rendering"
                               if args.backend == "mac" else "Qt offscreen rendering; no desktop compositor"],
                  crash_report_unchanged=after == before,
                  no_new_crash_reports=not changes['new_files'],
                  new_crash_reports=changes['new_files'],
                  worker_pids=sorted(worker_pids), crash_attribution=crashes,
                  rewritten_existing_reports=changes['rewritten_files'],
                  newest_report_before=max(((stamp, name) for name, stamp in before.items()), default=None),
                  newest_report_after=max(((stamp, name) for name, stamp in after.items()), default=None),
                  worker_error=failure, results=results)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    saved_modes = ', '.join(row['mode'] for row in results) or 'no completed modes'
    print(f"Saved {args.backend} {saved_modes} measurement: {args.output}")
    if failure:
        print(failure, file=sys.stderr)
        raise SystemExit(1)
    if args.budget:
        failures = budget_failures(report, json.loads(args.budget.read_text()))
        for failure in failures:
            print(failure, file=sys.stderr)
        if failures:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
