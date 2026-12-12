"""Run on an X11 display or Xvfb; this proves the trigger press is passively grabbed."""

import os
import sys
import unittest

HAS_X11_DISPLAY = sys.platform.startswith("linux") and bool(os.environ.get("DISPLAY"))

if HAS_X11_DISPLAY:
    from Xlib import X, display
    from Xlib.ext import xtest

    from capture_x11 import _Connection


@unittest.skipUnless(HAS_X11_DISPLAY, "requires Linux with a real X11 display or Xvfb")
class BeamCaptureX11LiveTests(unittest.TestCase):
    def test_back_button_grab_replay_delivers_declined_press_and_release(self):
        target = display.Display()
        grabber = _Connection()
        window = None
        try:
            root = target.screen().root
            window = root.create_window(
                0, 0, 180, 120, 0, target.screen().root_depth, X.InputOutput,
                X.CopyFromParent, event_mask=X.ButtonPressMask | X.ButtonReleaseMask,
            )
            window.map()
            window.set_input_focus(X.RevertToParent, X.CurrentTime)
            window.warp_pointer(10, 10)
            target.sync()
            grabber.configure_beam_trigger("button:back")

            xtest.fake_input(target, X.ButtonPress, detail=8)
            target.sync()
            pressed = [event for event in grabber.events(1)
                       if event[0] == "beam" and event[1:] == ("button", 8, True)]
            self.assertEqual(len(pressed), 1)
            grabber.finish_beam_trigger("button", False)
            xtest.fake_input(target, X.ButtonRelease, detail=8)
            target.sync()

            delivered = []
            while target.pending_events():
                event = target.next_event()
                if event.type in (X.ButtonPress, X.ButtonRelease):
                    delivered.append(event.type)
            self.assertEqual(delivered, [X.ButtonPress, X.ButtonRelease])
        finally:
            if window is not None:
                window.destroy()
            grabber.close()
            target.close()

    def test_uninstalling_trigger_grab_restores_ordinary_button_delivery(self):
        target = display.Display()
        grabber = _Connection()
        window = None
        try:
            root = target.screen().root
            window = root.create_window(
                0, 0, 180, 120, 0, target.screen().root_depth, X.InputOutput,
                X.CopyFromParent, event_mask=X.ButtonPressMask | X.ButtonReleaseMask,
            )
            window.map()
            window.set_input_focus(X.RevertToParent, X.CurrentTime)
            window.warp_pointer(10, 10)
            target.sync()
            grabber.configure_beam_trigger("button:back")
            grabber.configure_beam_trigger(None)
            xtest.fake_input(target, X.ButtonPress, detail=8)
            xtest.fake_input(target, X.ButtonRelease, detail=8)
            target.sync()

            delivered = []
            while target.pending_events():
                event = target.next_event()
                if event.type in (X.ButtonPress, X.ButtonRelease):
                    delivered.append(event.type)
            self.assertEqual(delivered, [X.ButtonPress, X.ButtonRelease])
        finally:
            if window is not None:
                window.destroy()
            target.close()
            grabber.close()

    def test_accepted_button_trigger_stays_out_of_the_focused_window(self):
        target = display.Display()
        grabber = _Connection()
        window = None
        try:
            root = target.screen().root
            window = root.create_window(
                0, 0, 180, 120, 0, target.screen().root_depth, X.InputOutput,
                X.CopyFromParent, event_mask=X.ButtonPressMask | X.ButtonReleaseMask,
            )
            window.map()
            window.set_input_focus(X.RevertToParent, X.CurrentTime)
            window.warp_pointer(10, 10)
            target.sync()
            grabber.configure_beam_trigger("button:back")
            xtest.fake_input(target, X.ButtonPress, detail=8)
            target.sync()
            pressed = [event for event in grabber.events(1)
                       if event[0] == "beam" and event[1:] == ("button", 8, True)]
            self.assertEqual(len(pressed), 1)
            grabber.finish_beam_trigger("button", True)
            xtest.fake_input(target, X.ButtonRelease, detail=8)
            target.sync()
            released = [event for event in grabber.events(1)
                        if event[0] == "beam" and event[1:] == ("button", 8, False)]
            self.assertEqual(len(released), 1)
            grabber.finish_beam_trigger("button", True)

            delivered = []
            while target.pending_events():
                event = target.next_event()
                if event.type in (X.ButtonPress, X.ButtonRelease):
                    delivered.append(event.type)
            self.assertEqual(delivered, [])
        finally:
            if window is not None:
                window.destroy()
            target.close()
            grabber.close()


if __name__ == "__main__":
    unittest.main()
