import unittest

from core import protocol
from core.tests.audio_page_fixture import AudioFixture, route
from core.tray_audio import apply_audio_action, audio_menu
from core.tray_menu import DesktopPresence, desktop_labels


STUDIO, MEDIA, WORKSHOP, OFFICE, DISPLAY, PHONE, OWN = (
    protocol.id_text(bytes((index,)) * 16) for index in range(1, 8))


def peer(ident, name, **changes):
    return dict(id=ident, name=name, host='203.0.113.255', port=24822) | changes


class TrayMenuTests(unittest.TestCase):
    def setUp(self):
        self.service = AudioFixture()
        self.settings = dict(machine_id=OWN, peers=[peer(STUDIO, 'Studio PC'), peer(MEDIA, 'Media PC'),
                             peer(WORKSHOP, 'Workshop PC'), peer(PHONE, 'Phone', port=0), peer(OWN, 'Local')],
                             audio_follow=dict(destination=STUDIO, output='usb', capture_app='example',
                                               capture_consent=False, sources=[MEDIA]))
        self.online = [protocol.read_id(STUDIO), STUDIO, MEDIA, WORKSHOP, PHONE]

    def model(self):
        return audio_menu(self.settings, self.service, self.online)

    def save(self, raw):
        self.settings['audio_follow'] = raw

    def act(self, action, value):
        return apply_audio_action(self.settings, self.service, self.online, action, value, self.save)

    def test_connection_names_count_authenticated_desktops_and_debounce(self):
        present = DesktopPresence()
        self.assertEqual(present.refresh({}, self.online, now=2), 'No computers paired')
        names = desktop_labels(self.settings)
        self.assertEqual(list(names), [STUDIO, MEDIA, WORKSHOP])
        self.assertEqual(present.refresh(names, [], now=3), 'Connecting…')
        self.assertEqual(present.refresh(names, [], now=3 + present.grace), 'No computers connected')
        self.assertEqual(present.refresh(names, self.online, now=8), '3 of 3 computers connected')
        self.assertEqual(present.refresh(names, [MEDIA, PHONE], now=8.5), '1 of 3 computers connected')
        self.assertEqual(present.refresh(names, [PHONE], now=9), 'Connecting…')
        self.assertEqual(present.refresh({STUDIO: names[STUDIO]}, [STUDIO], now=10), 'Studio PC connected')
        self.assertEqual(present.refresh({STUDIO: names[STUDIO]}, [], now=11), 'Connecting…')
        self.assertEqual(present.refresh({STUDIO: names[STUDIO]}, [], now=14), 'Studio PC is offline')

    def test_five_peers_and_duplicate_labels_never_expose_addresses(self):
        self.settings['peers'] = [peer(STUDIO, 'Desk'), peer(MEDIA, 'desk'), peer(WORKSHOP, 'Desk (1)'),
                                  peer(OFFICE, 'Office'), peer(DISPLAY, 'Display')]
        names = desktop_labels(self.settings)
        self.assertEqual(list(names.values()), ['Desk (2)', 'desk (3)', 'Desk (1)', 'Office', 'Display'])
        self.assertEqual(DesktopPresence().refresh(names, self.online), '3 of 5 computers connected')

    def test_privacy_uses_neutral_names_in_the_tray_and_audio_routes(self):
        self.settings['hide_addresses'] = True
        names = desktop_labels(self.settings)
        self.assertEqual(list(names.values()), ['Computer 2', 'Computer 3', 'Computer 4'])
        self.service.active()
        self.assertEqual(self.model()[0], 'Computer 2’s sound plays here')

    def test_audio_status_and_one_switch_preserve_other_preferences(self):
        status, (toggle,) = self.model()
        self.assertIn('Take control', status)
        self.assertEqual(toggle.title, 'Hear the computer you control')
        self.assertTrue(toggle.checked)
        self.assertTrue(self.act('hear_controlled', False))
        self.assertFalse(self.act('hear_controlled', False))
        self.assertFalse(self.act('destination', MEDIA))
        self.assertEqual(self.model()[0], 'Sound from other computers is off')
        raw = self.settings['audio_follow']
        self.assertFalse(raw['capture_consent'])
        self.assertFalse(raw['hear_controlled'])
        self.assertEqual(raw['capture_app'], 'example')
        self.assertEqual(raw['output'], 'usb')

    def test_tray_uses_the_current_sound_state(self):
        self.service.active(sound=route('blocked', 'output_missing', 'local'))
        self.assertEqual(self.model()[0], 'Your saved output is unavailable. Choose another Output device.')
        self.service.active()
        self.assertEqual(self.model()[0], 'Studio PC’s sound plays here')

    def test_tray_shows_mic_only_audio_follow_prompt_when_hearing_is_off(self):
        self.settings['audio_follow'].update(hear_controlled=False, mic_enabled=True)
        self.service.offer = (STUDIO, 'visit-1')
        status, (toggle,) = self.model()
        self.assertEqual(status, 'Share your microphone with Studio PC when you take control?')
        self.assertFalse(toggle.checked)

    def test_tray_offers_resume_for_paused_per_computer_routes(self):
        self.service.switch_model['paused'] = True
        # No per-computer route configured yet -> no Resume row.
        status, rows = self.model()
        self.assertEqual([row.action for row in rows], ['hear_controlled'])
        self.assertFalse(self.act('resume', None))
        self.assertEqual(self.service.calls, [])

        # Permanent send route paused -> Resume audio shown and dispatches service.resume().
        self.settings['audio_follow'] = dict(hear_controlled=True, local_route=STUDIO)
        status, rows = self.model()
        self.assertEqual(status, 'Audio is paused')
        self.assertEqual([(row.action, row.title) for row in rows],
                         [('resume', 'Resume audio'), ('hear_controlled', 'Hear the computer you control')])
        self.assertIsNone(rows[0].checked)
        self.assertTrue(self.act('resume', None))
        self.assertEqual(self.service.calls, [('resume',)])
        self.assertFalse(self.act('resume', True))

        # Permanent receive route paused with hear_controlled off -> Resume audio still offered.
        self.service.calls.clear()
        self.settings['audio_follow'] = dict(
            hear_controlled=False,
            local_route='local',
            peer_routes={STUDIO: dict(play_on='local', volume=100, muted=False)},
        )
        status, rows = self.model()
        self.assertEqual(status, 'Audio is paused')
        self.assertEqual([row.action for row in rows], ['resume', 'hear_controlled'])
        self.assertTrue(self.act('resume', None))
        self.assertEqual(self.service.calls, [('resume',)])

        # Muted per-computer receive route -> no Resume row.
        self.settings['audio_follow']['peer_routes'][STUDIO]['muted'] = True
        _, rows = self.model()
        self.assertEqual([row.action for row in rows], ['hear_controlled'])

        # Unpaused -> no Resume row.
        self.settings['audio_follow']['peer_routes'][STUDIO]['muted'] = False
        self.service.switch_model['paused'] = False
        _, rows = self.model()
        self.assertEqual([row.action for row in rows], ['hear_controlled'])

    def test_tray_offers_resume_for_paused_follow_visit(self):
        self.service.active(sound=route('paused', 'paused', 'local'))
        status, rows = self.model()
        self.assertEqual(status, 'Audio is paused')
        self.assertEqual([row.action for row in rows], ['resume', 'hear_controlled'])
        self.assertTrue(self.act('resume', None))
        self.assertEqual(self.service.calls, [('resume',)])
