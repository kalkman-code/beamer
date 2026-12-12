"""Input capture regressions without hooks, event posting or desktop changes."""

import unittest

from core.tests import test_windows_accent_releases as windows


class ShiftCaptureTests(unittest.TestCase):
    def setUp(self):
        self.case = windows.WindowsReleaseTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def test_releasing_either_shift_keeps_the_other_shift_in_translation(self):
        self.case.translate = lambda vk, scan, state: "A" if state.get(0x10) else "a"
        for first, second in ((0xa0, 0xa1), (0xa1, 0xa0)):
            with self.subTest(first=first):
                self.case.feed(first, True, 0x2a if first == 0xa0 else 0x36)
                self.case.feed(second, True, 0x2a if second == 0xa0 else 0x36)
                self.case.feed(first, False, 0x2a if first == 0xa0 else 0x36)
                self.case.feed(0x41, True, 0x1e)
                self.case.feed(0x41, False, 0x1e)
                self.case.feed(second, False, 0x2a if second == 0xa0 else 0x36)
                letters = [m["key"] for m in self.case.messages() if m.get("key") in ("a", "A")]
                self.assertEqual(letters, ["A", "A"])
                self.assertFalse(self.case.hooks._state.shift_down)

    def test_shift_repeat_does_not_leave_shift_stuck_after_release(self):
        for down in (True, True, False):
            self.case.feed(0xa0, down, 0x2a)
        self.assertFalse(self.case.hooks._state.shift_down)


if __name__ == "__main__":
    unittest.main()
