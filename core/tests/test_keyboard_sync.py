import threading
import time
import unittest
from unittest import mock

from core import keyboard_sync, protocol

B = b"\x02" * 16
HERE = b"\x01" * 16


def key(name, down=True):
    return {"type": "keydown" if down else "keyup", "data": {"key": name}}


class FakeClock:
    def __init__(self, start=100.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


class NormalisationTests(unittest.TestCase):
    def test_bcp47_and_posix_tags_normalise_to_primary_language(self):
        cases = [
            ("ru", "ru"),
            ("RU", "ru"),
            ("ru-RU", "ru"),
            ("ru_RU", "ru"),
            ("en", "en"),
            ("en-US", "en"),
            ("en_GB", "en"),
            ("  de-DE  ", "de"),
            ("pt-BR", "pt"),
            ("zh-Hans-CN", "zh"),
            ("tr-TR", "tr"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(keyboard_sync.normalise_language(raw), expected)

    def test_invalid_or_disallowed_tags_return_none(self):
        for bad in (None, "", "   ", 123, True, False, [], {}, "a", "english",
                    "en;rm", "en/ru", "ru--RU", "en-", "-en", "12-34", "a" * 40):
            with self.subTest(bad=bad):
                self.assertIsNone(keyboard_sync.normalise_language(bad))
        self.assertIsNone(keyboard_sync.normalise_language("de-DE", allowed=keyboard_sync.LANGUAGES))
        self.assertEqual(keyboard_sync.normalise_language("ru-RU", allowed=keyboard_sync.LANGUAGES), "ru")

    def test_tis_metadata_prefers_languages_and_falls_back_to_source_id(self):
        self.assertEqual(keyboard_sync.language_from_tis(["ru-RU"], "com.apple.keylayout.US"), "ru")
        self.assertEqual(keyboard_sync.language_from_tis(["de", "en-GB"], allowed=keyboard_sync.LANGUAGES), "en")
        self.assertEqual(keyboard_sync.language_from_tis(["de-DE"]), "de")
        self.assertEqual(keyboard_sync.language_from_tis((), "com.apple.keylayout.RussianWin"), "ru")
        self.assertEqual(keyboard_sync.language_from_tis(None, "com.apple.keylayout.Russian"), "ru")
        self.assertEqual(keyboard_sync.language_from_tis(None, "com.apple.keylayout.ABC"), "en")
        self.assertEqual(keyboard_sync.language_from_tis(None, "com.apple.keylayout.British"), "en")
        self.assertEqual(keyboard_sync.language_from_tis(None, "com.apple.keylayout.USInternational-PC"), "en")
        self.assertEqual(keyboard_sync.language_from_tis(None, "com.apple.keylayout.German"), "de")
        self.assertEqual(keyboard_sync.language_from_tis(None, "com.apple.keylayout.Turkish-QWERTY-PC"), "tr")
        self.assertIsNone(keyboard_sync.language_from_tis(None, "com.apple.keylayout.German", allowed=keyboard_sync.LANGUAGES))
        self.assertIsNone(keyboard_sync.language_from_tis((), "com.apple.inputmethod.Unknown"))

    def test_hkl_mapping_handles_standard_64bit_and_invalid_values(self):
        self.assertEqual(keyboard_sync.language_from_hkl(0x04090409), "en")
        self.assertEqual(keyboard_sync.language_from_hkl(0x08090809), "en")
        self.assertEqual(keyboard_sync.language_from_hkl(0x04190419), "ru")
        self.assertEqual(keyboard_sync.language_from_hkl(0x04070407), "de")
        self.assertEqual(keyboard_sync.language_from_hkl(0x040C040C), "fr")
        self.assertEqual(keyboard_sync.language_from_hkl(0x041F041F), "tr")
        self.assertEqual(keyboard_sync.language_from_hkl(0xFFFFFFFFF0010409), "en")
        self.assertEqual(keyboard_sync.language_from_hkl(-0x0FFEFC00 + 0x0419), "ru")
        self.assertIsNone(keyboard_sync.language_from_hkl(0x04070407, allowed=keyboard_sync.LANGUAGES))
        for bad in (None, 0, True, False, "0x04090409", 0x03FF):
            with self.subTest(bad=bad):
                self.assertIsNone(keyboard_sync.language_from_hkl(bad))


class EchoSuppressorTests(unittest.TestCase):
    def test_suppresses_matching_language_within_window_and_expires(self):
        clock = FakeClock()
        echo = keyboard_sync.EchoSuppressor(window_s=0.35, clock=clock)
        self.assertFalse(echo.is_echo("ru"))
        echo.record_remote_apply("ru")
        self.assertTrue(echo.is_echo("ru"))
        self.assertTrue(echo.is_echo("ru-RU"))
        clock.advance(0.30)
        self.assertTrue(echo.is_echo("ru"))
        clock.advance(0.10)
        self.assertFalse(echo.is_echo("ru"))

    def test_different_language_is_not_an_echo_and_clears_window(self):
        clock = FakeClock()
        echo = keyboard_sync.EchoSuppressor(window_s=0.35, clock=clock)
        echo.record_remote_apply("ru")
        self.assertFalse(echo.is_echo("en"))
        self.assertFalse(echo.is_echo("ru"))

    def test_reset_and_invalid_inputs(self):
        clock = FakeClock()
        echo = keyboard_sync.EchoSuppressor(window_s=0.35, clock=clock)
        echo.record_remote_apply("invalid")
        self.assertFalse(echo.is_echo("ru"))
        echo.record_remote_apply("en")
        self.assertFalse(echo.is_echo(None))
        echo.reset()
        self.assertFalse(echo.is_echo("en"))


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.language = "ru"
        self.backend = mock.Mock()
        self.backend.current_language.side_effect = lambda: self.language
        self.backend.select_language.side_effect = self.select
        self.sender = keyboard_sync.Outbound(self.backend)

    def select(self, language):
        self.language = language
        return True

    def send(self, message, **kwargs):
        return self.sender.messages(
            B,
            message,
            enabled=kwargs.get("enabled", True),
            caps=kwargs.get("caps", {"input_language"}),
        )

    def test_opt_in_and_peer_capability_are_both_required(self):
        message = key("ю")
        for options in ({"enabled": False}, {"caps": set()}):
            self.assertEqual(self.send(message, **options), [message])
        self.backend.current_language.assert_not_called()

    def test_language_goes_with_focus_and_typing_without_changing_the_original(self):
        focus = protocol.focus_v6(1, HERE)
        for message in (focus, key("ю"), key("ю", False)):
            self.assertEqual(self.send(message)[0]["data"]["input_language"], "ru")
            self.assertNotIn("input_language", message["data"])

    def test_bcp47_backend_language_is_normalised_before_wire_tagging(self):
        self.language = "ru-RU"
        self.assertEqual(self.send(key("ю"))[0]["data"]["input_language"], "ru")
        changed = self.sender.toggle_language()
        self.assertEqual(changed, {"type": "input_language", "data": {"language": "en"}})
        self.backend.select_language.assert_called_once_with("en")

    def test_bare_alt_shift_is_one_language_change_and_no_remote_modifiers(self):
        result = []
        for message in (key("alt"), key("shift"), key("shift", False), key("alt", False)):
            result += self.send(message)
        self.assertEqual(result, [{"type": "input_language", "data": {"language": "en"}}])
        self.backend.select_language.assert_called_once_with("en")
        self.assertEqual(self.send(key("a"))[0]["data"]["input_language"], "en")

    def test_altgr_shift_typing_alt_tab_ctrl_alt_shift_and_mouse_keep_their_events(self):
        cases = [
            [key("alt_r"), key("shift"), key("@"), key("@", False), key("shift", False), key("alt_r", False)],
            [key("alt"), key("tab"), key("tab", False), key("alt", False)],
            [key("ctrl"), key("alt"), key("shift"), key("shift", False), key("alt", False), key("ctrl", False)],
            [key("alt"), {"type": "mousedown", "data": {"button": "left"}}, key("alt", False)],
        ]
        for messages in cases:
            with self.subTest(messages=messages):
                self.sender.forget(B)
                result = [part for message in messages for part in self.send(message)]
                for part in result:
                    part["data"].pop("input_language", None)
                self.assertEqual(result, messages)
        self.backend.select_language.assert_not_called()

    def test_missing_layout_preserves_the_original_chord(self):
        self.backend.select_language.side_effect = lambda language: False
        messages = [key("alt"), key("shift"), key("alt", False), key("shift", False)]
        self.assertEqual([part for message in messages for part in self.send(message)], messages)

    def test_disconnection_discards_buffered_modifiers(self):
        self.assertEqual(self.send(key("alt")), [])
        self.sender.forget(B)
        self.assertEqual(len(self.send(key("a"))), 1)

    def test_outbound_echo_helpers(self):
        self.sender.note_remote_applied("ru")
        self.assertTrue(self.sender.is_remote_echo("ru"))
        self.assertFalse(self.sender.is_remote_echo("en"))


class AsyncLayoutSwitcherTests(unittest.TestCase):
    def test_no_thread_started_until_first_valid_request(self):
        switcher = keyboard_sync.AsyncLayoutSwitcher(lambda _lang: True)
        self.addCleanup(switcher.close)
        self.assertFalse(switcher.is_alive)
        self.assertFalse(switcher.request("xx"))
        self.assertFalse(switcher.is_alive)

    def test_request_is_non_blocking_and_coalesces_latest_target(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def slow_select(language):
            calls.append(language)
            if len(calls) == 1:
                started.set()
                release.wait(2.0)
            return True

        switcher = keyboard_sync.AsyncLayoutSwitcher(slow_select)
        self.addCleanup(switcher.close)

        t0 = time.monotonic()
        self.assertTrue(switcher.request("ru"))
        self.assertTrue(started.wait(1.0))
        # Rapid intermediate changes arrive while "ru" is blocked in a slow app.
        self.assertTrue(switcher.request("en"))
        self.assertTrue(switcher.request("ru"))
        self.assertTrue(switcher.request("en"))
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5)
        self.assertEqual(switcher.pending, "en")

        release.set()
        self.assertTrue(switcher.flush(2.0))
        self.assertEqual(calls, ["ru", "en"])
        self.assertEqual(switcher.last_applied, "en")

    def test_already_active_language_skips_os_select(self):
        select = mock.Mock(return_value=True)
        results = []
        switcher = keyboard_sync.AsyncLayoutSwitcher(
            select,
            current_language=lambda: "ru-RU",
            on_result=lambda lang, ok: results.append((lang, ok)),
        )
        self.addCleanup(switcher.close)

        self.assertTrue(switcher.request("ru"))
        self.assertTrue(switcher.flush(2.0))
        select.assert_not_called()
        self.assertEqual(results, [])
        self.assertEqual(switcher.last_applied, "ru")

    def test_failure_backoff_blocks_retries_until_window_expires_without_blocking_other_language(self):
        clock = FakeClock()
        calls = []
        results = []

        def flaky(language):
            calls.append(language)
            if language == "ru":
                raise OSError("foreground app refused")
            return True

        switcher = keyboard_sync.AsyncLayoutSwitcher(
            flaky,
            on_result=lambda lang, ok: results.append((lang, ok)),
            retry_after_s=5.0,
            clock=clock,
        )
        self.addCleanup(switcher.close)

        with self.assertLogs("core.keyboard_sync", level="ERROR"):
            self.assertTrue(switcher.request("ru"))
            self.assertTrue(switcher.flush(2.0))
        self.assertEqual(calls, ["ru"])
        self.assertEqual(results, [("ru", False)])

        # Immediate retry for failed "ru" is suppressed by backoff.
        self.assertFalse(switcher.request("ru"))
        # Different language "en" still runs immediately.
        self.assertTrue(switcher.request("en"))
        self.assertTrue(switcher.flush(2.0))
        self.assertEqual(calls, ["ru", "en"])
        self.assertEqual(results, [("ru", False), ("en", True)])

        # Once backoff expires, "ru" may retry.
        clock.advance(5.0)
        with self.assertLogs("core.keyboard_sync", level="ERROR"):
            self.assertTrue(switcher.request("ru"))
            self.assertTrue(switcher.flush(2.0))
        self.assertEqual(calls, ["ru", "en", "ru"])

    def test_echo_suppressor_updated_on_remote_apply(self):
        clock = FakeClock()
        echo = keyboard_sync.EchoSuppressor(window_s=0.35, clock=clock)
        switcher = keyboard_sync.AsyncLayoutSwitcher(
            lambda _lang: True,
            echo_suppressor=echo,
            clock=clock,
        )
        self.addCleanup(switcher.close)

        self.assertTrue(switcher.request("ru"))
        self.assertTrue(switcher.flush(2.0))
        self.assertTrue(echo.is_echo("ru"))

    def test_cancel_pending_and_close_stop_worker_cleanly(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def slow_select(language):
            calls.append(language)
            started.set()
            release.wait(2.0)
            return True

        switcher = keyboard_sync.AsyncLayoutSwitcher(slow_select)
        self.assertTrue(switcher.request("ru"))
        self.assertTrue(started.wait(1.0))
        self.assertTrue(switcher.request("en"))
        switcher.cancel_pending()
        self.assertIsNone(switcher.pending)

        release.set()
        self.assertTrue(switcher.flush(2.0))
        self.assertEqual(calls, ["ru"])

        switcher.close(2.0)
        self.assertFalse(switcher.is_alive)
        self.assertFalse(switcher.request("en"))


if __name__ == "__main__":
    unittest.main()
