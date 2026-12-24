"""The shared Qt crossing, approval and readiness controls."""

import unittest
from time import monotonic
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication

from audio_page import AudioPage
from kvm_bridge_win import WindowsApplication
from core.audio_approval import ApprovalState
from core.tests.audio_page_fixture import AudioFixture, PEER, route
import pages_win
import theme
import widgets


class AutomaticAudioTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE['body']))
        cls.app.setStyleSheet(theme.stylesheet())

    def setUp(self):
        self.fixture = AudioFixture()
        self.page = AudioPage(lambda: self.fixture.settings, self.fixture.save, 'windows',
                              service=self.fixture)
        self.page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.panel = self.page.automatic
        self.addCleanup(self.page.close)

    def test_blocked_sound_can_be_fixed_with_more_closed_and_recovery_clears_the_action(self):
        self.fixture.active(sound=route('blocked', 'output_missing', 'local'))
        self.page.refresh()
        issue = self.panel.routes['sound']
        self.assertFalse(self.page.more.is_open)
        self.assertTrue(self.panel.isAncestorOf(issue))
        self.assertTrue(issue.buttons[0].isVisibleTo(self.page))
        self.fixture.active()
        self.page.refresh()
        self.assertTrue(issue.isHidden())
        self.assertTrue(self.page.preferences.isAncestorOf(self.panel.routes['sound']))
        self.assertFalse(self.page.more.is_open)

    def test_first_crossing_prompt_and_mic_default(self):
        self.assertTrue(self.panel.toggle.isChecked())
        self.assertFalse(self.panel.mic.isChecked())
        self.assertTrue(self.panel.prompt.isHidden())
        self.assertFalse(self.fixture.calls)
        self.fixture.offer = (PEER, object())
        self.page.refresh()
        self.assertEqual(self.panel.prompt.description.text(), 'Hear Studio PC here?')
        self.assertEqual([button.text() for button in self.panel.prompt.buttons], ['Turn on', 'Not now'])
        self.assertTrue(self.panel.routes['sound'].isHidden())
        self.assertEqual(self.panel.routes['mic'].description.text(), 'Your microphone stays here')
        self.assertTrue(self.panel.help.isHidden())
        self.page.resize(460, 460)
        self.page.show()
        self.app.processEvents()
        row = self.panel.prompt
        layout = row.layout()
        self.assertGreaterEqual(row.action_bar.geometry().top(), layout.contentsMargins().top())
        self.assertGreaterEqual(row.height() - row.action_bar.geometry().bottom() - 1,
                                layout.contentsMargins().bottom())
        self.assertGreater(row.action_bar.geometry().left(), row.description.geometry().right())
        for button in row.buttons:
            self.assertGreaterEqual(button.width(), button.sizeHint().width())
        self.panel.prompt.buttons[0].click()
        self.assertEqual(self.fixture.calls, [('hear_prompt', True)])
        self.assertTrue(self.panel.prompt.isHidden())
        self.assertIn('Waiting for Studio PC', self.panel.routes['sound'].description.text())

    def test_incoming_approval_and_one_fix_per_direction(self):
        self.fixture.states[PEER] = ApprovalState('incoming', request='their-request')
        self.page.refresh()
        self.assertTrue(self.panel.routes['sound'].isHidden())
        self.assertEqual(self.panel.toggle.accessibleDescription(), 'Studio PC wants to share sound with this computer. Allow or decline in Beamer.')
        self.assertEqual(self.panel.routes['mic'].description.text(), 'Your microphone stays here')
        self.panel.incoming.buttons[0].click()
        self.assertEqual(self.fixture.calls, [('respond', PEER, 'their-request', True)])
        self.assertFalse(self.panel.routes['sound'].isHidden())
        self.fixture.settings['audio_follow']['mic_enabled'] = True
        self.fixture.active(mic=route('blocked', 'virtual_mic_missing', 'remote'))
        self.page.refresh()
        sound, mic = self.panel.routes['sound'], self.panel.routes['mic']
        self.assertEqual(sound.description.text(), 'Studio PC’s sound plays here')
        self.assertTrue(sound.buttons[0].isHidden())
        self.assertEqual(mic.description.text(),
                         'Audio is blocked on Studio PC. Install a virtual microphone from Beamer’s Audio settings.')
        self.assertEqual(len(mic.buttons), 1)
        mic.buttons[0].click()
        self.assertEqual(self.fixture.calls[-1], ('show_fix', 'mic'))
        self.fixture.active(mic=route())
        self.page.refresh()
        self.assertEqual(mic.description.text(), 'Your mic reaches Studio PC')
        self.assertTrue(mic.buttons[0].isHidden())

    def test_tray_message_click_opens_audio_and_the_inline_button_approves(self):
        self.fixture.states[PEER] = ApprovalState('incoming', request='their-request')
        scroll = mock.Mock()
        owner = SimpleNamespace(stack=mock.Mock(), audio_service=self.fixture, audio_page=self.page, _closing=False,
                                _audio_notification=(PEER, 'old-request'), show_window=mock.Mock())
        owner.stack.currentWidget.return_value = scroll
        owner._open_audio_page = lambda *args: WindowsApplication._open_audio_page(owner, *args)
        owner._open_audio_portal_notice = lambda *args: WindowsApplication._open_audio_portal_notice(owner, *args)
        WindowsApplication._open_audio_notification(owner)
        owner.show_window.assert_not_called()
        owner._audio_notification = (PEER, 'their-request')
        WindowsApplication._open_audio_notification(owner)
        owner.show_window.assert_called_once_with(activation_token=None, page='audio')
        scroll.verticalScrollBar().setValue.assert_called_once_with(0)
        self.assertEqual(self.fixture.calls, [])
        self.panel.incoming.buttons[0].click()
        self.assertEqual(self.fixture.calls, [('respond', PEER, 'their-request', True)])

    def test_pending_row_countdown_and_expired_retry(self):
        self.fixture.states[PEER] = ApprovalState('incoming', request='pending', expires_at=monotonic() + 45)
        self.page.refresh()
        self.assertIs(self.panel.rows[0], self.panel.incoming)
        self.assertTrue(self.panel.incoming.property('pending'))
        self.assertEqual(self.panel.approval_title.text(), 'Waiting for your answer')
        self.assertIn('Expires in 0:45', self.panel.incoming.description.text())
        self.fixture.states[PEER] = ApprovalState('expired', request='pending')
        self.page.refresh()
        self.assertFalse(self.panel.incoming.property('pending'))
        self.assertEqual(self.panel.approval_title.text(), 'Request expired. Ask again')
        self.assertTrue(self.panel.incoming.buttons[1].isHidden())
        self.panel.incoming.buttons[0].click()
        self.assertEqual(self.fixture.calls, [('ask_again', PEER, 'pending')])

    def test_pop_up_body_opens_audio_without_answering(self):
        self.fixture.states[PEER] = ApprovalState('incoming', request='their-request')
        self.page._open_audio_page = mock.Mock()
        self.page.show_audio_prompt(self.page, inline=False)
        notice = self.page._heard_notice
        self.addCleanup(notice.close)
        self.assertIn('Allow or decline in Beamer.', notice.question.text())
        notice.question.linkActivated.emit('audio')
        self.page._open_audio_page.assert_called_once_with(peer=PEER)
        self.assertEqual(self.fixture.calls, [])

    def test_announcement_does_not_repeat_for_countdown_ticks(self):
        self.page.show()
        self.app.setActiveWindow(self.page)
        with mock.patch('automatic_audio.QAccessible.updateAccessibility') as announce:
            self.fixture.states[PEER] = ApprovalState('incoming', request='pending', expires_at=monotonic() + 45)
            self.page.refresh()
            self.assertFalse(self.panel.approval_clock.isHidden())
            self.fixture.states[PEER] = ApprovalState('incoming', request='pending', expires_at=monotonic() + 1)
            self.page.refresh()
            self.assertEqual(announce.call_count, 1)
            self.assertIn('Waiting for your answer', announce.call_args.args[0].message())
            self.fixture.states[PEER] = ApprovalState('expired', request='pending')
            self.page.refresh()
            self.assertTrue(self.panel.approval_clock.isHidden())
            self.assertEqual(announce.call_count, 2)
            self.assertIn('Request expired', announce.call_args.args[0].message())

    def test_sidebar_and_tray_follow_incoming_approval_independent_of_current_page(self):
        sidebar = widgets.Sidebar(pages_win.PAGES, lambda _key: None)
        sidebar.select('overview')
        action = QAction()
        owner = SimpleNamespace(audio_page=self.page, sidebar=sidebar, audio_request_action=action)
        button = sidebar._buttons['audio']
        self.assertIsNone(button._dot)
        self.fixture.states[PEER] = ApprovalState('incoming', request='their-request')
        WindowsApplication._refresh_audio_pending(owner)
        sidebar.set_dots({'readiness': 'amber'})
        self.assertEqual(button._dot, 'signal')
        self.assertEqual(button.accessibleDescription(), 'Waiting for your answer')
        self.assertTrue(action.isVisible())
        self.fixture.states[PEER] = ApprovalState('expired', request='their-request')
        WindowsApplication._refresh_audio_pending(owner)
        self.assertIsNone(button._dot)
        self.assertFalse(action.isVisible())

    def test_notification_declines_only_its_current_request(self):
        self.fixture.states[PEER] = ApprovalState('incoming', request='current')
        owner = SimpleNamespace(audio_service=self.fixture, audio_page=self.page, _closing=False,
                                _open_audio_page=mock.Mock())
        WindowsApplication._open_audio_portal_notice(owner, (PEER, 'stale'), 'allow', None)
        owner._open_audio_page.assert_not_called()
        WindowsApplication._open_audio_portal_notice(owner, (PEER, 'current'), 'decline', None)
        owner._open_audio_page.assert_called_once_with(None, PEER)
        self.assertEqual(self.fixture.calls, [('respond', PEER, 'current', False)])

    def test_disabled_switches_take_priority_over_a_stale_controller_route(self):
        self.fixture.active(mic=route('starting'))
        self.fixture.settings['audio_follow']['hear_controlled'] = False
        self.page.refresh()
        self.assertEqual(self.panel.routes['sound'].description.text(), 'Sound from other computers is off')
        self.assertEqual(self.panel.routes['mic'].description.text(), 'Your microphone stays here')

    def test_fix_ignores_a_route_that_changed_since_render(self):
        self.fixture.active(sound=route('blocked', 'output_missing', 'local'))
        self.page.refresh()
        self.fixture.active()
        self.panel.routes['sound'].buttons[0].click()
        self.assertFalse(self.fixture.calls)

    def test_the_controlled_computer_can_allow_its_sound_or_is_told_which_setting_to_change(self):
        self.fixture.active(role='controlled', sound=route('blocked', 'approval_required', 'local'))
        self.page.refresh()
        button = self.panel.routes['sound'].buttons[0]
        self.assertEqual(button.text(), 'Allow')
        button.click()
        self.assertEqual(self.fixture.calls, [('allow_sound', PEER)])
        self.fixture.active(role='controlled', sound=route('blocked', 'play_on_here', 'local'))
        self.page.refresh()
        self.assertTrue(self.panel.routes['sound'].buttons[0].isHidden())
        self.assertIn('set Play on to Follow keyboard and mouse'.casefold(),
                      self.panel.toggle.accessibleDescription().casefold())

    def test_the_app_offers_sound_when_it_connects_before_an_output_appears(self):
        for offered in (True, False):
            owner = SimpleNamespace(_config=None, video_service=None, _settings_port=mock.Mock(return_value=1),
                                    audio_service=SimpleNamespace(available=False, offered=offered))
            caps = WindowsApplication._identity(owner)['caps']
            self.assertEqual('audio_follow_v1' in caps, offered)
            self.assertEqual('audio_switch_v1' in caps, offered)

    def test_choose_a_device_goes_to_the_picker_it_names(self):
        self.page.show()
        self.fixture.settings['audio_follow'].update(output='gone', mic_input='gone', mic_enabled=True)
        for key, reason, field in (('sound', 'output_missing', 'output'), ('mic', 'mic_missing', 'mic_input')):
            self.fixture.active(**{'mic': route(), key: route('blocked', reason, 'local')})
            self.page.refresh()
            button = self.panel.routes[key].buttons[0]
            self.assertEqual(button.text(), 'Choose a device')
            with mock.patch.object(self.page._choices[field], 'setFocus') as focus:
                button.click()
            focus.assert_called_once_with()
            self.assertFalse(self.page.more.is_open)

    def test_show_fix_from_the_other_computer_goes_to_the_blocked_row(self):
        self.fixture.active(role='controlled', sound=route('blocked', 'worker_failed', 'local'))
        pending = [(PEER, 'sound', 'worker_failed')]
        self.fixture.take_audio_fix_highlight = lambda: pending.pop() if pending else None
        with mock.patch('automatic_audio.widgets.reveal') as reveal:
            self.page.refresh()
            self.page.refresh()
        reveal.assert_called_once_with(self.panel.routes['sound'])

    def test_expired_and_permission_needed_wording_and_prompt_logging(self):
        self.fixture.states[PEER] = ApprovalState('expired', request='exp-1')
        self.page.refresh()
        self.assertIn('didn’t answer. Try again from Audio.', self.panel.incoming.description.text())
        self.assertNotIn('declined', self.panel.incoming.description.text().casefold())

        # Deferred prompt when session is locked logs failure and does not show the panel.
        self.fixture.states[PEER] = ApprovalState('incoming', request='inc-1')
        deferred = []
        self.fixture.approvals.defer_incoming = lambda peer, req, *, reason, expire_now=False: deferred.append(
            (peer, req, reason, expire_now)) or True
        shown_calls = []
        self.fixture.approvals.mark_prompt_shown = lambda peer, req: shown_calls.append((peer, req)) or (monotonic() + 20)
        with self.assertLogs('audio_page', level='INFO') as logs:
            self.assertFalse(self.page.show_audio_prompt(self.page, inline=False,
                                                         visibility=lambda: (False, 'locked_session')))
            self.assertEqual(deferred, [(PEER, 'inc-1', 'locked_session', False)])
            self.assertEqual(shown_calls, [])
            self.assertTrue(self.page.show_audio_prompt(self.page, inline=False,
                                                        visibility=lambda: (True, '')))
            self.assertEqual(shown_calls, [(PEER, 'inc-1')])
        self.addCleanup(self.page._heard_notice.close)
        joined = '\n'.join(logs.output)
        self.assertIn('Audio approval prompt failed to show:', joined)
        self.assertIn('reason=locked_session', joined)
        self.assertIn('Audio approval prompt shown:', joined)


if __name__ == '__main__':
    unittest.main()
