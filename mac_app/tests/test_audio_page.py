"""The native Audio page with synthetic preferences and an unordered window."""

import unittest

import AppKit

from audio_page import AudioPage
from core.tests.audio_page_fixture import AudioFixture, PEER
from settings_store import SettingsError
import pages


class AudioPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.service = AudioFixture()
        self.page = AudioPage(lambda: self.service.settings, self.service.save, service=self.service)

    def test_switches_lead_and_device_preferences_stay_in_more(self):
        self.assertEqual(next(row[3] for row in pages.PAGES if row[0] == 'audio'), '')
        panel = self.page.automatic
        self.assertTrue(panel.toggle.value)
        self.assertFalse(panel.mic.value)
        self.assertFalse(self.page.more.is_open)
        self.page.open_more()
        self.assertTrue(self.page.more.is_open)
        self.assertEqual(set(self.page._choices), {'output', 'mic_input', 'capture_app'})
        self.assertEqual(self.page.output.titleOfSelectedItem(), 'System default')
        self.assertEqual(self.page._choices['mic_input'].titleOfSelectedItem(), 'System default')
        self.assertEqual(self.page._choices['capture_app'].titleOfSelectedItem(), 'All apps')
        self.assertFalse(self.service.calls)

    def test_missing_input_choice_and_failed_save_keep_current_preferences(self):
        self.page._choose('mic_input', 1)
        self.service.devices['mic_inputs'] = []
        self.page.refresh()
        self.assertEqual(self.page._choices['mic_input'].titleOfSelectedItem(), 'Saved choice (unavailable)')
        def fail(_raw):
            raise SettingsError('Synthetic save failure')
        self.page._save = fail
        self.assertFalse(self.page.set_hearing(False))
        self.assertTrue(self.page.automatic.toggle.value)
        self.assertEqual(self.page.feedback.text, 'Synthetic save failure')

    def test_crossing_prompt_can_be_dismissed_without_an_approval(self):
        self.service.offer = (PEER, object())
        self.page.refresh()
        self.assertEqual(self.page.automatic.prompt.description.text, 'Hear Studio PC here?')
        self.page.automatic.prompt.press(1)
        self.assertEqual(self.service.calls, [('hear_prompt', False)])
        self.assertTrue(self.page.automatic.prompt.view.isHidden())


if __name__ == '__main__':
    unittest.main()
