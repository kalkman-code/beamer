"""Run unittest commands while forbidding access to the installed Beamer settings tree."""

import os
from pathlib import Path
import runpy
import sys


def protect_settings():
    roots = [Path.home() / "Library/Application Support/Beamer"]
    if sys.platform == "darwin":
        import pwd

        # Test HOME is synthetic; the installed profile still belongs to the real user.
        roots.append(Path(pwd.getpwuid(os.getuid()).pw_dir) / "Library/Application Support/Beamer")
    if sys.platform == "win32":
        import ctypes

        # APPDATA may name a test profile; the shell retains the installed profile's folders.
        folder = ctypes.WinDLL("shell32", use_last_error=True).SHGetFolderPathW
        for identifier in (26, 28):  # CSIDL_APPDATA, CSIDL_LOCAL_APPDATA
            path = ctypes.create_unicode_buffer(32768)
            if folder(None, identifier, None, 0, path) != 0:
                raise OSError("Could not locate the installed Beamer settings")
            roots.append(Path(path.value) / "Beamer")
    roots = [root.resolve() for root in roots]

    def guard(event, values):
        if event != "open" or not values or not isinstance(values[0], (str, bytes, os.PathLike)):
            return
        path = Path(os.fsdecode(values[0])).resolve()
        if any(path == root or root in path.parents for root in roots):
            raise RuntimeError("Installed Beamer settings access is forbidden during verification")

    sys.addaudithook(guard)


def protect_qt():
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    if sys.platform == 'darwin':
        for module in ('AppKit', 'Cocoa'):
            if sys.modules.get(module) is not None:
                raise SystemExit(f'{module} was imported before the Qt test runner started')
            # Refuse accidental PyObjC imports before they can register NSApplication.
            sys.modules[module] = None


if __name__ == "__main__":
    protect_settings()
    source = Path(__file__).resolve().parents[2]
    working_dir = Path.cwd()
    if working_dir == source / 'win_app':
        protect_qt()
    sys.path.insert(0, str(source))
    sys.path.insert(0, str(working_dir))
    sys.argv[0] = "unittest"
    runpy.run_module("unittest", run_name="__main__")
