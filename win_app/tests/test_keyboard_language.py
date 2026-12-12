import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import keyboard_language


def _make_layouts_side_effect(hkls):
    def layouts(count, values):
        if values is not None:
            for index, hkl in enumerate(hkls[:count]):
                values[index] = hkl
        return len(hkls)
    return layouts


class ForegroundTests(unittest.TestCase):
    def test_installed_layout_is_requested_on_the_foreground_window_and_confirmed(self):
        api = mock.Mock()
        api.GetForegroundWindow.return_value = 123
        api.GetWindowThreadProcessId.return_value = 456
        api.GetKeyboardLayout.side_effect = [0x04090409, 0x04190419]
        api.GetKeyboardLayoutList.side_effect = _make_layouts_side_effect([0x04090409, 0x04190419])
        api.PostMessageW.return_value = 1

        with mock.patch.object(keyboard_language, "user32", api):
            self.assertTrue(keyboard_language.select_language("ru"))
        api.PostMessageW.assert_called_once_with(123, keyboard_language.WM_INPUTLANGCHANGEREQUEST, 0, 0x04190419)
        api.ActivateKeyboardLayout.assert_not_called()

    def test_foreground_thread_not_beamers_worker_is_queried(self):
        api = mock.Mock()
        api.GetForegroundWindow.return_value = 123
        api.GetWindowThreadProcessId.return_value = 456
        api.GetKeyboardLayout.return_value = 0x04190419
        with mock.patch.object(keyboard_language, "user32", api):
            self.assertEqual(keyboard_language.current_language(), "ru")
        api.GetKeyboardLayout.assert_called_once_with(456)

    def test_an_uninstalled_language_never_loads_a_layout_or_changes_the_window(self):
        api = mock.Mock()
        api.GetForegroundWindow.return_value = 123
        api.GetWindowThreadProcessId.return_value = 456
        api.GetKeyboardLayout.return_value = 0x04090409
        api.GetKeyboardLayoutList.return_value = 0
        with mock.patch.object(keyboard_language, "user32", api), \
                self.assertLogs("keyboard_language", level="WARNING"):
            self.assertFalse(keyboard_language.select_language("ru"))
        api.PostMessageW.assert_not_called()

    def test_already_active_language_returns_true_without_posting_message(self):
        api = mock.Mock()
        api.GetForegroundWindow.return_value = 123
        api.GetWindowThreadProcessId.return_value = 456
        api.GetKeyboardLayout.return_value = 0x04190419
        with mock.patch.object(keyboard_language, "user32", api):
            self.assertTrue(keyboard_language.select_language("ru-RU"))
        api.GetKeyboardLayoutList.assert_not_called()
        api.PostMessageW.assert_not_called()

    def test_foreground_window_change_during_confirmation_returns_false(self):
        api = mock.Mock()
        api.GetForegroundWindow.side_effect = [123, 999]
        api.GetWindowThreadProcessId.return_value = 456
        api.GetKeyboardLayout.return_value = 0x04090409
        api.GetKeyboardLayoutList.side_effect = _make_layouts_side_effect([0x04090409, 0x04190419])
        api.PostMessageW.return_value = 1

        with mock.patch.object(keyboard_language, "user32", api):
            self.assertFalse(keyboard_language.select_language("ru"))
        api.PostMessageW.assert_called_once()

    def test_refusing_application_times_out_cleanly(self):
        now = [10.0]

        def fake_clock():
            return now[0]

        def fake_sleep(dt):
            now[0] += dt

        api = mock.Mock()
        api.GetForegroundWindow.return_value = 123
        api.GetWindowThreadProcessId.return_value = 456
        api.GetKeyboardLayout.return_value = 0x04090409
        api.GetKeyboardLayoutList.side_effect = _make_layouts_side_effect([0x04090409, 0x04190419])
        api.PostMessageW.return_value = 1

        with mock.patch.object(keyboard_language, "user32", api), \
                self.assertLogs("keyboard_language", level="WARNING"):
            self.assertFalse(
                keyboard_language.select_language(
                    "ru",
                    timeout=0.02,
                    poll_interval=0.005,
                    clock=fake_clock,
                    sleep=fake_sleep,
                )
            )
        api.PostMessageW.assert_called_once_with(123, 0x0050, 0, 0x04190419)

    def test_post_message_failure_and_missing_window_or_thread(self):
        api = mock.Mock()
        api.GetForegroundWindow.return_value = 0
        with mock.patch.object(keyboard_language, "user32", api):
            self.assertFalse(keyboard_language.select_language("ru"))

        api.GetForegroundWindow.return_value = 123
        api.GetWindowThreadProcessId.return_value = 0
        with mock.patch.object(keyboard_language, "user32", api):
            self.assertFalse(keyboard_language.select_language("ru"))

        api.GetWindowThreadProcessId.return_value = 456
        api.GetKeyboardLayout.return_value = 0x04090409
        api.GetKeyboardLayoutList.side_effect = _make_layouts_side_effect([0x04090409, 0x04190419])
        api.PostMessageW.return_value = 0
        with mock.patch.object(keyboard_language, "user32", api):
            self.assertFalse(keyboard_language.select_language("ru"))

    def test_64bit_hkl_and_installed_languages_and_general_allowed(self):
        high_ru = 0xFFFFFFFFF0010419
        de_hkl = 0x04070407
        en_hkl = 0x04090409
        api = mock.Mock()
        api.GetForegroundWindow.return_value = 123
        api.GetWindowThreadProcessId.return_value = 456
        api.GetKeyboardLayout.side_effect = [en_hkl, de_hkl]
        api.GetKeyboardLayoutList.side_effect = _make_layouts_side_effect([en_hkl, high_ru, de_hkl])
        api.PostMessageW.return_value = 1

        with mock.patch.object(keyboard_language, "user32", api):
            self.assertEqual(keyboard_language.language_of(high_ru), "ru")
            self.assertEqual(keyboard_language.installed_languages(), ("en", "ru"))
            self.assertEqual(keyboard_language.installed_languages(allowed=None), ("en", "ru", "de"))
            self.assertTrue(keyboard_language.select_language("de-DE", allowed=None))
        api.PostMessageW.assert_called_once_with(123, 0x0050, 0, de_hkl)

    def test_none_user32_returns_safe_defaults(self):
        with mock.patch.object(keyboard_language, "user32", None):
            self.assertIsNone(keyboard_language.foreground_layout())
            self.assertIsNone(keyboard_language.current_language())
            self.assertEqual(keyboard_language.installed_layouts(), [])
            self.assertEqual(keyboard_language.installed_languages(), ())
            self.assertFalse(keyboard_language.select_language("ru"))
            self.assertFalse(keyboard_language.sync_keyboard_language("ru"))


if __name__ == "__main__":
    unittest.main()
