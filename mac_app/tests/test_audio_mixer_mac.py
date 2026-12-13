"""Mac AppKit Audio switch and per-programme mixer tests (unordered window, synthetic fixture)."""

import unittest
from unittest.mock import Mock, patch

import AppKit

from audio_page import AudioPage
from core import audio_product, feature_flags
from core.tests.audio_page_fixture import AudioFixture, PEER, PEER_TWO


class MacReleaseAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def test_follow_stays_visible_and_dormant_routes_survive_a_device_change(self):
        service = AudioFixture(platform='macos')
        service.switch_status = Mock(side_effect=AssertionError('hidden switch queried'))
        saved = audio_product.set_app_route(service.settings['audio_follow'], 'music', play_on=PEER)
        service.settings['audio_follow'] = dict(saved, output='lost')
        page = AudioPage(lambda: service.settings, service.save, service=service)
        self.assertIsNone(page.switch_panel)
        self.assertIsNone(page.local_row)
        self.assertFalse(page.automatic.view.isHidden())
        self.assertFalse(page.automatic.toggle.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(page.automatic.mic.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(page.output.isHiddenOrHasHiddenAncestor())
        self.assertFalse(page.more.is_open)
        self.assertIn('Saved output unavailable', page.output_row.description.text)
        page.set_mixer_open(True)
        page.set_app_route('music', muted=True)
        page.reset_app_route('music')
        page.set_local_route(PEER)
        self.assertFalse(page.is_mixer_open)
        self.assertFalse(service.calls)
        page.open_more()
        page._change(output='phones')
        self.assertEqual(service.settings['audio_follow'], dict(saved, output='phones'))
        self.assertTrue(page.output_row.description.view.isHidden())
        service.switch_status.assert_not_called()

    @patch.object(feature_flags, 'AUDIO_SWITCH_ENABLED', True)
    def test_switch_alone_does_not_create_mixer_controls(self):
        service = AudioFixture(platform='macos')
        page = AudioPage(lambda: service.settings, service.save, service=service)
        self.assertIsNone(page.local_row.mixer_button)
        self.assertIsNone(page.local_row.mixer_well)
        self.assertFalse(page._programme_rows)
        page.set_mixer_open(True)
        self.assertFalse(page.is_mixer_open)


class MacAudioMixerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.enterContext(patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=True))
        self.service = AudioFixture(platform='macos')
        self.service.settings['peers'].append(
            dict(id=PEER_TWO, name='Studio Linux', platform='linux', in_use=True)
        )
        self.service.devices['sources'] = [
            dict(id='macos:music', name='Music'),
            dict(id='macos:browser', name='Browser'),
        ]
        self.service.settings['audio_follow'] = audio_product.set_app_route(
            self.service.settings['audio_follow'], 'macos:saved', name='Old Synth', play_on=PEER, volume=45
        )
        self.open_computers = Mock()
        self.open_url = Mock()
        self.page = AudioPage(
            lambda: self.service.settings, self.service.save,
            service=self.service, open_computers=self.open_computers, open_url=self.open_url,
        )

    def test_default_view_shows_audio_switch_output_and_mic_without_blackhole_requirement(self):
        self.assertFalse(self.page.is_mixer_open)
        self.assertTrue(self.page.local_row.mixer_well.view.isHidden())
        self.assertEqual(self.page.local_row.name_label.text, 'MacBook Pro')
        self.assertEqual(self.page.local_row.play_on_popup.titleOfSelectedItem(), 'This computer')
        self.assertEqual(set(self.page._peer_rows), {PEER, PEER_TWO})
        self.assertEqual(self.page._peer_rows[PEER].name_label.text, 'Studio PC')
        self.assertEqual(self.page._peer_rows[PEER].play_on_popup.titleOfSelectedItem(), 'Follow keyboard and mouse')
        self.assertIn('No extra driver needed', self.page.output_row.description.text)
        # Top urgent banner stays hidden when no approval/prompt/error is active.
        self.assertTrue(self.page.automatic.view.isHidden())

    def test_switching_routes_and_computer_mixer_controls_persist(self):
        # Route This computer permanently to Studio PC and adjust volume & mute.
        self.page.set_local_route(PEER)
        self.page.set_local_mix(volume=75, muted=False)
        self.assertEqual(self.service.settings['audio_follow']['local_route'], PEER)
        self.assertEqual(self.service.settings['audio_follow']['local_volume'], 75)
        self.assertEqual(self.page.local_row.play_on_popup.titleOfSelectedItem(), 'Studio PC')
        self.assertEqual(self.page.local_row.volume_label.text, '75%')

        # Route Studio PC permanently to This computer (duplex!) and adjust its volume/mute.
        self.page.set_peer_route(PEER, play_on=audio_product.ROUTE_LOCAL, volume=60, muted=True)
        peer_cfg = self.service.settings['audio_follow']['peer_routes'][PEER]
        self.assertEqual(peer_cfg, dict(play_on=audio_product.ROUTE_LOCAL, volume=60, muted=True))
        row = self.page._peer_rows[PEER]
        self.assertEqual(row.play_on_popup.titleOfSelectedItem(), 'This computer')
        self.assertEqual(row.volume_label.text, '60%')
        self.assertEqual(row.mute_button.view.title(), 'Muted')

    def test_app_mixer_expands_routes_programmes_and_resets_overrides(self):
        self.page.set_mixer_open(True)
        self.assertTrue(self.page.is_mixer_open)
        self.assertFalse(self.page.local_row.mixer_well.view.isHidden())
        self.assertIn('other', self.page._programme_rows)
        self.assertIn('macos:music', self.page._programme_rows)
        self.assertIn('macos:browser', self.page._programme_rows)
        self.assertIn('macos:saved', self.page._programme_rows)
        # Saved inactive app shows as Waiting with Reset visible.
        saved_row = self.page._programme_rows['macos:saved']
        self.assertEqual(saved_row.status_label.text, 'Waiting for app to open')
        self.assertFalse(saved_row.reset_button.view.isHidden())

        # Override Music to play on Studio Linux at 55%.
        self.page.set_app_route('macos:music', name='Music', play_on=PEER_TWO, volume=55)
        music_row = self.page._programme_rows['macos:music']
        self.assertEqual(music_row.dest_popup.titleOfSelectedItem(), 'Studio Linux')
        self.assertEqual(music_row.volume_label.text, '55%')
        self.assertFalse(music_row.reset_button.view.isHidden())

        # Resetting Music and saved app clears overrides cleanly.
        self.page.reset_app_route('macos:music')
        self.page.reset_app_route('macos:saved')
        self.assertNotIn('macos:music', self.service.settings['audio_follow']['app_routes'])
        self.assertNotIn('macos:saved', self.service.settings['audio_follow']['app_routes'])
        self.assertNotIn('macos:saved', self.page._programme_rows)

    def test_unpaired_state_offers_open_computers_action(self):
        self.service.settings['peers'] = []
        self.page.refresh()
        self.assertFalse(self.page._empty_peers.view.isHidden())
        self.page._empty_peers.press(0)
        self.open_computers.assert_called_once()


if __name__ == '__main__':
    unittest.main()
