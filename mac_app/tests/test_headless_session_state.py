"""Fail-closed local login and screen-lock state for the Mac headless role."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from headless_session_state import HeadlessSessionState, MacHeadlessSessionState


class SessionStateTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.snapshot = {"active": True, "uid": 501, "session_id": "session-one"}
        self.callback = None
        self.locked = []
        self.state = HeadlessSessionState(
            read_session=lambda: dict(self.snapshot),
            subscribe=lambda callback: self._subscribe(callback),
            on_locked=lambda reason: self.locked.append(reason),
        )

    def _subscribe(self, callback):
        self.callback = callback
        return lambda: None

    def test_active_console_session_is_not_assumed_unlocked_at_start(self):
        self.state.start()
        first = self.state.context()
        self.assertTrue(first["logged_in"])
        self.assertFalse(first["unlocked"])
        self.assertFalse(first["paused"])
        self.assertEqual(len(first["session_id"]), 32)
        self.assertEqual(self.state.context()["session_id"], first["session_id"])

    def test_only_unlock_event_for_active_session_unlocks_and_lock_releases(self):
        self.state.start()
        self.callback("screen_unlocked")
        self.assertTrue(self.state.context()["unlocked"])
        self.callback("screen_locked")
        self.assertFalse(self.state.context()["unlocked"])
        self.assertEqual(self.locked, ["screen_locked"])

    def test_session_loss_and_sleep_fail_closed(self):
        self.state.start()
        self.callback("screen_unlocked")
        self.snapshot["active"] = False
        self.callback("session_changed")
        self.assertFalse(self.state.context()["logged_in"])
        self.assertFalse(self.state.context()["unlocked"])
        self.snapshot.update(active=True, uid=501)
        self.callback("session_changed")
        self.assertFalse(self.state.context()["unlocked"])
        self.callback("screens_sleep")
        self.assertFalse(self.state.context()["unlocked"])


class NativeSessionReadTests(unittest.TestCase):
    def native(self, state, **constants):
        native = object.__new__(MacHeadlessSessionState)
        native._quartz = SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: state, **constants)
        return native

    def test_sdk_literal_keys_report_active_console_uid(self):
        state = {"kCGSSessionOnConsoleKey": True, "kCGSessionLoginDoneKey": True,
                 "kCGSSessionUserIDKey": 501}
        with patch("headless_session_state.os.getsid", return_value=123):
            self.assertEqual(self.native(state)._read_mac_session(),
                             {"active": True, "uid": 501, "session_id": "501:123"})

    def test_quartz_constants_and_fail_closed_session_checks(self):
        state = {"kCGSSessionOnConsoleKey": True, "kCGSessionLoginDoneKey": True, "kCGSSessionUserIDKey": 501}
        native = self.native(state, kCGSessionOnConsoleKey="kCGSSessionOnConsoleKey",
                             kCGSessionLoginDoneKey="kCGSessionLoginDoneKey", kCGSessionUserIDKey="kCGSSessionUserIDKey")
        self.assertTrue(native._read_mac_session()["active"])
        for key, value in (("kCGSSessionOnConsoleKey", False), ("kCGSessionLoginDoneKey", False), ("kCGSSessionUserIDKey", False),
                           ("kCGSSessionUserIDKey", 0), ("kCGSSessionUserIDKey", "501"), ("CGSSessionScreenIsLocked", True)):
            saved = dict(state)
            state[key] = value
            self.assertEqual(native._read_mac_session(), {"active": False}, (key, value))
            state.clear()
            state.update(saved)


if __name__ == "__main__":
    unittest.main()
