"""Does the GlobalShortcuts portal tell Beamer when its shortcut is pressed? One minute, on Fedora.

Copy this file and win_app/global_shortcut_portal.py into one folder, then from the affected session:

    flatpak run --command=python3 --filesystem=<dir> uk.co.kalkman.beamer <dir>/probe_global_shortcut.py

Running inside the Flatpak is what makes the portal see the app id uk.co.kalkman.beamer. The
desktop asks once to allow the shortcut; press it and "Activated" is printed. Proven in the
beamer-wl VM to bind under the app id from inside an installed 1.5.3 Flatpak (14-10-2026)."""

import sys
import threading
import time
from pathlib import Path


def add_import_roots() -> None:
    script = Path(__file__).resolve()
    repo = script.parent.parent
    # Last inserted is searched first: this folder's global_shortcut_portal.py, then the repo's,
    # then the installed app's portal.py and core, which a 1.5.3 install has without the new module.
    for path in (Path("/app/share/beamer"), Path("/app/share/beamer/win_app"), repo, repo / "win_app", script.parent):
        if path.is_dir() and str(path) not in sys.path:
            sys.path.insert(0, str(path))


add_import_roots()

try:
    import core.i18n  # noqa: F401
except ImportError:
    # An installed 1.5.3 has no core.i18n, which global_shortcut_portal imports for tr().
    import types

    import core
    core.i18n = sys.modules["core.i18n"] = types.SimpleNamespace(tr=lambda message: message)

import global_shortcut_portal
import portal


def main() -> int:
    activated = threading.Event()
    shortcut = global_shortcut_portal.GlobalShortcut(portal.JeepneyBus, lambda: (print("Activated", flush=True), activated.set()))
    shortcut.start()
    deadline = time.monotonic() + 60
    bound = False
    try:
        while time.monotonic() < deadline:
            if shortcut.refused:
                print("Refused", flush=True)
                return 1
            if shortcut.available is False:
                print("GlobalShortcuts portal unavailable", flush=True)
                return 1
            if shortcut.trigger_description is not None and not bound:
                print("Bound: {trigger}".format(trigger=shortcut.trigger_description), flush=True)
                bound = True
            if activated.wait(0.1):
                return 0
            if shortcut.available is True and shortcut.session_handle is None and shortcut._thread is not None and not shortcut._thread.is_alive():
                print("Global shortcut session ended before binding", flush=True)
                return 1
        print("No Activated within 60 s", flush=True)
        return 1
    finally:
        shortcut.stop()


if __name__ == "__main__":
    raise SystemExit(main())
