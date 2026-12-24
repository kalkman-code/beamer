"""Profile isolated Mac startup without global input, privacy access or user settings."""
import keychain_guard  # noqa: F401
import argparse
import cProfile
import ctypes
import io
import json
import os
from pathlib import Path
import pstats
import subprocess
import sys
import tarfile
import threading
import time


def instructions_retired(pid=None):
    class Usage(ctypes.Structure):
        _fields_ = [('uuid', ctypes.c_uint8 * 16), ('counters', ctypes.c_uint64 * 35)]
    usage = Usage()
    if ctypes.CDLL(None).proc_pid_rusage(pid or os.getpid(), 4, ctypes.byref(usage)):
        raise OSError('proc_pid_rusage failed')
    return usage.counters[29]


def launch(module, store, output, began, order_front):
    import AppKit
    from unittest.mock import patch
    from core import group_runtime, pairing
    front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier()
    report = dict(errors=[], fixture='synthetic HOME, identity and empty peer list',
        limits='source main/event loop; default-launch metadata fixture; native capture and pairing disabled; focus suppressed; no packaged launcher')
    report['bytecode_cache'] = os.environ.get('STARTUP_BYTECODE_CACHE') == '1'
    set_policy = AppKit.NSApplication.setActivationPolicy_
    indicator_init = module.LaunchIndicator.__init__
    tray_init = module.TrayApp.__init__
    show_on_startup = module.TrayApp.show_on_startup
    popen_init = subprocess.Popen.__init__
    sleep = time.sleep
    trays = []
    launched, slept = [], []

    def counted_popen(process, args, *rest, **kwargs):
        if 'ready_seconds' not in report:
            launched.append(Path(args if isinstance(args, str) else args[0]).name)
        popen_init(process, args, *rest, **kwargs)

    def counted_sleep(seconds):
        if 'ready_seconds' not in report and threading.current_thread() is threading.main_thread():
            slept.append(seconds)
        sleep(seconds)

    def foreground_launch(value):
        report['reported_default_launch'] = None if value is None else bool(value)
        report['default_launch_fixture'] = True
        return False

    def save_report():
        report['complete'] = (report.get('indicator_visible') is True and report.get('window_visible') is True
                              and isinstance(report.get('ready_seconds'), (int, float)))
        report['budget_pass'] = (report['complete'] and report.get('indicator_seconds', 99) <= 2
                                 and report.get('ready_seconds', 99) <= 4)
        (output / 'result.json').write_text(json.dumps(report, indent=2) + '\n')

    def stop_loop():
        report['normal_quit_reached'] = True
        save_report()
        module.AppHelper.stopEventLoop()

    def progress(self, *args, **kwargs):
        indicator_init(self, *args, **kwargs)
        report['indicator_seconds'] = time.monotonic() - began
        report['indicator_visible'] = bool(self.window and self.window.isVisible())
        report['indicator_key'] = bool(self.window and self.window.isKeyWindow())
        if self.window is not None:
            view = self.window.contentView()
            rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
            view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
            (output / 'launch-progress.png').write_bytes(bytes(rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})))

    def shown(tray, timer):
        try:
            show_on_startup(tray, timer)
            window = tray.control_window.window
            report.update(instructions=instructions_retired(), pages_built=sorted(tray.control_window.pages),
                subprocesses=list(launched), main_thread_sleeps=list(slept))
            window.displayIfNeeded()
            report.update(ready_seconds=time.monotonic() - began, window_visible=bool(window.isVisible()),
                window_key=bool(window.isKeyWindow()),
                foreground_unchanged=front == AppKit.NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier())
            view = window.contentView()
            rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
            view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
            (output / 'launch-ready.png').write_bytes(bytes(rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})))
            assert report['indicator_visible'] and not report['indicator_key'], report
            assert report['window_visible'] and not report['window_key'] and report['foreground_unchanged'], report
        except BaseException:
            import traceback
            report['errors'].append(traceback.format_exc())
        finally:
            module.AppHelper.callAfter(leave, tray)

    def leave(tray):
        try:
            tray.quit_app()
        except BaseException:
            import traceback
            report['errors'].append(traceback.format_exc())
            save_report()
            module.AppHelper.stopEventLoop()

    def constructed(self, *args, **kwargs):
        tray_init(self, *args, **kwargs)
        report['constructor_ready_seconds'] = time.monotonic() - began
        trays.append(self)

    # PyObjC cannot assign a saved native selector back to a class. These process-local guards
    # live until this disposable child exits; pure Python product fixtures restore normally.
    AppKit.NSApplication.activateIgnoringOtherApps_ = lambda *_: None
    AppKit.NSWindow.makeKeyAndOrderFront_ = lambda window, _: order_front(window, None)
    try:
        with patch.object(module.WakingController, 'start_input_capture', lambda *_: None), \
                patch.object(module.TrayApp, 'apply_activation_policy',
                    lambda self, **_: set_policy(AppKit.NSApplication.sharedApplication(),
                                                 AppKit.NSApplicationActivationPolicyAccessory)), \
                patch.object(group_runtime, 'protected_seed', lambda *_: bytes([5]) * 32), \
                patch.object(pairing.PairingService, 'start', lambda self: None), \
                patch.object(module.shell_send_mac, 'register_service', lambda *_: None), \
                patch.object(module, 'instance_socket_path', lambda: Path('source-launch.sock')), \
                patch.object(module.login_item, 'is_background_launch', foreground_launch), \
                patch.object(module.notices.Notices, 'ask', lambda *_: None), \
                patch.object(module.notices.Notices, 'post',
                    lambda *_: report['errors'].append('Unexpected user notification requested') or False), \
                patch.object(module.LaunchIndicator, '__init__', progress), \
                patch.object(module.TrayApp, '__init__', constructed), \
                patch.object(module.TrayApp, 'show_on_startup', shown), \
                patch.object(subprocess.Popen, '__init__', counted_popen), \
                patch.object(time, 'sleep', counted_sleep), \
                patch.object(module.rumps, 'quit_application', stop_loop):
            AppKit.NSApp.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
            module.main(['--config', str(store.path)])
    finally:
        for tray in trays:
            tray.control_window.window.orderOut_(None)
        save_report()
        print(json.dumps(report), flush=True)
    assert not report['errors'], report['errors']
    assert report['complete'], 'Source main returned without visible startup completion'


def child(source, output, test_module=None, timing_only=False, quit_test=False, launch_test=False):
    began = time.monotonic()
    resources = Path(os.environ['PYTHONHOME'])
    sys.path[:0] = [str(source / 'mac_app'), str(source / 'mac_app/tests'), str(source)] + [str(resources / part) for part in
        ('lib/python312.zip', 'lib/python3.12', 'lib/python3.12/lib-dynload', '.')]
    import AppKit
    import Quartz
    from unittest.mock import patch

    def forbidden(*args, **kwargs):
        raise RuntimeError('startup probe prohibits focus, global input and privacy requests')

    native_order_front = AppKit.NSWindow.orderFront_
    for name in ('orderFrontRegardless', 'orderFront_', 'makeKeyAndOrderFront_', 'makeKeyWindow'):
        if launch_test and name == 'orderFront_':
            continue
        setattr(AppKit.NSWindow, name, forbidden)
    for name in ('activateIgnoringOtherApps_', 'activateWithOptions_'):
        if hasattr(AppKit.NSApplication, name):
            setattr(AppKit.NSApplication, name, forbidden)
    for name in ('CGEventPost', 'CGEventPostToPid', 'CGWarpMouseCursorPosition', 'CGEventTapCreate',
                 'CGRequestScreenCaptureAccess', 'CGRequestListenEventAccess', 'CGRequestPostEventAccess'):
        if hasattr(Quartz, name):
            setattr(Quartz, name, forbidden)
    # Cleanup may restore cursor association even though capture never started. Keep those
    # restoration calls inside the fixture too, so a scripted instance cannot affect another app.
    for name in ('CGAssociateMouseAndMouseCursorPosition', 'CGDisplayHideCursor', 'CGDisplayShowCursor'):
        if hasattr(Quartz, name):
            setattr(Quartz, name, lambda *_: 0)
    native = AppKit.NSApplication.sharedApplication()
    native.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
    if test_module:
        import unittest
        suite = unittest.defaultTestLoader.loadTestsFromName(test_module)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        sys.stderr.flush()
        os._exit(0 if result.wasSuccessful() else 1)
    profile = cProfile.Profile()
    if not timing_only:
        profile.enable()
    import kvm_bridge_app as module
    assert Path(module.__file__).is_relative_to(source)
    from core import group_runtime, pairing
    import logging
    import socket
    module.theme.init_fonts()
    imported = time.monotonic() - began
    store = module.SettingsStore(Path.home() / 'settings.json')
    raw = dict(store.current())
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    raw.update(name='Synthetic startup Mac', port=port, check_updates=False)
    store.save_settings(raw)
    cfg = store.load()
    module.install(cfg.language)
    if launch_test:
        profile.disable()
        from tests import tcc_guard
        tcc_guard.stub_mac_permissions()
        launch(module, store, output, began, native_order_front)
        return
    controller = module.startup_controller(cfg, store, logging.getLogger('StartupProbe'))
    controller.start_input_capture = lambda: None
    controller_at = time.monotonic() - began
    tray = None
    try:
        with patch.object(group_runtime, 'protected_seed', lambda *_: bytes([5]) * 32), \
                patch.object(pairing.PairingService, 'start', lambda self: None):
            tray = module.TrayApp(controller, store, logging.getLogger('StartupProbe'), hidden=True)
        ready = time.monotonic() - began
        tray.startup_timer.stop()
        if not timing_only:
            profile.disable()
            profile.dump_stats(str(output / 'profile.pstats'))
            report = io.StringIO()
            pstats.Stats(profile, stream=report).sort_stats('cumulative').print_stats(45)
            (output / 'profile.txt').write_text(report.getvalue())
        result = dict(import_seconds=imported, controller_seconds=controller_at,
                      constructor_seconds=ready - controller_at, ready_seconds=ready,
                      source=str(module.__file__), load=os.getloadavg()[0], visible=False,
                      limits='constructor only; no controller.start, focus, Keychain or pairing broadcast')
        (output / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps(result), flush=True)
        if quit_test:
            import threading
            from Foundation import NSDate, NSRunLoop
            endpoint = Path('scripted-quit.sock')
            stopped = threading.Event()
            listener = module.InstanceSignalServer(endpoint, lambda: forbidden(),
                quit=lambda: module.AppHelper.callAfter(tray.quit_app))
            worker = threading.Thread(target=listener.serve_forever, daemon=True)
            worker.start()
            client = None
            try:
                with patch.object(module.rumps, 'quit_application', stopped.set):
                    code = ('import sys; from pathlib import Path; import kvm_bridge_app as k; '
                            'k.instance_socket_path=lambda: Path("scripted-quit.sock"); '
                            'k.main(["--quit", "--quit-pid", sys.argv[1]])')
                    env = {**os.environ, 'PYTHONPATH': os.pathsep.join(sys.path)}
                    client = subprocess.Popen([sys.executable, '-B', '-c', code, str(os.getpid())],
                        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline and (not stopped.is_set() or client.poll() is None):
                        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(.01))
                    assert client.poll() == 0, 'Scripted quit CLI failed or timed out'
                    assert stopped.is_set() and tray._quitting, 'Normal app teardown did not run'
                    result['quit'] = dict(client_exit=client.returncode, cleanup=tray._quitting,
                                          stopped=stopped.is_set(), pid=os.getpid())
                    (output / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
                    print('SCRIPTED_QUIT_PASS', flush=True)
            finally:
                listener.close()
                worker.join(2)
                if client is not None and client.poll() is None:
                    # This probe never signals a process without a saved birth receipt.
                    client.wait(timeout=10)
    finally:
        if tray:
            sys.path.insert(0, str(source / 'mac_app/tests'))
            from trayapp_startup_probe import _teardown
            _teardown(tray)
        controller.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--child', action='store_true')
    parser.add_argument('--test-module')
    parser.add_argument('--timing-only', action='store_true')
    parser.add_argument('--quit-test', action='store_true')
    parser.add_argument('--launch-test', action='store_true')
    parser.add_argument('--bytecode-cache', action='store_true')
    args = parser.parse_args()
    if args.child:
        try:
            child(args.source, args.output, args.test_module, args.timing_only, args.quit_test, args.launch_test)
        except BaseException:
            import traceback
            traceback.print_exc()
            sys.stderr.flush()
            os._exit(1)
        sys.stdout.flush()
        os._exit(0)
    diagnostic = Path.home() / 'Library/Logs/DiagnosticReports'
    before = sorted(p.name for p in diagnostic.iterdir())
    args.output.mkdir(parents=True, exist_ok=False)
    source = args.output / 'source'
    source.mkdir()
    source_sha = subprocess.check_output(['git', '-C', str(args.source), 'rev-parse', 'HEAD'], text=True).strip()
    (args.output / 'source-sha.txt').write_text(source_sha + '\n')
    archive = subprocess.run(['git', '-C', str(args.source), 'archive', source_sha], capture_output=True, check=True)
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as files:
        files.extractall(source, filter='data')
    if args.bytecode_cache:
        import compileall
        import re
        assert sys.version_info[:2] == (3, 12), 'The retained interpreter needs Python 3.12 bytecode'
        for part in ('mac_app', 'core'):
            assert compileall.compile_dir(source / part, quiet=2,
                rx=re.compile(r'[/\\]tests[/\\]')), 'Bytecode cache preparation failed'
        for part in ('theme.py', 'tokens.py'):
            assert compileall.compile_file(source / part, quiet=2)
    home = args.output / 'home'
    home.mkdir()
    (home / 'Library/Application Support').mkdir(parents=True)
    (home / 'tmp').mkdir()
    resources = args.bundle / 'Contents/Resources'
    env = {**os.environ, 'HOME': str(home), 'CFFIXED_USER_HOME': str(home),
           'PYTHONHOME': str(resources), 'PYTHONPATH': os.pathsep.join((str(resources),
               '/opt/homebrew/opt/python@3.12/Frameworks/Python.framework/Versions/3.12/lib/python3.12',
               '/opt/homebrew/opt/python@3.12/Frameworks/Python.framework/Versions/3.12/lib/python3.12/lib-dynload')),
           'PYTHONDONTWRITEBYTECODE': '1', 'QT_QPA_PLATFORM': 'offscreen'}
    env['STARTUP_BYTECODE_CACHE'] = '1' if args.bytecode_cache else '0'
    env.update(TMPDIR=str(home / 'tmp'), TMP=str(home / 'tmp'), TEMP=str(home / 'tmp'))
    command = [str(args.bundle / 'Contents/MacOS/python'), '-B', str(Path(__file__).resolve()),
               '--child', '--source', str(source), '--output', str(args.output)]
    if args.test_module:
        command.extend(['--test-module', args.test_module])
    if args.timing_only:
        command.append('--timing-only')
    if args.quit_test:
        command.append('--quit-test')
    if args.launch_test:
        command.append('--launch-test')
    with (args.output / 'run.log').open('w') as log:
        process = subprocess.Popen(command, env=env, cwd=home, stdout=log, stderr=subprocess.STDOUT)
        birth = subprocess.check_output(['ps', '-p', str(process.pid), '-o', 'pid=,ppid=,lstart=,command='], text=True)
        (args.output / 'owner.txt').write_text(birth)
        try:
            process.wait(timeout=120)
        except subprocess.TimeoutExpired:
            current = subprocess.check_output(['ps', '-p', str(process.pid), '-o', 'pid=,ppid=,lstart=,command='], text=True)
            if current == birth and int(current.split()[1]) == os.getpid():
                process.terminate()
                process.wait(timeout=15)
            raise
    time.sleep(5)
    after = sorted(p.name for p in diagnostic.iterdir())
    added = sorted(set(after) - set(before))
    (args.output / 'diagnostics.json').write_text(json.dumps(dict(before=before, after=after, added=added)))
    print('DIAGNOSTIC_ADDITIONS', added)
    print((args.output / 'run.log').read_text()[-3000:])
    if added or process.returncode:
        raise SystemExit(1)
    if not args.test_module:
        report = json.loads((args.output / 'result.json').read_text())
        if args.launch_test:
            assert report.get('complete') and report.get('budget_pass') and report.get('normal_quit_reached'), report
            assert not report['errors'], report['errors']
        print('RESULT ' + json.dumps(report), flush=True)
    if not args.test_module and not args.timing_only and not args.launch_test:
        print((args.output / 'profile.txt').read_text())


if __name__ == '__main__':
    main()
