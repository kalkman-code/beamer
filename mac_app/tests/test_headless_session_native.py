"""Native session observations use inert notification centres and synthetic session data."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import headless_session_state as sessions


class NativeHeadlessSessionTests(unittest.TestCase):
    def setUp(self):
        self.locked = []
        self.state = sessions.MacHeadlessSessionState(on_locked=self.locked.append)
        self.session = {"kCGSessionUserIDKey": 501, "kCGSessionLoginDoneKey": True,
                        "kCGSessionOnConsoleKey": True}
        self.state._quartz = NS(kCGSessionUserIDKey='kCGSessionUserIDKey',
            kCGSessionLoginDoneKey='kCGSessionLoginDoneKey', kCGSessionOnConsoleKey='kCGSessionOnConsoleKey',
            CGSessionCopyCurrentDictionary=mock.Mock(side_effect=lambda: dict(self.session)))
        self.distributed, self.workspace = mock.Mock(), mock.Mock()
        self.callbacks, self.tokens = {}, []

        def subscribe(name, _object, _queue, callback):
            self.callbacks[name] = callback
            token = object()
            self.tokens.append(token)
            return token

        self.workspace.addObserverForName_object_queue_usingBlock_.side_effect = subscribe
        self.state._appkit = NS(
            NSDistributedNotificationCenter=NS(defaultCenter=lambda: self.distributed),
            NSWorkspace=NS(sharedWorkspace=lambda: NS(notificationCenter=lambda: self.workspace)))

    def test_native_session_requires_a_valid_logged_in_console_user(self):
        self.assertTrue(self.state._read_mac_session()["active"])
        for changes in ({"kCGSessionUserIDKey": True}, {"kCGSessionUserIDKey": 0},
                        {"kCGSessionUserIDKey": "501"}, {"kCGSessionLoginDoneKey": False},
                        {"kCGSessionOnConsoleKey": False}, {"CGSSessionScreenIsLocked": True}):
            with self.subTest(changes=changes):
                original = dict(self.session)
                self.session.update(changes)
                self.assertEqual(self.state._read_mac_session(), {"active": False})
                self.session = original
        self.state._quartz.CGSessionCopyCurrentDictionary.side_effect = OSError("WindowServer unavailable")
        self.assertEqual(self.state._read_mac_session(), {"active": False})

    def test_native_notifications_unlock_only_after_event_and_release_every_observer(self):
        self.state.start()
        self.state.start()
        self.assertEqual(len(self.tokens), 3)
        self.assertFalse(self.state.context()["unlocked"])
        observer = self.state._distributed_observer
        observer.screenUnlocked_(None)
        self.assertTrue(self.state.context()["unlocked"])
        self.callbacks["NSWorkspaceScreensDidSleepNotification"](None)
        self.assertFalse(self.state.context()["unlocked"])
        self.assertEqual(self.locked, ["screens_sleep"])
        observer.screenUnlocked_(None)
        observer.screenLocked_(None)
        self.assertEqual(self.locked, ["screens_sleep", "screen_locked"])
        self.state.stop()
        self.state.stop()
        self.assertEqual(self.workspace.removeObserver_.call_args_list,
                         [mock.call(token) for token in self.tokens])
        self.distributed.removeObserver_name_object_.assert_called_once_with(observer, None, None)
        self.assertIsNone(self.state._distributed_observer)

    def test_active_user_change_invalidates_unlock_and_changes_public_session_id(self):
        self.state.start()
        self.addCleanup(self.state.stop)
        self.state._distributed_observer.screenUnlocked_(None)
        original = self.state.context()["session_id"]
        self.session["kCGSessionUserIDKey"] = 502
        self.callbacks["NSWorkspaceSessionDidBecomeActiveNotification"](None)
        current = self.state.context()
        self.assertFalse(current["unlocked"])
        self.assertNotEqual(current["session_id"], original)
        self.assertEqual(self.locked, ["session_changed"])

    def test_missing_or_locked_native_session_cannot_be_unlocked_by_a_stale_event(self):
        self.state.start()
        self.addCleanup(self.state.stop)
        self.session.clear()
        self.state._distributed_observer.screenUnlocked_(None)
        self.assertEqual(self.state.context(),
                         {"logged_in": False, "unlocked": False, "paused": False, "session_id": ""})
