"""The offscreen gate uses native accessibility actions and custom-view mouse events."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest


spec = importlib.util.spec_from_file_location(
    'build1_mac_screens', Path(__file__).resolve().parents[1] / 'tap-plans/build1_mac_screens.py')
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


class TapEventTests(unittest.TestCase):
    def test_native_button_uses_appkit_accessibility_without_desktop_tracking(self):
        actions = []
        class NativeButton:
            def accessibilityPerformPress(self):
                actions.append('clicked')
                return False  # AppKit can complete an action despite returning false.
        application = SimpleNamespace(postEvent_atStart_=lambda *_: self.fail('desktop tracking not permitted'))
        driver.dispatch_mouse_events(NativeButton(), 'down', 'up',
                                     SimpleNamespace(NSButton=NativeButton), application)
        self.assertEqual(actions, ['clicked'])

    def test_custom_view_keeps_its_down_up_event_path(self):
        events = []
        view = SimpleNamespace(mouseDown_=lambda event: events.append(event),
                               mouseUp_=lambda event: events.append(event))
        application = SimpleNamespace(postEvent_atStart_=lambda *_: self.fail('global queue not needed'))
        driver.dispatch_mouse_events(view, 'down', 'up', SimpleNamespace(NSButton=type('Button', (), {})),
                                     application)
        self.assertEqual(events, ['down', 'up'])
