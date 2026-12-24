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

    def test_the_controlled_computer_can_allow_its_sound_or_is_told_which_setting_to_change(self):
        self.service.active(role='controlled', sound=route('blocked', 'approval_required', 'local'))
        self.page.refresh()
        self.panel.routes['sound'].press(0)
        self.assertEqual(self.service.calls, [('allow_sound', PEER)])
        self.service.active(role='controlled', sound=route('blocked', 'play_on_here', 'local'))
        self.page.refresh()
        self.assertTrue(self.panel.routes['sound'].buttons[0].view.isHidden())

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


class HearPromptInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def _mouse_event(self, window, view, kind):
        point = view.convertPoint_toView_(
            (view.bounds().size.width / 2.0, view.bounds().size.height / 2.0), None)
        return AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
            kind, point, 0, 0.0, window.windowNumber(), None, 1, 1, 1.0)

    def _click_button_in_panel(self, panel, button):
        """Exercise the real mouseDown_ path on a plain NSPanel without blocking in AppKit tracking."""
        down = self._mouse_event(panel, button.view, AppKit.NSEventTypeLeftMouseDown)
        # Post matching mouseUp so NSButton's internal tracking loop completes immediately
        # and fires the target/action just like a real user click.
        up = self._mouse_event(panel, button.view, AppKit.NSEventTypeLeftMouseUp)
        AppKit.NSApplication.sharedApplication().postEvent_atStart_(up, True)
        button.view.mouseDown_(down)

    def test_hear_prompt_offer_buttons_click_through_nspanel_and_hide(self):
        from automatic_audio import HearPrompt
        from core import protocol
        from core.audio_product import CAPABILITY
        from core.audio_service import Attachment, AudioService
        from core.tests.test_audio_security import A, B, TOKEN, pair

        peer_id = protocol.id_text(B)
        for button_index, expect_request in ((0, True), (1, False)):
            with self.subTest(button_index=button_index):
                session, _ = pair(TOKEN)
                session.bind_media_peer(A, B)
                posted = []
                service = AudioService(platform='macos')
                self.addCleanup(service.close)
                service.raw = {'hear_controlled': True, 'mic_enabled': False}
                self.assertTrue(service.approvals.attach('link-1', session, lambda msg: posted.append(msg) or True))
                service.links['link-1'] = Attachment(
                    session, peer_id, '192.0.2.10', lambda msg: posted.append(msg) or True,
                    peer_caps=frozenset((CAPABILITY, protocol.AUDIO_APPROVAL_CAPABILITY)),
                )
                self.assertTrue(service.confirm_control('link-1', session, 1, role='controller'))
                offer = service.hear_prompt()
                self.assertIsNotNone(offer)

                prompt = HearPrompt()
                self.addCleanup(prompt.hide)
                prompt.show('Hear Studio PC here?', ('Turn on', 'Not now'),
                            lambda *, allow: service.respond_to_hear_prompt(offer, allow=allow))
                self.assertFalse(hasattr(prompt.panel, 'keyboard_navigation'))

                self._click_button_in_panel(prompt.panel, prompt.buttons[button_index])
                self.assertFalse(prompt.panel.isVisible())
                self.assertIsNone(prompt.decision)
                if expect_request:
                    self.assertTrue(any(
                        m['type'] == 'audio_approval_request' and m['destination'] == peer_id for m in posted))
                else:
                    self.assertEqual(service.approvals.snapshot(peer_id).state, 'dismissed')

    def test_hear_prompt_incoming_buttons_reply_to_pc_and_hide(self):
        from functools import partial
        from automatic_audio import HearPrompt
        from core import protocol
        from core.audio_service import AudioService
        from core.tests.test_audio_security import A, B, TOKEN, pair

        own_id = protocol.id_text(A)
        peer_id = protocol.id_text(B)
        for allow, expected_type, button_index in (
            (True, 'audio_approval_accept', 0),
            (False, 'audio_approval_decline', 1),
        ):
            with self.subTest(allow=allow):
                request_id = protocol.id_text(bytes(range(65, 81)))
                session, _ = pair(TOKEN)
                session.bind_media_peer(A, B)
                posted = []
                service = AudioService(platform='macos')
                self.addCleanup(service.close)
                self.assertTrue(service.approvals.attach('link-1', session, lambda msg: posted.append(msg) or True))
                self.assertTrue(service.approvals.handle('link-1', {
                    'type': 'audio_approval_request', 'version': 1,
                    'scope': protocol.AUDIO_APPROVAL_SCOPE,
                    'source': peer_id, 'destination': own_id, 'request': request_id,
                }))

                prompt = HearPrompt()
                self.addCleanup(prompt.hide)
                opened = []
                prompt.show('Studio PC wants to hear this Mac', ('Allow', 'Decline'),
                            partial(service.respond_to_audio_approval, peer_id, request_id),
                            open_audio=lambda: opened.append(True) or True)

                self._click_button_in_panel(prompt.panel, prompt.buttons[button_index])
                self.assertFalse(prompt.panel.isVisible())
                self.assertIsNone(prompt.decision)
                self.assertTrue(any(
                    m['type'] == expected_type and m['destination'] == peer_id and m['request'] == request_id
                    for m in posted
                ))

    def test_hear_prompt_hides_when_stale_decision_returns_false(self):
        from automatic_audio import HearPrompt

        prompt = HearPrompt()
        self.addCleanup(prompt.hide)
        calls = []
        prompt.show('Hear Studio PC here?', ('Turn on', 'Not now'),
                    lambda *, allow: calls.append(allow) or False)
        self._click_button_in_panel(prompt.panel, prompt.buttons[1])
        self.assertEqual(calls, [False])
        self.assertFalse(prompt.panel.isVisible())
        self.assertIsNone(prompt.decision)

    def test_pressable_in_plain_nspanel_handles_mouse_and_navigation_keys(self):
        import widgets

        panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (200, 80)),
            AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskNonactivatingPanel,
            AppKit.NSBackingStoreBuffered, False)
        self.addCleanup(panel.close)
        pressed = []
        control = widgets.Pressable.alloc().initWithFrame_(((0, 0), (120, 32)))
        control.callback = lambda: pressed.append(True)
        panel.contentView().addSubview_(control)
        down = self._mouse_event(panel, control, AppKit.NSEventTypeLeftMouseDown)
        up = self._mouse_event(panel, control, AppKit.NSEventTypeLeftMouseUp)
        control.mouseDown_(down)
        control.mouseUp_(up)
        self.assertEqual(pressed, [True])

    def test_audio_page_expired_and_stale_mac_permission_guidance(self):
        from types import SimpleNamespace
        from automatic_audio import AutomaticAudio
        from core.audio_approval import ApprovalState
        from core.tests.audio_page_fixture import PEER, AudioFixture

        fixture = AudioFixture()
        stale = [False]
        opened = []

        def sound_setup():
            if stale[0]:
                return dict(
                    action='open_url',
                    label='Open Screen & System Audio Recording',
                    message='macOS is holding an old permission for Beamer. Remove Beamer from Screen & System Audio Recording with the minus button, then add it again.',
                    url='x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_AudioCapture',
                    details='',
                    stale=True,
                )
            return dict(
                action='request_permission',
                label='Allow system audio',
                message='Allow system audio recording.',
                url='',
                details='',
            )

        fixture.sound_capture_setup = sound_setup
        fixture.report_sound_permission_already_on = lambda: stale.__setitem__(0, True) or True
        page = SimpleNamespace(error='', set_error=lambda text: setattr(page, 'error', text),
                               refresh=lambda: panel.refresh(fixture.settings),
                               open_more=lambda: None, _change=lambda **_: None,
                               set_hearing=lambda _: None, _resume=lambda: None)
        panel = AutomaticAudio(page, fixture, lambda: None, opened.append)

        # Unanswered request shows plain "didn’t answer" copy rather than "declined".
        fixture.states[PEER] = ApprovalState('expired', request='req-1')
        panel.refresh(fixture.settings)
        self.assertIn('didn’t answer. Try again from Audio.', panel.incoming.description.text)
        self.assertNotIn('declined', panel.incoming.description.text.casefold())

        # Stale permission flow: user clicks "Already on in System Settings", then opens the pane.
        fixture.states.clear()
        panel.refresh(fixture.settings)
        self.assertEqual(panel.sound_setup.buttons[0].title, 'Allow system audio')
        self.assertEqual(panel.sound_setup.buttons[1].title, 'Already on in System Settings')
        panel.sound_setup.press(1)
        self.assertIn('minus button', panel.sound_setup.description.text)
        self.assertEqual(panel.sound_setup.buttons[0].title, 'Open Screen & System Audio Recording')
        self.assertTrue(panel.sound_setup.buttons[1].view.isHidden())
        panel.sound_setup.press(0)
        self.assertEqual(opened, ['x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_AudioCapture'])


if __name__ == '__main__':
    unittest.main()
