"""Profile a scripted Qt instance with isolated state and no native input or services."""
import keychain_guard  # noqa: F401
import argparse
import cProfile
import json
import os
from pathlib import Path
import pstats
import sys
import time
import subprocess
import uuid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--quit-test', action='store_true')
    parser.add_argument('--test-module')
    parser.add_argument('--timing-only', action='store_true',
                        help='skip cProfile, whose overhead inflates the startup times several times over')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    home = args.output / 'home'
    home.mkdir()
    (home / 'tmp').mkdir()
    os.environ.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'roaming'),
                      LOCALAPPDATA=str(home / 'local'), QT_QPA_PLATFORM='offscreen',
                      PYTHONDONTWRITEBYTECODE='1')
    os.environ.update(TMPDIR=str(home / 'tmp'), TMP=str(home / 'tmp'), TEMP=str(home / 'tmp'))
    source = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(source / 'win_app'), str(source / 'win_app/tests'), str(source)]
    if args.test_module:
        import unittest
        result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromName(args.test_module))
        raise SystemExit(0 if result.wasSuccessful() else 1)
    began = time.monotonic()
    profile = cProfile.Profile()
    if not args.timing_only:
        profile.enable()
    from PySide6.QtCore import QEvent, Qt, QTimer
    from PySide6.QtWidgets import QApplication
    from unittest.mock import patch
    import threading
    import app_config
    import kvm_bridge_win as kvm
    import theme
    from core import group_runtime
    from core.desktop_context import DesktopContextFeed
    from contextlib import nullcontext
    # The native file-drag helper is Windows only (kvm_bridge_win builds it under win32).
    file_drag_win = __import__('file_drag_win') if sys.platform == 'win32' else None
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    theme.init_fonts()
    imported = time.monotonic() - began
    path = home / 'settings.json'
    settings = app_config.load_settings(path)
    settings['check_updates'] = False
    app_config.write_settings(path, settings)
    window = None
    indicator = None
    try:
        indicator_at = None
        if sys.platform.startswith("linux"):
            indicator = kvm.LaunchIndicator()
            app.processEvents()
            indicator_at = time.monotonic() - began
        real_start = threading.Thread.start

        def gated_start(thread):
            # On Linux group storage starts on a one-shot thread (7814767e9); protected_seed is
            # patched below, so it reads no keyring. Every other native service stays forbidden.
            owner = getattr(thread._target, '__self__', None)
            if sys.platform.startswith('linux') and getattr(owner, '__module__', '') == 'core.group_runtime':
                return real_start(thread)
            raise AssertionError('native service forbidden')

        with patch.object(threading.Thread, 'start', gated_start), \
                patch.object(kvm.feature_flags, 'AUDIO_FOLLOW_ENABLED', False), \
                patch.object(kvm.WindowsApplication, '_make_pairing', lambda self: None), \
                patch.object(DesktopContextFeed, 'start', return_value=None), \
                (patch.object(file_drag_win.NativeFileDrag, '_start_helper', return_value=None)
                 if file_drag_win else nullcontext()), \
                patch.object(kvm.autostart_win, 'installed_exe', return_value=None), \
                patch.object(group_runtime, 'protected_seed', lambda *_: bytes([5]) * 32):
            constructed_at = time.monotonic()
            window = kvm.WindowsApplication(path, input_controller_available=False)
            ready = time.monotonic() - began
            window.refresh_timer.stop()
            window.full_screen_timer.stop()
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.show()
            for _ in range(5):
                app.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                app.processEvents()
            painted = time.monotonic() - began
            if indicator is not None:
                indicator.close()
            assert window.grab().save(str(args.output / 'ready.png'))
            if not args.timing_only:
                profile.disable()
                profile.dump_stats(str(args.output / 'profile.pstats'))
                with (args.output / 'profile.txt').open('w') as stream:
                    pstats.Stats(profile, stream=stream).sort_stats('cumulative').print_stats(40)
            result = dict(import_seconds=imported, constructor_seconds=ready - (constructed_at - began),
                          ready_seconds=ready, paint_seconds=painted, platform=sys.platform,
                          indicator_seconds=indicator_at,
                          source=str(kvm.__file__), native_services=False,
                          limits='offscreen constructor/first paint; no hooks, pairing or capture')
            (args.output / 'result.json').write_text(json.dumps(result, indent=2))
            print(json.dumps(result), flush=True)
            if args.quit_test:
                name = 'Beamer.STARTUP.' + uuid.uuid4().hex
                listener = kvm.InstanceSignal(window.show_window, name=name, quit=window.quit)
                client_log = (args.output / 'quit-client.log').open('w')
                try:
                    code = ('import sys; import kvm_bridge_win as k; name,pid=sys.argv[1:]; '
                            'sys.argv=["Beamer", "--quit", "--quit-pid", pid]; '
                            'k._instance_server_name=lambda: name; k.main()')
                    env = {**os.environ, 'PYTHONPATH': os.pathsep.join((str(source / 'win_app'), str(source)))}
                    client = subprocess.Popen([sys.executable, '-B', '-c', code, name, str(os.getpid())],
                        env=env, stdout=client_log, stderr=subprocess.STDOUT, text=True)
                    watchdog = QTimer()
                    watchdog.setSingleShot(True)
                    watchdog.timeout.connect(app.quit)
                    watchdog.start(30000)
                    app.exec()
                    # Match production: close IPC immediately when the event loop returns.
                    listener.close()
                    watchdog.stop()
                    client.wait(timeout=10)
                    client_log.flush()
                    text = (args.output / 'quit-client.log').read_text()
                    assert client.returncode == 0, text
                    assert window._closing, 'quit only hid the window'
                    result['quit'] = dict(client_exit=client.returncode, cleanup=window._closing,
                                          listener=name, pid=os.getpid())
                    (args.output / 'result.json').write_text(json.dumps(result, indent=2))
                    print('SCRIPTED_QUIT_PASS', flush=True)
                finally:
                    client_log.close()
                    listener.close()
    finally:
        if indicator is not None:
            indicator.close()
        if window is not None:
            window.quit()
            window.deleteLater()
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()


if __name__ == '__main__':
    main()
