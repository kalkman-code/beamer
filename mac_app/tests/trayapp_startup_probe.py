"""Builds the real TrayApp the way main() does, on a notched screen with a real group journal.

Run by tests/test_trayapp_startup.py in its own process, either from source or with a built
bundle's own interpreter and modules (so bytecode the bundle carries is what gets imported).
Usage: trayapp_startup_probe.py <empty directory>. Prints one `TRAYAPP-PROBE <json>` line and
exits 0, or prints the traceback and exits 1.

Only three things are not real, each because the real one reaches outside this process:
the keychain seed of the group identity (the user's login keychain), the pairing beacon
(a UDP broadcast every Beamer on the network would hear) and the notch (the screen this runs
on may not have one; an NSScreen category gives the top screen a MacBook Pro's notch).
The link listener is real: it listens on a free port for the second or so the probe runs.
The run loop never turns, so the startup timer, show_on_startup and controller.start() do not run.
"""

import importlib.util
import json
import logging
import os
import sys
import traceback
from pathlib import Path

_spec = importlib.util.spec_from_file_location("keychain_guard", Path(__file__).with_name("keychain_guard.py"))
_spec.loader.exec_module(importlib.util.module_from_spec(_spec))

NOTCH_TOP = 32.0
NOTCH_SIDE = 789.0  # Each auxiliary top area of a 16-inch MacBook Pro, in points.


def _notched_screens():
    import AppKit
    import Foundation
    import objc

    class NSScreen(objc.Category(AppKit.NSScreen)):
        def safeAreaInsets(self):
            return Foundation.NSEdgeInsets(NOTCH_TOP, 0.0, 0.0, 0.0)

        def auxiliaryTopLeftArea(self):
            frame = self.frame()
            return Foundation.NSMakeRect(frame.origin.x, frame.origin.y + frame.size.height - NOTCH_TOP,
                                         NOTCH_SIDE, NOTCH_TOP)

        def auxiliaryTopRightArea(self):
            frame = self.frame()
            return Foundation.NSMakeRect(frame.origin.x + frame.size.width - NOTCH_SIDE,
                                         frame.origin.y + frame.size.height - NOTCH_TOP, NOTCH_SIDE, NOTCH_TOP)

    AppKit.NSApplication.sharedApplication()
    screens = AppKit.NSScreen.screens()
    if not screens:
        raise SystemExit("No screen: the probe needs a window-server session")
    top = max(screens, key=lambda screen: screen.frame().origin.y + screen.frame().size.height).frame()
    return [top.origin.x + NOTCH_SIDE, top.origin.x + top.size.width - NOTCH_SIDE]


def _free_port():
    from core.tests.responder_harness import free_port

    return free_port()


def _teardown(app):
    import AppKit

    for name in ("startup_timer", "status_timer", "full_screen_timer", "research_timer"):
        timer = getattr(app, name, None)
        if timer is not None and timer.is_alive():
            timer.stop()
    for stop in (app.update_checker.stop, app.pairing.stop, app.windows_input.stop):
        stop()
    centre = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
    for observer in app.local_action_observers:
        centre.removeObserver_(observer)
    AppKit.NSNotificationCenter.defaultCenter().removeObserver_(app.screen_observer)
    AppKit.NSNotificationCenter.defaultCenter().removeObserver_(app.front_observer)
    app.settings_session_centre.removeObserver_(app.control_window)
    for window in AppKit.NSApp.windows():
        window.orderOut_(None)


def _controller(app_module, cfg, store, logger):
    startup = getattr(app_module, "startup_controller", None)
    if startup is not None:
        return startup(cfg, store, logger)
    # Bundles built before main() shared startup_controller (beta.30 among them): its first two lines.
    book, identity = app_module.bridge.links_from_store(store, app_module.VERSION)
    return app_module.WakingController(cfg, logger=logger, book=book, identity=identity,
                                       hardware=app_module.hardware_mac.hardware_address_towards)


def run(directory):
    directory = Path(directory)
    if any(directory.iterdir()):
        raise SystemExit(f"{directory} is not empty: the probe writes first-run settings there")
    if os.environ.get("RESOURCEPATH"):
        sys.frozen = "macosx_app"  # What py2app's __boot__ sets before it runs the app.
    expected_notch = _notched_screens()

    from contextlib import ExitStack
    import AppKit
    from unittest import mock

    import kvm_bridge_app as app_module
    import macos_compat
    import setup_card
    import shell_windows_mac
    from core import group_runtime, pairing, protocol

    AppKit.NSApplication.sharedApplication()
    app_module.theme.init_fonts()
    logger = logging.getLogger("Beamer")
    logger.setLevel(logging.INFO)
    logger.addHandler(logging.FileHandler(directory / "Beamer.log"))

    store = app_module.SettingsStore(directory / "settings.json")
    settings = dict(store.current())
    settings.update(
        name="Synthetic Mac",
        port=_free_port(),
        check_updates=False,
        files_destination=str(directory / "Downloads" / "Beamer"),
    )
    store.save_settings(settings)
    store.add_peer(pairing.peer_entry(bytes([19]) * 16, "Synthetic PC", "windows", 24800,
                                      protocol.id_text(bytes([7]) * 32), "192.0.2.20", 1))
    cfg = store.load()
    app_module.install(cfg.language)

    seed = bytes([5]) * 32
    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(group_runtime, "protected_seed", lambda *_: seed))
        stack.enter_context(mock.patch.object(app_module, "accessibility_granted", return_value=True))
        stack.enter_context(mock.patch.object(app_module, "post_event_granted", return_value=True))
        stack.enter_context(mock.patch.object(app_module, "input_monitoring_granted", return_value=True))
        stack.enter_context(mock.patch.object(setup_card, "screen_recording_granted", return_value=True))
        stack.enter_context(mock.patch.object(macos_compat, "post_event_access", return_value=True))
        stack.enter_context(mock.patch.object(shell_windows_mac, "windows", return_value=[]))
        journal = group_runtime.GroupRuntime(
            group_runtime.descriptor(app_module.bridge.links_from_store(store, app_module.VERSION)[1]()),
            store.path.with_name("group-state.json"), store.book(), lambda *_: True, lambda: None)
        journal.call("create_group", "Synthetic desk")
        controller = _controller(app_module, cfg, store, logger)
        stack.enter_context(mock.patch.object(pairing.PairingService, "start", lambda self: None))
        app = app_module.TrayApp(controller, store, logger, hidden=True)
        try:
            view = app.groups.view()
            opener = app.control_window.page
            opening_pages = sorted(app.control_window.pages)
            app.control_window._select_page("computers")
            with mock.patch.object(app.control_window, "recheck_permissions") as front:
                AppKit.NSNotificationCenter.defaultCenter().postNotificationName_object_(
                    AppKit.NSApplicationDidBecomeActiveNotification, AppKit.NSApp)
            result = dict(
                version=app_module.VERSION,
                frozen=getattr(sys, "frozen", False),
                grouped_settings=sys.modules["grouped_settings"].__file__,
                expected_notch=expected_notch,
                notch=controller.notch_range and list(controller.notch_range),
                notch_depth=controller.notch_depth,
                groups=[group.get("name") for group in view.get("groups", [])],
                groups_enabled=app.groups.enabled,
                beam_endpoint=getattr(controller, "beam_endpoint", None) is not None,
                node_session=getattr(controller, "node_session", None) is not None,
                opener=opener,
                front_checks=front.call_count,
                opening_pages=opening_pages,
                pages=sorted(app.control_window.pages),
            )
        finally:
            _teardown(app)
            controller.stop()
    print("TRAYAPP-PROBE " + json.dumps(result), flush=True)


if __name__ == "__main__":
    try:
        run(sys.argv[1])
    except BaseException:
        traceback.print_exc()
        sys.stderr.flush()
        os._exit(1)
    sys.stdout.flush()
    # Daemon link threads would otherwise race interpreter shutdown inside PyObjC.
    os._exit(0)
