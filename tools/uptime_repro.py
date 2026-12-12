"""Does the window grow in memory and slow down as refresh ticks accrue? Arguments: worktree root, unused, then tick counts to sample at. Run with a venv python that has PySide6 and PyNaCl."""
import gc
import os
import subprocess
import sys
import tempfile
import time
import threading
from pathlib import Path
from unittest.mock import patch

root = Path(sys.argv[1]).resolve()
ticks = int(sys.argv[2]) if len(sys.argv) > 2 else 2000
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, str(root))
sys.path.insert(0, str(root / 'win_app'))


def rss_mb():
    return int(subprocess.check_output(['ps', '-o', 'rss=', '-p', str(os.getpid())])) / 1024


with tempfile.TemporaryDirectory(prefix='leak-') as folder:
    os.environ['XDG_CONFIG_HOME'] = folder
    os.environ['LOCALAPPDATA'] = folder
    os.environ['XDG_STATE_HOME'] = folder
    from PySide6.QtGui import QAction, QStandardItemModel
    from PySide6.QtWidgets import QApplication, QMenu
    import kvm_bridge_win as kvm
    import theme

    class W(kvm.WindowsApplication):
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

    def forbidden(*_a, **_k):
        raise RuntimeError('no background services')

    app = QApplication([])
    theme.init_fonts()
    path = kvm.app_config.default_config_path()
    settings = kvm.app_config.load_settings(path)
    settings.update(check_updates=False, appearance='dark', name='Leak machine')
    kvm.app_config.write_settings(path, settings)
    with patch.object(threading.Thread, 'start', forbidden), \
         patch.object(kvm.WindowsApplication, 'start', forbidden), \
         patch.object(kvm.autostart_win, 'installed_exe', return_value=None):
        window = W(path, start_after_first_paint=False)
        window.refresh_timer.stop()
        window.full_screen_timer.stop()
        window.show()
        app.processEvents()
        pages = list(kvm.pages_win.KEYS)

        def switch_times():
            out = {}
            for key in pages:
                best = []
                for _ in range(3):
                    t = time.perf_counter()
                    window._select_page(key)
                    app.processEvents()
                    best.append((time.perf_counter() - t) * 1000)
                out[key] = min(best)
            return out

        def tick_ms(n=50):
            t = time.perf_counter()
            for _ in range(n):
                window._refresh_window()
            return (time.perf_counter() - t) * 1000 / n

        window._select_page(pages[0])
        app.processEvents()
        for _ in range(20):
            window._refresh_window()
        marks = [0] + [int(x) for x in sys.argv[3:]] if len(sys.argv) > 3 else [0, ticks]
        done = 0
        for mark in marks:
            while done < mark:
                window._refresh_window()
                app.processEvents()
                done += 1
            gc.collect()
            times = switch_times()
            print(f'after {done} ticks: rss {rss_mb():.0f} MB, tick {tick_ms():.1f} ms, switches ' +
                  ' '.join(f'{k} {v:.0f}' for k, v in times.items()))
