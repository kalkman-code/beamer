"""Parity navigation and audio reachability, through native actions offscreen."""

import copy
import unittest
from unittest.mock import patch

from mac_app.tests.design_offscreen import AppKit, offscreen_control_window, settle
from core import feature_flags, support_matrix
from core.tests.audio_page_fixture import AudioFixture


class ParityAudioTests(unittest.TestCase):
    def setUp(self):
        AppKit.NSApplication.sharedApplication()
        self.control = offscreen_control_window(paired=True, cleanup=self.addCleanup)

    def tearDown(self):
        self.control.window.close()

    def test_parity_button_opens_subpage_and_back_without_saving(self):
        control = self.control
        before = copy.deepcopy(control.settings_store.current())
        control._select_page("app")
        for width in (640, 1100):
            control.window.setFrame_display_(((100000, 100000), (width, 700)), False)
            settle(control.window)
            control.parity_button.view.performClick_(None)
            settle(control.window)
            self.assertEqual(control.page, "parity")
            self.assertFalse(control.pages["parity"].isHidden())
            self.assertTrue(control.parity_back.view.isEnabled())
            self.assertGreater(control.parity_back.view.bounds().size.width, 20)
            body = control.page_bodies["parity"]
            self.assertLessEqual(body.bounds().size.width, control.pages["parity"].contentView().bounds().size.width)
            control.parity_back.view.performClick_(None)
            settle(control.window)
            self.assertEqual(control.page, "app")
        self.assertEqual(control.settings_store.current(), before)

    def test_audio_page_opens_existing_consent_controls(self):
        self.assertTrue(feature_flags.AUDIO_FOLLOW_ENABLED)
        control = self.control
        service = AudioFixture()
        self.enterContext(patch.object(control.audio_page, '_service', service))
        self.enterContext(patch.object(control.audio_page.automatic, 'service', service))
        before = copy.deepcopy(control.settings_store.current())
        control._select_page("audio")
        settle(control.window)
        self.assertEqual(control.page, "audio")
        self.assertFalse(control.pages["audio"].isHidden())
        self.assertFalse(control.audio_page.view.isHidden())
        self.assertGreater(control.audio_page.automatic.toggle.view.bounds().size.width, 20)
        self.assertTrue(control.audio_page.automatic.toggle.view.enabled)
        self.assertFalse(control.audio_page.automatic.mic.value)
        self.assertEqual(control.settings_store.current(), before)

    def test_matrix_records_native_audio_limits(self):
        rows = dict(support_matrix.MATRIX)
        self.assertGreater(len(rows), 30)
        self.assertEqual(rows["Receive audio on headphones"][1], support_matrix.LIMITED)
        self.assertEqual(rows["Send selected app audio"][2:], (support_matrix.NATIVE, support_matrix.NATIVE))
        self.assertTrue(any("unavailable in Flatpak" in line for line in support_matrix.PLATFORM_FEATURES))


if __name__ == "__main__":
    unittest.main()
