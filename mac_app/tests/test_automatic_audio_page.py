"""AppKit audio status and consent callbacks without a running audio backend."""

import unittest
from time import monotonic
from unittest.mock import Mock

import AppKit

from audio_page import AudioPage
from core.audio_approval import ApprovalState
from core.tests.audio_page_fixture import AudioFixture, PEER, route


class AutomaticAudioPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.service = AudioFixture()
        self.open_url = Mock()
        self.page = AudioPage(lambda: self.service.settings, self.service.save,
                              service=self.service, open_url=self.open_url)
        self.panel = self.page.automatic

    def test_blocked_sound_can_be_fixed_with_more_closed_and_recovery_clears_the_action(self):
        self.service.active(sound=route('blocked', 'output_missing', 'local'))
        self.page.refresh()
        issue = self.panel.routes['sound']
        self.assertFalse(self.page.more.is_open)
        self.assertIn(issue, self.panel.rows)
        self.assertFalse(self.panel.view.isHidden())
        self.assertFalse(issue.buttons[0].view.isHidden())
        self.service.active()
        self.page.refresh()
        self.assertTrue(issue.view.isHidden())
        self.assertIn(self.panel.routes['sound'], self.page.preferences.rows)
        self.assertFalse(self.page.more.is_open)

    def test_turn_on_and_incoming_approval_are_explicit(self):
        self.service.offer = (PEER, object())
        self.page.refresh()
        self.assertTrue(self.panel.routes['sound'].view.isHidden())
        self.assertEqual(self.panel.prompt.description.text, 'Hear Studio PC here?')
        self.assertEqual(self.panel.routes['mic'].description.text, 'Your microphone stays here')
        for button in self.panel.prompt.buttons:
            self.assertTrue(button.view.cell().usesSingleLineMode())
            self.assertGreaterEqual(button.view.intrinsicContentSize().width, button.single_line_width())
        self.panel.prompt.press(0)
        self.assertEqual(self.service.calls, [('hear_prompt', True)])
        self.service.states[PEER] = ApprovalState('incoming', request='their-request')
        self.page.refresh()
        self.panel.incoming.press(0)
        self.assertEqual(self.service.calls[-1], ('respond', PEER, 'their-request', True))

    def test_pending_row_countdown_and_expired_retry(self):
        self.service.states[PEER] = ApprovalState('incoming', request='pending', expires_at=monotonic() + 45)
        self.page.refresh()
        self.assertIs(self.panel.rows[0], self.panel.incoming)
        self.assertEqual(self.panel.approval_title.text, 'Waiting for your answer')
        self.assertEqual(self.panel.approval_title.ink, 'signal')
        self.assertIn('Expires in 0:45', self.panel.incoming.description.text)
        self.service.states[PEER] = ApprovalState('expired', request='pending')
        self.page.refresh()
        self.assertEqual(self.panel.approval_title.text, 'Request expired. Ask again')
        self.assertTrue(self.panel.incoming.buttons[1].view.isHidden())
        self.panel.incoming.press(0)
        self.assertEqual(self.service.calls, [('ask_again', PEER, 'pending')])

    def test_live_sound_and_one_microphone_repair(self):
        self.service.settings['audio_follow']['mic_enabled'] = True
        self.service.active(mic=route('blocked', 'virtual_mic_missing', 'remote'))
        self.page.refresh()
        sound, mic = self.panel.routes['sound'], self.panel.routes['mic']
        self.assertEqual(sound.description.text, 'Studio PC’s sound plays here')
        self.assertEqual(mic.description.text,
                         'Audio is blocked on Studio PC. Install a virtual microphone from Beamer’s Audio settings.')
        self.assertEqual(len(mic.buttons), 1)
        mic.press(0)
        self.assertEqual(self.service.calls[-1], ('show_fix', 'mic'))
        self.service.active(mic=route())
        self.page.refresh()
        self.assertEqual(mic.description.text, 'Your mic reaches Studio PC')
        self.assertTrue(mic.buttons[0].view.isHidden())

    def test_local_fix_uses_current_visit_and_opens_only_one_target(self):
        self.service.fix['sound'] = dict(action='open_url', label='Open sound settings',
                                         message='Connect speakers or headphones.',
                                         url='x-apple.systempreferences:com.apple.Sound-Settings.extension')
        self.service.active(sound=route('blocked', 'output_missing', 'local'))
        self.page.refresh()
        row = self.panel.routes['sound']
        row.press(0)
        self.open_url.assert_called_once_with(self.service.fix['sound']['url'])
        self.service.active()
        row.press(0)
        self.open_url.assert_called_once()

    def test_share_microphone_toggle_surfaces_on_demand_permission_prompt_and_settings_fallback(self):
        self.service.mic_setup_fix = dict(
            action='open_url', label='Open microphone settings',
            message='Allow Beamer to use your microphone.',
            url='x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Microphone')
        # Off: never shows the microphone permission prompt.
        self.service.settings['audio_follow']['mic_enabled'] = False
        self.page.refresh()
        self.assertTrue(self.panel.mic_setup.view.isHidden())

        # Turned on: shows the one-line prompt with its action.
        self.service.settings['audio_follow']['mic_enabled'] = True
        self.page.refresh()
        self.assertFalse(self.panel.mic_setup.view.isHidden())
        self.assertEqual(self.panel.mic_setup.description.text, 'Allow Beamer to use your microphone.')
        self.assertEqual(self.panel.mic_setup.buttons[0].title, 'Open microphone settings')
        self.panel.mic_setup.press(0)
        self.open_url.assert_called_once_with(self.service.mic_setup_fix['url'])


if __name__ == '__main__':
    unittest.main()
