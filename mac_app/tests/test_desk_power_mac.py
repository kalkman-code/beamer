import os
from pathlib import Path
import sys
import types
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mac_app"))
import desk_power_mac
from input_injector_mac import INJECTED_MARK


class Quartz:
    kCGEventFlagMaskControl = 0x40000
    kCGEventFlagMaskCommand = 0x100000
    kCGEventSourceUserData = 42
    kCGHIDEventTap = 0
    kCGSessionOnConsoleKey = "kCGSSessionOnConsoleKey"
    kCGSessionLoginDoneKey = "kCGSessionLoginDoneKey"
    kCGSessionUserIDKey = "kCGSSessionUserIDKey"

    def __init__(self):
        self.permitted = True
        self.created, self.posted = [], []
        self.fail_create = None
        self.raise_down = False
        self.session = {self.kCGSessionOnConsoleKey: True, self.kCGSessionLoginDoneKey: True,
                        self.kCGSessionUserIDKey: os.getuid()}

    def CGSessionCopyCurrentDictionary(self):
        return self.session

    def CGPreflightPostEventAccess(self):
        return self.permitted

    def CGEventCreateKeyboardEvent(self, source, key, down):
        self.created.append((source, key, down))
        return None if self.fail_create == down else {"key": key, "down": down}

    def CGEventSetFlags(self, event, flags):
        event["flags"] = flags

    def CGEventSetIntegerValueField(self, event, field, value):
        event[field] = value

    def CGEventPost(self, tap, event):
        self.posted.append((tap, event))
        if event["down"] and self.raise_down:
            raise OSError("post failed after acceptance")


class LockTests(unittest.TestCase):
    def test_permission_denial_never_creates_or_posts_events(self):
        quartz = Quartz()
        quartz.permitted = False
        self.assertFalse(desk_power_mac.lock_desktop(quartz))
        self.assertEqual(quartz.created, [])
        self.assertEqual(quartz.posted, [])

    def test_documented_shortcut_is_tagged_and_has_only_q_events(self):
        quartz = Quartz()
        self.assertTrue(desk_power_mac.lock_desktop(quartz))
        self.assertEqual(quartz.created, [(None, 12, True), (None, 12, False)])
        self.assertEqual(quartz.posted, [(0, {"key": 12, "down": True, "flags": 0x140000, 42: INJECTED_MARK}),
                                        (0, {"key": 12, "down": False, "flags": 0x140000, 42: INJECTED_MARK})])

    def test_both_events_must_exist_before_posting_either(self):
        for failed in (True, False):
            quartz = Quartz()
            quartz.fail_create = failed
            self.assertFalse(desk_power_mac.lock_desktop(quartz))
            self.assertEqual(quartz.posted, [])

    def test_failed_down_still_posts_release(self):
        quartz = Quartz()
        quartz.raise_down = True
        self.assertFalse(desk_power_mac.lock_desktop(quartz))
        self.assertEqual([event[1]["down"] for event in quartz.posted], [True, False])

    def test_session_requires_current_logged_in_unlocked_console_user(self):
        quartz = Quartz()
        self.assertTrue(desk_power_mac.session_safe(quartz))
        for field, value in ((quartz.kCGSessionOnConsoleKey, False),
                             (quartz.kCGSessionLoginDoneKey, False),
                             (quartz.kCGSessionUserIDKey, os.getuid() + 1),
                             ("CGSSessionScreenIsLocked", True)):
            saved = dict(quartz.session)
            quartz.session[field] = value
            self.assertFalse(desk_power_mac.session_safe(quartz), field)
            self.assertFalse(desk_power_mac.lock_desktop(quartz), field)
            self.assertEqual(quartz.posted, [])
            quartz.session = saved
        quartz.session = None
        self.assertFalse(desk_power_mac.session_safe(quartz))

    def test_sdk_literal_session_keys_work_without_pyobjc_constants(self):
        state = {"kCGSSessionOnConsoleKey": True, "kCGSessionLoginDoneKey": True,
                 "kCGSSessionUserIDKey": os.getuid()}
        quartz = types.SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: state)
        self.assertTrue(desk_power_mac.session_safe(quartz))
        state["kCGSSessionOnConsoleKey"] = False
        self.assertFalse(desk_power_mac.session_safe(quartz))


if __name__ == "__main__":
    unittest.main()
