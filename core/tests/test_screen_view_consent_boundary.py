import sys
import builtins
from types import SimpleNamespace
import unittest
from pathlib import Path

_MAC_APP = str(Path(__file__).resolve().parents[2] / "mac_app")


def setUpModule():
    path, loaded = list(sys.path), sys.modules.pop("screen_view_source", None)

    def restore():
        sys.path[:] = path
        sys.modules.pop("screen_view_source", None)
        if loaded is not None:
            sys.modules["screen_view_source"] = loaded

    unittest.addModuleCleanup(restore)
    sys.path.insert(0, _MAC_APP)


class ConsentBoundaryTests(unittest.TestCase):
    def test_repeated_indicators_reuse_class_and_keep_distinct_stop_callbacks(self):
        from unittest.mock import patch
        import screen_view_source
        registered = set()
        class ObjCRegistration(type):
            def __new__(meta, name, bases, namespace):
                if name in registered:
                    raise RuntimeError('Objective-C class already registered: ' + name)
                registered.add(name)
                return super().__new__(meta, name, bases, namespace)
        class NSObject(metaclass=ObjCRegistration):
            @classmethod
            def alloc(cls): return object.__new__(cls)
            def init(self): return self
        class Widget:
            @classmethod
            def alloc(cls): return cls()
            @classmethod
            def labelWithString_(cls, _text): return cls()
            @classmethod
            def buttonWithTitle_target_action_(cls, _text, _target, _action): return cls()
            def initWithContentRect_styleMask_backing_defer_(self, *_args): return self
            def contentView(self): return self
            def __getattr__(self, _name): return lambda *_args: None
        appkit = SimpleNamespace(NSPanel=Widget, NSTextField=Widget, NSButton=Widget,
            NSWindowStyleMaskTitled=1, NSBackingStoreBuffered=2, NSFloatingWindowLevel=3,
            NSWindowCollectionBehaviorCanJoinAllSpaces=4,
            NSWindowCollectionBehaviorFullScreenAuxiliary=8)
        foundation = SimpleNamespace(NSObject=NSObject)
        objc = SimpleNamespace(super=builtins.super, python_method=lambda method: method)
        callbacks = []
        with patch.dict(sys.modules, {'AppKit': appkit, 'Foundation': foundation, 'objc': objc}), \
                patch.object(screen_view_source, '_stop_target_class', None, create=True):
            first_owner = screen_view_source._MacConsent(lambda work: work())
            first = first_owner._create_indicator('First', lambda: callbacks.append('first'))
            first_owner.hide_indicator(first)
            second_owner = screen_view_source._MacConsent(lambda work: work())
            second = second_owner._create_indicator('Second', lambda: callbacks.append('second'))
            self.assertIs(type(first[1]), type(second[1]))
            self.assertIsNot(first[1], second[1])
            first[1].stop_(None)
            self.assertEqual(callbacks, ['first'])
            second[1].stop_(None)
            self.assertEqual(callbacks, ['first', 'second'])
            second_owner.hide_indicator(second)
            self.assertEqual(len(registered), 2)

    def test_disabled_module_gate_does_not_construct_native_or_consent_ui(self):
        from unittest.mock import patch
        import screen_view_source
        with patch.object(screen_view_source, '_sender') as factory:
            self.assertFalse(screen_view_source.MAC_SOURCE_QUALIFIED)
            self.assertFalse(screen_view_source.available())
            factory.assert_not_called()

    class Quartz:
        kCGEventSourceStateID = 45
        kCGEventSourceUserData = 42
        kCGEventSourceStateHIDSystemState = 1

        @staticmethod
        def CGEventGetIntegerValueField(event, field):
            return event[field]

    class Event:
        def __init__(self, state, user_data):
            self.native = {45: state, 42: user_data}

        def CGEvent(self):
            return self.native

    def test_accepts_only_unmarked_hardware_input(self):
        from screen_view_source import _physical_local_event

        event = self.Event(self.Quartz.kCGEventSourceStateHIDSystemState, 0)
        self.assertTrue(_physical_local_event(event, self.Quartz))

    def test_rejects_beamer_injected_input(self):
        from screen_view_source import _physical_local_event

        event = self.Event(self.Quartz.kCGEventSourceStateHIDSystemState, 0xBEA3)
        self.assertFalse(_physical_local_event(event, self.Quartz))

    def test_rejects_non_hardware_event_sources(self):
        from screen_view_source import _physical_local_event

        event = self.Event(0, 0)
        self.assertFalse(_physical_local_event(event, self.Quartz))

    def test_fails_closed_when_event_cannot_be_classified(self):
        from screen_view_source import _physical_local_event

        self.assertFalse(_physical_local_event(None, self.Quartz))


if __name__ == "__main__":
    unittest.main()
