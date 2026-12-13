"""Qt Audio switch and per-programme mixer tests for Windows and Linux (offscreen)."""

import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from audio_page import AudioPage
from core import audio_product, feature_flags
from core.tests.audio_page_fixture import AudioFixture, PEER, PEER_TWO
import theme


class QtReleaseAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def test_follow_stays_visible_and_dormant_routes_survive_a_device_change(self):
        service = AudioFixture(platform='windows')
        service.switch_status = Mock(side_effect=AssertionError('hidden switch queried'))
        saved = audio_product.set_app_route(service.settings['audio_follow'], 'music', play_on=PEER)
        service.settings['audio_follow'] = dict(saved, output='lost')
        page = AudioPage(lambda: service.settings, service.save, 'windows', service=service)
        self.addCleanup(page.close)
        self.assertIsNone(page.switch_panel)
        self.assertIsNone(page.local_row)
        self.assertFalse(page.automatic.isHidden())
        self.assertTrue(page.automatic.toggle.isVisibleTo(page))
        self.assertTrue(page.automatic.mic.isVisibleTo(page))
        self.assertTrue(page.output.isVisibleTo(page))
        self.assertFalse(page.more.is_open)
        self.assertIn('Saved output unavailable', page.output_row.description.text())
        page.set_mixer_open(True)
        page.set_app_route('music', muted=True)
        page.reset_app_route('music')
        page.set_local_route(PEER)
        self.assertFalse(page.is_mixer_open)
        self.assertFalse(service.calls)
        page.open_more()
        page._change(output='phones')
        self.assertEqual(service.settings['audio_follow'], dict(saved, output='phones'))
        self.assertTrue(page.output_row.description.isHidden())
        service.switch_status.assert_not_called()

    @patch.object(feature_flags, 'AUDIO_SWITCH_ENABLED', True)
    def test_switch_alone_does_not_create_mixer_controls(self):
        service = AudioFixture(platform='windows')
        page = AudioPage(lambda: service.settings, service.save, 'windows', service=service)
        self.addCleanup(page.close)
        self.assertIsNone(page.local_row.mixer_button)
        self.assertIsNone(page.local_row.mixer_well)
        self.assertFalse(page._programme_rows)
        page.set_mixer_open(True)
        self.assertFalse(page.is_mixer_open)


class QtAudioMixerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE['body']))
        cls.app.setStyleSheet(theme.stylesheet())

    def setUp(self):
        self.enterContext(patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=True))

    def make_page(self, platform='windows'):
        fixture = AudioFixture(platform=platform)
        fixture.settings['name'] = 'Gaming PC' if platform == 'windows' else 'Studio Linux'
        fixture.settings['peers'].append(
            dict(id=PEER_TWO, name='MacBook Pro', platform='macos', in_use=True)
        )
        fixture.devices['sources'] = [
            dict(id=f'{platform}:music', name='Music'),
            dict(id=f'{platform}:browser', name='Browser'),
        ]
        fixture.settings['audio_follow'] = audio_product.set_app_route(
            fixture.settings['audio_follow'], f'{platform}:saved', name='Old Synth', play_on=PEER, volume=45
        )
        open_computers = Mock()
        open_url = Mock()
        page = AudioPage(
            lambda: fixture.settings, fixture.save, platform,
            service=fixture, open_computers=open_computers, open_url=open_url,
        )
        page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        page.resize(900, 720)
        page.show()
        self.app.processEvents()
        self.addCleanup(page.close)
        return page, fixture, open_computers

    def test_default_view_and_platform_capability_notes(self):
        for platform in ('windows', 'linux'):
            with self.subTest(platform=platform):
                page, fixture, _ = self.make_page(platform)
                self.assertFalse(page.is_mixer_open)
                self.assertTrue(page.local_row.mixer_well.isHidden())
                self.assertEqual(page.local_row.play_on_combo.currentText(), 'This computer')
                self.assertEqual(set(page._peer_rows), {PEER, PEER_TWO})
                self.assertEqual(page._peer_rows[PEER].play_on_combo.currentText(), 'Follow keyboard and mouse')
                self.assertTrue(page.automatic.isHidden())
                page.set_mixer_open(True)
                self.app.processEvents()
                self.assertFalse(page.local_row.mixer_well.isHidden())
                self.assertIn('other', page._programme_rows)
                self.assertIn(f'{platform}:music', page._programme_rows)
                self.assertIn(f'{platform}:saved', page._programme_rows)
                self.assertEqual(page._programme_rows[f'{platform}:saved'].status_label.text(),
                                 'Waiting for app to open')

    def test_switching_routes_sliders_mutes_and_resets_persist(self):
        page, fixture, _ = self.make_page('windows')
        page.set_local_route(PEER_TWO)
        page.set_local_mix(volume=72, muted=False)
        self.assertEqual(fixture.settings['audio_follow']['local_route'], PEER_TWO)
        self.assertEqual(fixture.settings['audio_follow']['local_volume'], 72)
        self.assertEqual(page.local_row.play_on_combo.currentText(), 'MacBook Pro')
        self.assertEqual(page.local_row.volume_label.text(), '72%')

        # Duplex: also hear MacBook Pro on this computer at 65%
        page.set_peer_route(PEER_TWO, play_on=audio_product.ROUTE_LOCAL, volume=65, muted=True)
        peer_cfg = fixture.settings['audio_follow']['peer_routes'][PEER_TWO]
        self.assertEqual(peer_cfg, dict(play_on=audio_product.ROUTE_LOCAL, volume=65, muted=True))
        row = page._peer_rows[PEER_TWO]
        self.assertEqual(row.play_on_combo.currentText(), 'This computer')
        self.assertEqual(row.volume_label.text(), '65%')
        self.assertEqual(row.mute_button.text(), 'Muted')

        # Expand mixer, override Music, then reset both Music and saved inactive app
        page.set_mixer_open(True)
        self.app.processEvents()
        page.set_app_route('windows:music', name='Music', play_on=PEER, volume=50)
        self.assertEqual(page._programme_rows['windows:music'].dest_combo.currentText(), 'Studio PC')
        self.assertEqual(page._programme_rows['windows:music'].volume_label.text(), '50%')
        self.assertFalse(page._programme_rows['windows:music'].reset_button.isHidden())
        page.reset_app_route('windows:music')
        page.reset_app_route('windows:saved')
        self.assertNotIn('windows:music', fixture.settings['audio_follow']['app_routes'])
        self.assertNotIn('windows:saved', fixture.settings['audio_follow']['app_routes'])
        self.assertNotIn('windows:saved', page._programme_rows)

    def test_unpaired_empty_state_opens_computers(self):
        page, fixture, open_computers = self.make_page('linux')
        fixture.settings['peers'] = []
        page.refresh()
        self.app.processEvents()
        self.assertFalse(page._empty_peers.isHidden())
        page._empty_peers.buttons[0].click()
        open_computers.assert_called_once()


if __name__ == '__main__':
    unittest.main()
