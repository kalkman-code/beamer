"""Run the Windows fallback chord planner without loading any native library."""

import logging
import threading
import unittest

from core.tests.test_mobile_pairing_config import selected_nodes


class GestureHeldModifiers(unittest.TestCase):
    def test_fallback_keeps_existing_keyboard_modifier_held(self):
        held, events = {"cmd"}, []

        def inject(name, down):
            events.append((name, down))
            if down:
                held.add(name)
            else:
                held.discard(name)

        namespace = selected_nodes("win_app/input_injector.py", ("inject_gesture",),
            {"LOGGER": logging.getLogger(__name__), "_mods_down": held, "inject_key": inject,
             "_state_lock": threading.RLock(), "_release_generation": 0,
             "GESTURE_PLAN": {"swipe_right": ((4, "right"), ("cmd", "ctrl", "left"))}})
        namespace["inject_gesture"]("swipe_right", swipe=lambda *_args: False)
        self.assertEqual(events, [("ctrl", True), ("left", True), ("left", False), ("ctrl", False)])
        self.assertEqual(held, {"cmd"})
