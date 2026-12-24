"""Time the real Qt pages without starting Beamer's background services."""

import keychain_guard  # noqa: F401
import argparse
import cProfile
import io
import os
from pathlib import Path
import pstats
import sys
import tempfile
import threading
import time
from unittest.mock import patch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--real-platform', action='store_true',
                        help='use the session Qt platform and display a profiling window')
    parser.add_argument('--profile', action='store_true')
    parser.add_argument('--no-refresh', action='store_true',
                        help='stop the periodic window refresh for a comparison run')
    parser.add_argument('--refresh-before-switch', action='store_true',
                        help='include one GUI refresh queued ahead of each page request')
    args = parser.parse_args()
    if not args.real_platform:
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / 'win_app'))

    temporary_parent = root if os.access(root, os.W_OK) else None
    with tempfile.TemporaryDirectory(prefix='page-switch-', dir=temporary_parent) as folder:
        os.environ['XDG_CONFIG_HOME'] = folder
        os.environ['LOCALAPPDATA'] = folder
        os.environ['XDG_STATE_HOME'] = folder
        from PySide6.QtCore import QEvent, QTimer
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QApplication, QMenu, QWidget
        import kvm_bridge_win as kvm
        import theme

        class PaintApplication(QApplication):
            target = None
            painted_at = None

            def notify(self, obj, event):
                watched = obj is self.target and event.type() == QEvent.Type.Paint
                result = super().notify(obj, event)
                if watched and self.painted_at is None:
                    self.painted_at = time.perf_counter()
                return result

        class ProfileWindow(kvm.WindowsApplication):
            def _make_pairing(self):
                return None

            def _build_tray(self):
                self.tray_available = False
                self.tray_menu = QMenu(self)
                for name in ('header_action', 'open_action', 'status_action',
                             'redirect_action', 'pause_action', 'drive_action', 'send_action'):
                    setattr(self, name, QAction(self))

            def _refresh_tray_state(self):
                pass

            def _refresh_tray_directions(self):
                pass

            def _refresh_tray_machines(self):
                pass

        def forbidden(*_args, **_kwargs):
            raise RuntimeError('Background service start attempted during page profiling')

        app = PaintApplication([])
        theme.init_fonts()
        app.setFont(theme.font(theme.TYPE['body']))
        path = kvm.app_config.default_config_path()
        settings = kvm.app_config.load_settings(path)
        settings.update(check_updates=False, appearance='dark', name='Profiling machine')
        kvm.app_config.write_settings(path, settings)
        profiles = {}
        rows = []
        with patch.object(threading.Thread, 'start', forbidden), \
             patch.object(kvm.WindowsApplication, 'start', forbidden), \
             patch.object(kvm.autostart_win, 'installed_exe', return_value=None):
            started = time.perf_counter()
            window = ProfileWindow(path, start_after_first_paint=False)
            construction_ms = (time.perf_counter() - started) * 1000
            if args.no_refresh:
                window.refresh_timer.stop()
                window.full_screen_timer.stop()
            blank = QWidget()
            window.stack.addWidget(blank)
            window.stack.setCurrentWidget(blank)
            window._page = '_profile_blank'
            window._run_previews()
            window.show()
            app.processEvents()

            def settle_blank():
                app.target = None
                window.stack.setCurrentWidget(blank)
                window._page = '_profile_blank'
                window._run_previews()
                app.processEvents()

            for key in kvm.pages_win.KEYS:
                elapsed = []
                batches = []
                for visit in range(3):
                    settle_blank()
                    scroll = window.stack.widget(window._page_indexes[key])
                    app.target = scroll.widget()
                    app.painted_at = None
                    profiler = cProfile.Profile() if args.profile and visit == 0 else None
                    if profiler:
                        profiler.enable()
                    started = time.perf_counter()
                    if args.refresh_before_switch:
                        def queued_switch(page=key):
                            window._refresh_window()
                            window._select_page(page)
                        QTimer.singleShot(0, queued_switch)
                    else:
                        window._select_page(key)
                    deadline = started + 10
                    while app.painted_at is None:
                        app.processEvents()
                        if time.perf_counter() > deadline:
                            raise RuntimeError(f'No page paint within 10 seconds: {key}')
                    elapsed.append((app.painted_at - started) * 1000)
                    batches.append((time.perf_counter() - started) * 1000)
                    if profiler:
                        profiler.disable()
                        profiles[key] = profiler
                rows.append((key, elapsed, batches[0]))
            app.target = None
            window.refresh_timer.stop()
            window.full_screen_timer.stop()
            window.hide()
            window.deleteLater()
            app.processEvents()

        print(f'Qt platform: {app.platformName()}; synthetic unpaired dark settings')
        print('Settings isolated by XDG_CONFIG_HOME and LOCALAPPDATA; temporary directory removed on exit.')
        print(f'Eager window construction: {construction_ms:.2f} ms')
        print(f'Periodic refresh: {"disabled" if args.no_refresh else "enabled"}; background services disabled')
        print(f'Queued refresh before each switch: {args.refresh_before_switch}')
        print('Request to first completed page-widget paint; batch includes children and other pending events.')
        print('Both measurements exclude compositor presentation.')
        print(f'{"Page":<14} {"First (ms)":>12} {"Repeat 1":>12} {"Repeat 2":>12} {"First batch":>12}')
        for key, values, batch in rows:
            print(f'{key:<14}' + ''.join(f'{value:12.2f}' for value in values) + f'{batch:12.2f}')
        for key, profiler in profiles.items():
            stream = io.StringIO()
            pstats.Stats(profiler, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(15)
            print(f'\nFirst visit: {key}\n{stream.getvalue()}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
