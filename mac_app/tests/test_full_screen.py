import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import kvm_bridge_app

# The 16" MacBook this was found on: a 1728x1117 display whose menu bar is the 33pt notch inset.
DISPLAYS = [(0.0, 0.0, 1728.0, 1117.0)]


def window(pid, layer, x, y, width, height):
    return {
        "kCGWindowOwnerPID": pid,
        "kCGWindowLayer": layer,
        "kCGWindowBounds": {"X": x, "Y": y, "Width": width, "Height": height},
    }


class CoversADisplayTest(unittest.TestCase):
    def test_beamer_is_not_a_full_screen_app_to_itself(self):
        app = mock.Mock()
        workspace = mock.Mock()
        workspace.frontmostApplication.return_value = app
        app.localizedName.return_value = "Beamer"
        app.processIdentifier.return_value = os.getpid()
        appkit = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace))
        with mock.patch.object(kvm_bridge_app, "AppKit", appkit), \
                mock.patch.object(kvm_bridge_app, "_ax_full_screen", return_value=True) as ax:
            self.assertIsNone(kvm_bridge_app.full_screen_app())
        ax.assert_not_called()

    def test_a_zoomed_window_under_the_menu_bar_is_not_full_screen(self):
        self.assertFalse(
            kvm_bridge_app._covers_a_display([window(9, 0, 0, 33, 1728, 1084)], 9, DISPLAYS)
        )

    def test_the_desktop_window_is_not_full_screen(self):
        self.assertFalse(
            kvm_bridge_app._covers_a_display(
                [window(9, -2147483603, 0, 0, 1728, 1117)], 9, DISPLAYS
            )
        )

    def test_a_borderless_window_sized_to_the_display_is(self):
        self.assertTrue(
            kvm_bridge_app._covers_a_display([window(9, 0, 0, 0, 1728, 1117)], 9, DISPLAYS)
        )

    def test_another_process_does_not_count(self):
        self.assertFalse(
            kvm_bridge_app._covers_a_display([window(4, 0, 0, 0, 1728, 1117)], 9, DISPLAYS)
        )


class CheckGatedOnTheHoldsTest(unittest.TestCase):
    """The once-a-second check is an Accessibility call and a window-server list; with both
    holds off nothing reads its answer, so it is not made."""

    def app(self, crossing):
        app = kvm_bridge_app.TrayApp.__new__(kvm_bridge_app.TrayApp)
        app.controller = SimpleNamespace(
            cfg=SimpleNamespace(crossing=crossing), _display_peer_confirmed=False,
            full_screen_app="Stale", _display_peer_fullscreen_display="1")
        app.logger = mock.Mock()
        return app

    def test_both_holds_off_skips_the_query_and_clears_the_answer(self):
        app = self.app({"hold_full_screen": False, "own_screens_hold_full_screen": False})
        with mock.patch.object(kvm_bridge_app, "full_screen_app", return_value="Chrome") as query:
            app.check_full_screen(None)
        query.assert_not_called()
        self.assertIsNone(app.controller.full_screen_app)
        self.assertIsNone(app.controller._display_peer_fullscreen_display)

    def test_either_hold_on_makes_the_query(self):
        for crossing in ({"hold_full_screen": True}, {"own_screens_hold_full_screen": True}):
            with self.subTest(crossing=crossing):
                app = self.app(crossing)
                with mock.patch.object(kvm_bridge_app, "full_screen_app", return_value="Chrome") as query:
                    app.check_full_screen(None)
                query.assert_called_once_with()
                self.assertEqual(app.controller.full_screen_app, "Chrome")

    def test_a_hold_records_the_front_bundle_for_the_log(self):
        app = self.app({"hold_full_screen": True})
        front = mock.Mock()
        front.bundleIdentifier.return_value = "com.apple.TextEdit"
        workspace = mock.Mock()
        workspace.frontmostApplication.return_value = front
        with mock.patch.object(kvm_bridge_app, "full_screen_app", return_value="TextEdit"), \
                mock.patch.object(kvm_bridge_app, "AppKit", SimpleNamespace(
                    NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace))):
            app.check_full_screen(None)
        self.assertEqual(app.controller.front_app_bundle, "com.apple.TextEdit")
        app = self.app({"hold_full_screen": False})
        app.controller.front_app_bundle = "stale"
        app.check_full_screen(None)
        self.assertIsNone(app.controller.front_app_bundle)


class AppHoldLogTest(unittest.TestCase):
    """#76: an app holding an armed crossing writes one info line with the reason and bundle id."""

    def controller(self):
        import bridge

        controller = bridge.KVMController.__new__(bridge.KVMController)
        controller.logger = mock.Mock()
        controller.now = 100.0
        controller.clock = lambda: controller.now
        controller.front_app_bundle = "com.apple.TextEdit"
        controller._app_hold_logged = None
        return controller, bridge

    def test_logged_once_per_hold_then_rate_limited(self):
        controller, bridge = self.controller()
        hold = ("excluded", "TextEdit")
        controller._log_app_hold(hold)
        controller._log_app_hold(hold)
        controller.logger.info.assert_called_once_with(
            "crossing held by app: reason=%s app=%r bundle=%s", "excluded", "TextEdit", "com.apple.TextEdit")
        controller.now += bridge.APP_HOLD_LOG_SECONDS
        controller._log_app_hold(hold)
        self.assertEqual(controller.logger.info.call_count, 2)
        controller._log_app_hold(("full_screen", "TextEdit"))
        self.assertEqual(controller.logger.info.call_count, 3)

    def test_a_flickering_hold_stays_rate_limited(self):
        controller, _bridge = self.controller()
        for _ in range(5):
            controller._log_app_hold(("excluded", "TextEdit"))
            controller._log_app_hold(None)
        controller.logger.info.assert_called_once()


if __name__ == "__main__":
    unittest.main()
