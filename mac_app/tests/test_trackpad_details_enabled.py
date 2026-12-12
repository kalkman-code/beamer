"""Design > Trackpad feedback details: Ticks at and Try it follow the switch, off and back on."""
import unittest

import AppKit

from mac_app.tests.design_offscreen import offscreen_control_window, settle


class TrackpadDetailsEnabled(unittest.TestCase):
    def test_controls_are_on_whenever_the_switch_is_on(self):
        AppKit.NSApplication.sharedApplication()
        cleanups = []
        control = offscreen_control_window(paired=True, cleanup=lambda stop, *args: cleanups.append((stop, args)))
        try:
            for stop in (control.previews.stop, control.appearance_watch.stop):
                cleanups.append((stop, ()))
            states = []
            for value in (True, False, True):
                control.haptics_box.value = value
                control._reflect()
                for section in control.design_sections:
                    section.refresh()
                settle(control.window)
                states.append((value, control.tick_steps_select.enabled, control.try_button.enabled,
                               control.tick_steps_select.view.alphaValue() == 1.0 or not value))
            self.assertEqual(states, [(True, True, True, True), (False, False, False, True), (True, True, True, True)])
        finally:
            control.window.close()
            for stop, args in reversed(cleanups):
                try:
                    stop(*args)
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
