"""The unordered native gate must activate a real control once, or fail explicitly."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest


spec = importlib.util.spec_from_file_location(
    'q13_audio_mute', Path(__file__).resolve().parents[1] / 'tap-plans/q13_audio_mute.py')
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


class TapEventTests(unittest.TestCase):
    def test_native_button_receives_one_accessibility_press(self):
        actions = []

        class NativeButton:
            def accessibilityPerformPress(self):
                actions.append('pressed')
                return True

        driver.dispatch_local_press(NativeButton(), 'down', 'up', SimpleNamespace(NSButton=NativeButton))
        self.assertEqual(actions, ['pressed'])

    def test_native_false_return_does_not_repeat_an_already_dispatched_action(self):
        actions = []
        class NativeButton:
            def accessibilityPerformPress(self):
                actions.append('pressed')
                return False

        driver.dispatch_local_press(NativeButton(), 'down', 'up', SimpleNamespace(NSButton=NativeButton))
        self.assertEqual(actions, ['pressed'])

    def test_custom_view_keeps_its_down_up_event_path(self):
        events = []
        view = SimpleNamespace(mouseDown_=lambda event: events.append(event),
                               mouseUp_=lambda event: events.append(event))
        driver.dispatch_local_press(view, 'down', 'up', SimpleNamespace(NSButton=type('Button', (), {})))
        self.assertEqual(events, ['down', 'up'])
