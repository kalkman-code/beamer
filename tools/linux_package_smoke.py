"""Exercise the installed Flatpak's normal startup on an isolated display."""
import json
import os
from pathlib import Path
import runpy
import sys
import sysconfig

# KDE's hook adds /app's site-packages. Preserve it before installing the observation hook.
runpy.run_path(str(Path(sysconfig.get_path("stdlib")) / "sitecustomize.py"))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
expected_version = os.environ["BEAMER_SMOKE_EXPECTED_VERSION"]
session = os.environ["XDG_SESSION_TYPE"]
original_exec = QApplication.exec
result = {"passed": False, "session": session}


def inspect_window():
    try:
        beamer = sys.modules["__main__"]
        app = QApplication.instance()
        windows = [w for w in app.topLevelWidgets()
                   if isinstance(w, beamer.WindowsApplication) and w.isVisible()]
        expected_platform = {"x11": "xcb", "wayland": "wayland"}[session]
        assert app.platformName() == expected_platform, app.platformName()
        assert beamer.VERSION == expected_version, beamer.VERSION
        assert len(windows) == 1, f"visible main windows: {len(windows)}"
        assert windows[0].width() > 0 and windows[0].height() > 0
        assert Path(beamer.__file__).resolve().is_relative_to("/app/share/beamer")
        result.update(passed=True, version=beamer.VERSION, platform=app.platformName(),
                      window=[windows[0].width(), windows[0].height()])
    except Exception as exc:
        result["error"] = repr(exc)
    finally:
        print("LINUXPKG " + json.dumps(result, sort_keys=True), flush=True)
        QApplication.instance().quit()


def event_loop():
    QTimer.singleShot(8000, inspect_window)
    original_exec()
    return 0 if result["passed"] else 1


if Path(sys.argv[0]).name == "kvm_bridge_win.py" and len(sys.argv) == 1:
    QApplication.exec = staticmethod(event_loop)
