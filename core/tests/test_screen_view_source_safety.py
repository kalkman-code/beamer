import sys
import threading
import os
import types
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mac_app"))

import screen_view_source
from core.tests import made_up_time


@made_up_time.each_test
class ScreenViewSourceSafetyTests(unittest.TestCase):
    def setUp(self):
        self.old_qualified = screen_view_source.MAC_SOURCE_QUALIFIED
        screen_view_source.MAC_SOURCE_QUALIFIED = True
        self.native = self.Native()
        self.consent = self.Consent()
        self.sender = screen_view_source.ScreenViewSender(
            native=self.native, consent=self.consent, start_safety_watch=False)

    def tearDown(self):
        self.sender.stop("test-cleanup")
        screen_view_source.MAC_SOURCE_QUALIFIED = self.old_qualified

    class Native:
        def __init__(self):
            self.observations = []
            self.results = [True, True, False]
            self.stops = 0

        def available(self): return True
        def safe(self, _display_id): return True
        def list_displays(self): return [(17, "Main display")]
        def display_size(self, _display_id): return (1920, 1080)
        def start(self, *_args): return object()

        def observe_safety(self, _handle):
            self.observations.append("fresh")
            return self.results.pop(0) if self.results else False

        def request_keyframe(self, _handle): return None
        def stop(self, _handle): self.stops += 1

    class Consent:
        def __init__(self): self.visible = True
        def confirm(self, _name, completion, **_kwargs): completion(True)
        def choose_display(self, displays, completion, **_kwargs): completion(displays[0][0])
        def show_indicator(self, _name, _stop): return object()
        def indicator_is_visible(self, _indicator): return self.visible
        def hide_indicator(self, _indicator): return None

    def _start(self, unsafe):
        approved, ready = [], threading.Event()

        def approve(value):
            approved.append(value)
            ready.set()

        self.sender.request_approval("Paired viewer", "small", approve,
                                     lambda reason: self.fail(reason))
        self.assertTrue(ready.wait(1))
        self.assertEqual(len(approved), 1)
        self.sender.start(approved[0], lambda *_args: None, unsafe)

    def test_observe_safety_is_fresh_each_call(self):
        self.assertFalse(self.sender.observe_safety())
        self._start(lambda _reason: None)
        self.assertTrue(self.sender.observe_safety())
        self.assertTrue(self.sender.observe_safety())
        self.assertEqual(self.native.observations, ["fresh", "fresh"])

    def test_native_unsafe_observation_revokes_the_active_source(self):
        unsafe, stopped = [], threading.Event()

        def on_unsafe(reason):
            unsafe.append(reason)
            stopped.set()

        self._start(on_unsafe)
        self.assertTrue(self.sender.observe_safety())
        self.assertTrue(self.sender.observe_safety())
        self.assertFalse(self.sender.observe_safety())
        self.assertTrue(stopped.wait(1))
        self.assertEqual(unsafe, ["source-unsafe"])

    def test_indicator_loss_fails_closed_after_native_observation(self):
        unsafe, stopped = [], threading.Event()

        def on_unsafe(reason):
            unsafe.append(reason)
            stopped.set()

        self._start(on_unsafe)
        self.consent.visible = False
        self.assertFalse(self.sender.observe_safety())
        self.assertTrue(stopped.wait(1))
        self.assertEqual(self.native.observations, ["fresh"])
        self.assertEqual(unsafe, ["indicator-unavailable"])

    def test_production_qualification_remains_closed(self):
        screen_view_source.MAC_SOURCE_QUALIFIED = False
        self.assertFalse(self.sender.available())

    @patch.object(os, "getuid", return_value=501, create=True)
    def test_session_safety_uses_typed_quartz_keys_and_requires_explicit_unlock(self, _getuid):
        keys = {
            "kCGSessionOnConsoleKey": "kCGSSessionOnConsoleKey",
            "kCGSessionLoginDoneKey": "kCGSessionLoginDoneKey",
            "kCGSessionUserIDKey": "kCGSSessionUserIDKey",
        }
        session = {
            keys["kCGSessionOnConsoleKey"]: True,
            keys["kCGSessionLoginDoneKey"]: True,
            keys["kCGSessionUserIDKey"]: os.getuid(),
            "CGSSessionScreenIsLocked": False,
        }
        quartz = types.ModuleType("Quartz")
        for name, value in keys.items():
            setattr(quartz, name, value)
        quartz.CGSessionCopyCurrentDictionary = lambda: session

        appkit = types.ModuleType("AppKit")
        appkit.NSWorkspace = types.SimpleNamespace(
            sharedWorkspace=lambda: types.SimpleNamespace(frontmostApplication=lambda: object()))
        native = object.__new__(screen_view_source._MacNative)

        old_literal_lookup = lambda: all((
            session.get("kCGSessionOnConsoleKey") is True,
            session.get("kCGSessionLoginDoneKey") is True,
            session.get("kCGSessionUserIDKey") == os.getuid(),
            session.get("CGSSessionScreenIsLocked") is False,
        ))

        with patch.dict(sys.modules, {"Quartz": quartz, "AppKit": appkit}):
            self.assertTrue(native._session_current())
            self.assertFalse(old_literal_lookup())
            session["CGSSessionScreenIsLocked"] = True
            self.assertFalse(native._session_current())
            del session["CGSSessionScreenIsLocked"]
            self.assertFalse(native._session_current())

    def test_native_safety_observation_does_not_hold_handle_lock_across_callback(self):
        handle = 123
        callback_stopped = threading.Event()
        stop_complete = threading.Event()
        completed_in_call = threading.Event()
        observing_thread = threading.get_ident()
        destroy_threads = []

        class Native(screen_view_source._MacNative):
            def stop(self, value):
                super().stop(value)
                if value not in self._handles:
                    stop_complete.set()

        native = object.__new__(Native)
        native._handles = {handle: object()}
        native._stopping_handles = set()
        native._starting_handles = set()
        native._stop_requested = set()
        native._observing_handles = {}
        native._handle_lock = threading.Lock()

        class Library:
            def BHScreenViewObserveSafety(_self, _handle):
                def stop_from_callback():
                    native.stop(handle)
                    callback_stopped.set()

                callback = threading.Thread(target=stop_from_callback)
                callback.start()
                callback.join(1)
                if not callback.is_alive():
                    completed_in_call.set()
                return 1

            def BHScreenViewStop(_self, _handle):
                return None

            def BHScreenViewDestroy(_self, _handle):
                destroy_threads.append(threading.get_ident())
                return None

        native._library = Library()
        native.observe_safety(handle)
        self.assertTrue(completed_in_call.is_set())
        self.assertTrue(callback_stopped.wait(1))
        self.assertTrue(stop_complete.wait(1))
        self.assertNotEqual(destroy_threads, [observing_thread])
        self.assertNotIn(handle, native._handles)
        self.assertNotIn(handle, native._observing_handles)


if __name__ == "__main__":
    unittest.main()
