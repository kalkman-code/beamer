"""Synthetic source admission and revocation; never reads a display."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class ScreenCaptureTests(unittest.TestCase):
    def source(self):
        import screen_view_capture
        source = screen_view_capture.ScreenViewCapture()
        source._indicator = None
        return source

    def test_no_pixels_before_local_consent_or_after_stop(self):
        source = self.source()
        with patch.object(source, '_capture_display', side_effect=AssertionError('unapproved pixels')):
            self.assertIsNone(source.capture())
            source.stop()
            self.assertFalse(source.safe())
            self.assertIsNone(source.capture())

    def test_stop_during_capture_discards_completed_frame(self):
        source = self.source()
        source._display = 42
        source._approved = True
        with patch.object(source, '_session_safe', return_value=True):
            def revoked():
                source.stop()
                from core.portal_peek import Frame
                return Frame(b'not-pixels', 320, 180, 'jpeg')
            with patch.object(source, '_capture_display', side_effect=revoked):
                self.assertIsNone(source.capture())

    def test_unlocked_console_without_lock_flag_and_wrong_user(self):
        source = self.source()
        import Quartz
        current = {Quartz.kCGSessionOnConsoleKey: True,
                   Quartz.kCGSessionLoginDoneKey: True,
                   Quartz.kCGSessionUserIDKey: os.getuid(),
                   'CGSSessionScreenIsLocked': False}
        with patch.object(Quartz, 'CGSessionCopyCurrentDictionary', return_value=current):
            self.assertTrue(source._session_safe())
            del current['CGSSessionScreenIsLocked']
            self.assertTrue(source._session_safe())
            current['CGSSessionScreenIsLocked'] = True
            self.assertFalse(source._session_safe())
            current['CGSSessionScreenIsLocked'] = False
            current[Quartz.kCGSessionUserIDKey] = os.getuid() + 1
            self.assertFalse(source._session_safe())

    def test_denial_does_not_request_system_permission(self):
        source = self.source()
        import Quartz
        answers = []
        with patch.object(source, 'available', return_value=True), patch.object(
                source, '_session_safe', return_value=True), patch.object(
                source, '_choose_display', side_effect=lambda _name, finish, **_kw: finish(None)), patch.object(
                Quartz, 'CGRequestScreenCaptureAccess', side_effect=AssertionError('denied request prompted')):
            source.request('Paired computer', answers.append)
        self.assertEqual(answers, [False])
        self.assertFalse(source.safe())

    def test_saved_display_reopens_without_a_beamer_prompt(self):
        source = self.source()
        import Quartz
        answers = []
        with patch.object(source, "available", return_value=True), patch.object(
                source, "_session_safe", return_value=True), patch.object(
                source, "_physical", return_value=True), patch.object(
                source, "_displays", return_value=[42]), patch.object(
                source, "_show_indicator"), patch.object(
                source, "_choose_display", side_effect=AssertionError("unexpected consent prompt")), patch(
                "desktop_mac.stable_display_key", return_value="saved-display"), patch.object(
                Quartz, "CGPreflightScreenCaptureAccess", return_value=True):
            source.request("Computer", answers.append, remembered="saved-display", persist=True)
        self.assertEqual(answers, [True])
        self.assertEqual(source._display, 42)
        self.assertEqual(source._binding, "saved-display")

    def test_stop_control_remains_visible_when_another_app_is_active(self):
        import AppKit
        source = self.source()
        class UnshownPanel(AppKit.NSPanel):
            def orderFront_(self, _sender):
                pass

        with patch.object(AppKit, 'NSPanel', UnshownPanel):
            source._show_indicator('Paired computer')
        self.assertFalse(source._indicator.hidesOnDeactivate())
        source.stop()


if __name__ == '__main__':
    unittest.main()
