import unittest

from core.escape_home import DEFAULT_ENABLED, EscapeHome, EscapeTaps, escape_home_enabled


class EscapeTapsTests(unittest.TestCase):
    def test_three_quick_taps_fire_on_the_third_only(self):
        taps = EscapeTaps()
        self.assertFalse(taps.press(0.0))
        self.assertFalse(taps.press(0.3))
        self.assertTrue(taps.press(0.6))

    def test_two_quick_taps_do_not_trigger_home(self):
        taps = EscapeTaps()
        self.assertFalse(taps.press(0.0))
        self.assertFalse(taps.press(0.1))

    def test_a_slow_tap_starts_the_run_again(self):
        taps = EscapeTaps()
        taps.press(0.0)
        taps.press(0.3)
        self.assertFalse(taps.press(0.9))
        self.assertFalse(taps.press(1.2))
        self.assertTrue(taps.press(1.5))

    def test_exact_window_boundary_counts_and_past_boundary_resets(self):
        taps = EscapeTaps(gap=0.5)
        self.assertFalse(taps.press(1.0))
        self.assertFalse(taps.press(1.5))
        self.assertTrue(taps.press(2.0))

        self.assertFalse(taps.press(3.0))
        self.assertFalse(taps.press(3.5))
        self.assertFalse(taps.press(4.001))

    def test_reset_and_firing_start_from_zero(self):
        taps = EscapeTaps()
        taps.press(0.0)
        taps.press(0.1)
        taps.reset()
        self.assertFalse(taps.press(0.2))
        taps.press(0.3)
        self.assertTrue(taps.press(0.4))
        self.assertFalse(taps.press(0.5))
        self.assertFalse(taps.press(0.6))
        self.assertTrue(taps.press(0.7))

    def test_intervening_key_resets_counter(self):
        taps = EscapeTaps()
        self.assertFalse(taps.on_key(0.0, is_escape=True))
        self.assertFalse(taps.on_key(0.1, is_escape=True))
        self.assertFalse(taps.on_key(0.2, is_escape=False))
        self.assertFalse(taps.on_key(0.3, is_escape=True))
        self.assertFalse(taps.on_key(0.4, is_escape=True))
        self.assertTrue(taps.on_key(0.5, is_escape=True))

        self.assertFalse(taps.press(1.0))
        self.assertFalse(taps.press(1.1))
        self.assertFalse(taps.other_key())
        self.assertFalse(taps.press(1.2))

    def test_auto_repeat_does_not_trigger_or_break_a_fresh_run(self):
        taps = EscapeTaps()
        self.assertFalse(taps.on_key(0.0, is_escape=True))
        for step in range(1, 8):
            self.assertFalse(taps.on_key(step * 0.03, is_escape=True, is_repeat=True))
        self.assertFalse(taps.on_key(0.3, is_escape=True))
        self.assertTrue(taps.on_key(0.5, is_escape=True))

    def test_disabled_mode_is_a_noop(self):
        self.assertFalse(DEFAULT_ENABLED)
        detector = EscapeHome()
        self.assertFalse(detector.enabled)
        for step in range(5):
            self.assertFalse(detector.press(step * 0.1))
            self.assertFalse(detector.on_key(step * 0.1 + 0.05, is_escape=True))

        detector.set_enabled(True)
        self.assertFalse(detector.on_key(1.0, is_escape=True))
        self.assertFalse(detector.on_key(1.1, is_escape=True))
        # Disabling mid-run clears partial state.
        detector.set_enabled(False)
        self.assertFalse(detector.on_key(1.2, is_escape=True))
        detector.set_enabled(True)
        self.assertFalse(detector.on_key(1.3, is_escape=True))
        self.assertFalse(detector.on_key(1.4, is_escape=True))
        self.assertTrue(detector.on_key(1.5, is_escape=True))

    def test_escape_home_enabled_defaults_off_and_requires_strict_true(self):
        for raw in (None, {}, {"escape_home": False}, {"escape_home": None},
                    {"escape_home": 1}, {"escape_home": "true"}):
            with self.subTest(raw=raw):
                self.assertFalse(escape_home_enabled(raw))
        self.assertTrue(escape_home_enabled({"escape_home": True}))

    def test_configurable_taps_gap_and_validation(self):
        detector = EscapeHome(enabled=True, taps=2, gap=0.25)
        self.assertFalse(detector.press(0.0))
        self.assertTrue(detector.press(0.2))
        with self.assertRaises(ValueError):
            EscapeTaps(taps=0)
        with self.assertRaises(ValueError):
            EscapeTaps(gap=-0.1)

    def test_backward_clock_step_restarts_run(self):
        taps = EscapeTaps()
        self.assertFalse(taps.press(10.0))
        self.assertFalse(taps.press(10.1))
        self.assertFalse(taps.press(9.9))
        self.assertFalse(taps.press(10.0))
        self.assertTrue(taps.press(10.1))
