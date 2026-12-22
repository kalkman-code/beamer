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

    @patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=False, AUDIO_MIXER_ENABLED=False)
    def test_follow_stays_visible_and_dormant_routes_survive_a_device_change(self):
        service = AudioFixture(platform='macos')
        service.switch_status = Mock(side_effect=AssertionError('hidden switch queried'))
        saved = audio_product.set_app_route(service.settings['audio_follow'], 'music', play_on=PEER)
        service.settings['audio_follow'] = dict(saved, output='lost')
        page = AudioPage(lambda: service.settings, service.save, service=service)
        self.assertIsNone(page.switch_panel)
        self.assertIsNone(page.local_row)
        self.assertIsNone(page.master_slider)
        self.assertIsNone(page.limit_slider)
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

    @patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=False)
    def test_switch_alone_does_not_create_mixer_controls(self):
        service = AudioFixture(platform='macos')
        page = AudioPage(lambda: service.settings, service.save, service=service)
        self.assertIsNone(page.local_row.mixer_button)
        self.assertIsNone(page.local_row.mixer_well)
        self.assertIsNone(page.local_row.local_mute_button)
        self.assertIsNone(page._peer_rows[PEER].solo_button)
        self.assertIsNone(page.master_mute_button)
        self.assertIsNone(page.limit_slider)
        self.assertEqual(page.local_row.mute_button.view.title(), 'Mute')
        self.assertFalse(page.set_local_mix(mute_shared_here=True))
        self.assertFalse(page.set_output_mix(volume=60, muted=True))
        self.assertFalse(service.calls)
        self.assertFalse(page._programme_rows)
        page.set_mixer_open(True)
        self.assertFalse(page.is_mixer_open)


class MacAudioMixerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()

    def setUp(self):
        self.assertTrue(feature_flags.AUDIO_SWITCH_ENABLED)
        self.assertTrue(feature_flags.AUDIO_MIXER_ENABLED)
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

    def activate(self, control, value=None):
        self.assertTrue(control.isEnabled())
        if value is not None:
            control.setDoubleValue_(value)
        self.assertTrue(control.sendAction_to_(control.action(), control.target()))

    def test_meters_refresh_while_visible_without_touching_devices_or_settings(self):
        page, service = self.page, self.service
        service.mixer_levels = Mock(return_value=service.switch_model)
        with patch.object(page, '_meters_visible', return_value=True):
            page.refresh()
            self.assertIsNone(page._meter_timer)
            service.switch_model.update(active_send_peers=[PEER], active_receive_peers=[PEER])
            page.refresh()
            timer = page._meter_timer
            self.assertTrue(timer.isValid())
            self.addCleanup(timer.invalidate)
            service.switch_model.update(local_level=.75, master_level=.36, peer_levels={PEER: .42})
            with patch.object(service, 'snapshot', wraps=service.snapshot) as snapshot:
                timer.fire()
                service.mixer_levels.assert_called_once_with(include_programmes=False)
                self.assertEqual(page.local_row.meter.level, .75)
                self.assertEqual(page.master_meter.level, .36)
                self.assertEqual(page._peer_rows[PEER].meter.level, .42)
                service.mixer_levels.return_value = None
                timer.fire()
                self.assertEqual(page.master_meter.level, .36)
                snapshot.assert_not_called()
            page.set_mixer_open(True)
            service.mixer_levels.return_value = service.switch_model
            service.switch_model['programme_levels'] = {'macos:music': .52}
            timer.fire()
            service.mixer_levels.assert_called_with(include_programmes=True)
            self.assertEqual(page._programme_rows['macos:music'].meter.level, .52)
            self.assertFalse(service.calls)
        timer.fire()
        self.assertFalse(timer.isValid())
        self.assertIsNone(page._meter_timer)

    def test_send_local_and_app_mutes_have_independent_native_controls(self):
        self.page.set_local_route(PEER)
        local = self.page.local_row
        self.assertEqual(local.local_badge_text.text, 'Send from this Mac')
        self.assertEqual(local.slider.accessibilityLabel(), 'Send volume for MacBook Pro')
        self.assertEqual(local.mute_button.view.title(), 'Mute send')
        self.assertFalse(local.local_mute_button.view.isHidden())
        self.assertEqual(local.local_mute_button.view.accessibilityHelp(), 'Shared apps only')
        self.activate(local.slider, 72)
        self.activate(local.local_mute_button.view)
        prefs = self.service.settings['audio_follow']
        self.assertTrue(prefs['mute_shared_here'])
        self.assertFalse(prefs['local_muted'])
        self.assertEqual(local.local_mute_button.view.title(), 'Unmute here')

        self.activate(local.mixer_button.view)
        music = self.page._programme_rows['macos:music']
        self.assertEqual(music.slider.accessibilityLabel(), 'Send volume for Music')
        self.assertIn('Music', music.mute_button.view.accessibilityLabel())
        self.activate(music.mute_button.view)
        self.assertEqual(music.mute_button.view.title(), 'Unmute send')
        self.activate(local.mute_button.view)
        self.activate(local.local_mute_button.view)
        self.assertEqual(local.mute_button.view.title(), 'Unmute send')
        self.activate(local.mute_button.view)
        prefs = self.service.settings['audio_follow']
        self.assertEqual(prefs['local_volume'], 72)
        self.assertFalse(prefs['mute_shared_here'])
        self.assertFalse(prefs['local_muted'])
        self.assertTrue(prefs['app_routes']['macos:music']['muted'])
        self.service.switch_model['capabilities']['supports_per_app_remote_only'] = False
        self.page.refresh()
        self.assertTrue(local.local_mute_button.view.isHidden())
        self.assertTrue(local.local_mute_note.view.isHidden())
        self.assertTrue(music.local_mute_button.view.isHidden())

    def test_level_here_is_off_until_its_own_switch_is_on(self):
        self.assertIsNone(self.page.local_row.here_slider)
        self.assertFalse(self.page.set_local_mix(shared_here_volume=10))
        self.assertFalse(self.service.calls)

    @patch.object(feature_flags, 'AUDIO_LOCAL_LEVEL_ENABLED', True)
    def test_level_here_changes_only_what_shared_apps_play_on_this_mac(self):
        page = AudioPage(lambda: self.service.settings, self.service.save, service=self.service)
        local = page.local_row
        page.set_local_route(PEER)
        self.assertFalse(local.here_row.isHidden())
        self.assertEqual(local.here_slider.accessibilityLabel(), 'MacBook Pro, Volume here')
        self.assertEqual(local.here_slider.accessibilityHelp(), 'Shared apps only')
        self.activate(local.here_slider, 35)
        prefs = self.service.settings['audio_follow']
        self.assertEqual((prefs['shared_here_volume'], prefs['local_volume']), (35, 100))
        self.assertNotIn('mute_shared_here', prefs)
        self.assertEqual(local.here_label.text, '35%')
        self.activate(local.local_mute_button.view)
        self.assertEqual(local.here_label.text, '35%')  # Unmuting returns to the chosen level.
        self.assertTrue(local.here_note.view.isHidden())
        self.service.switch_model['local_playback_problem'] = 'silent'
        page.refresh()
        self.assertFalse(local.here_note.view.isHidden())
        self.assertIn('silent here', local.here_note.text)
        self.service.switch_model['capabilities']['supports_local_level'] = False
        page.refresh()
        self.assertTrue(local.here_row.isHidden())

    def test_solo_restores_individual_mutes_and_recovers_a_missing_computer(self):
        self.service.switch_model.update(active_receive_peers=[PEER, PEER_TWO],
                                         peer_levels={PEER: 0.42, PEER_TWO: 0.33}, master_level=0.31)
        self.page.refresh()
        first, second = (self.page._peer_rows[key] for key in (PEER, PEER_TWO))
        self.assertEqual(first.local_badge_text.text, 'Listen on this Mac')
        self.assertEqual(first.slider.accessibilityLabel(), 'Incoming volume from Studio PC')
        self.assertIn('Studio PC', first.solo_button.view.accessibilityLabel())
        self.assertEqual(first.solo_button.view.title(), 'Only this one')
        self.assertEqual(self.page.master_meter.level, 0.31)
        self.activate(first.solo_button.view)
        self.assertEqual(self.service.settings['audio_follow']['listen_only'], PEER)
        self.assertEqual(first.solo_button.view.title(), 'Hear all')
        self.assertTrue(second.meter.muted)
        self.assertEqual(second.mute_button.view.title(), 'Mute')
        self.activate(second.mute_button.view)
        self.activate(first.solo_button.view)
        self.assertEqual(self.service.settings['audio_follow']['listen_only'], '')
        self.assertEqual(second.mute_button.view.title(), 'Muted')

        self.activate(first.solo_button.view)
        self.service.settings['peers'].pop(0)
        self.page.refresh()
        self.assertIn('unavailable', self.page.master_note.text)
        self.assertFalse(self.page.hear_all_button.view.isHiddenOrHasHiddenAncestor())
        self.activate(self.page.hear_all_button.view)
        self.assertEqual(self.service.settings['audio_follow']['listen_only'], '')
        self.assertTrue(self.page.hear_all_button.view.isHidden())
        self.assertTrue(self.page._peer_rows[PEER_TWO].solo_button.view.isHidden())
        self.assertEqual(self.page._peer_rows[PEER_TWO].mute_button.view.title(), 'Muted')

    def test_device_switching_restores_the_cap_and_master_without_losing_mutes(self):
        page = self.page
        self.assertTrue(page.limit_slider.isHiddenOrHasHiddenAncestor())
        page.open_more()
        self.assertFalse(page.limit_slider.isHiddenOrHasHiddenAncestor())
        self.activate(page.limit_slider, 80)
        self.assertEqual(page.master_slider.maxValue(), 80)
        self.assertEqual(page.master_volume_label.text, '80%')
        self.activate(page.master_slider, 70)
        self.assertEqual(page.master_slider.accessibilityValueDescription(), '70%')
        self.assertIn('Volume limit 80%', page.master_note.text)
        self.activate(page.master_mute_button.view)
        self.assertTrue(page.master_meter.muted)
        self.assertEqual(page.master_mute_button.view.title(), 'Unmute all')
        page.output.selectItemAtIndex_(1)
        self.activate(page.output)
        self.assertEqual(self.service.settings['audio_follow']['output'], 'phones')
        self.assertEqual(page.master_slider.maxValue(), 80)
        self.assertEqual(page.master_slider.doubleValue(), 70)
        self.activate(page.limit_slider, 55)
        self.assertEqual(page.master_slider.doubleValue(), 55)

        reopened = AudioPage(lambda: self.service.settings, self.service.save, service=self.service)
        self.assertEqual(reopened.master_mute_button.view.title(), 'Unmute all')
        self.assertEqual(reopened.limit_label.text, '55%')
        reopened.output.selectItemAtIndex_(0)
        self.activate(reopened.output)
        self.activate(reopened.master_mute_button.view)
        self.assertEqual(reopened.master_slider.maxValue(), 80)
        self.assertEqual(reopened.master_volume_label.text, '70%')
        self.assertEqual(reopened.limit_label.text, '80%')
        self.assertFalse(self.service.settings['audio_follow']['incoming_muted'])

    def test_new_device_inherits_the_headphone_limit_when_a_loud_tv_is_missing(self):
        page = self.page
        self.service.switch_model['resolved_output'] = 'phones'
        self.service.devices['outputs'].append(dict(id='dock', name='Dock', available=True))
        self.service.settings['audio_follow'].update(output='tv', output_levels={
            'tv': dict(volume=90, limit=95), 'phones': dict(volume=15, limit=20)})
        page.refresh()
        self.assertIn('Desk headphones', page.master_note.text)
        self.assertEqual(page.limit_slider.doubleValue(), 95)
        self.assertEqual(page.master_slider.maxValue(), 20)
        page.output.selectItemAtIndex_(page.output.indexOfItemWithTitle_('Dock'))
        self.activate(page.output)
        self.assertEqual(self.service.settings['audio_follow']['output_levels']['dock'], dict(volume=20, limit=20))
        self.assertEqual(page.master_volume_label.text, '20%')

    def test_failed_save_restores_the_last_mix_and_unavailable_service_disables_controls(self):
        page = self.page
        page.open_more()
        page.set_output_mix(volume=50, limit=75)
        with patch.object(page, '_save', return_value=False):
            self.activate(page.limit_slider, 25)
            self.assertIn('could not be saved', page.feedback.text)
            self.assertEqual(page.limit_slider.doubleValue(), 75)
            self.assertEqual(page.master_slider.maxValue(), 75)
            self.assertEqual(page.master_slider.doubleValue(), 50)
            self.activate(page.master_mute_button.view)
            self.assertEqual(page.master_mute_button.view.title(), 'Mute all')
        self.activate(page.master_slider, 35)
        self.assertEqual(page.feedback.text, '')
        page._service = page.automatic.service = None
        page.refresh()
        for control in (page.master_slider, page.master_mute_button.view, page.limit_slider,
                        page.local_row.local_mute_button.view, page._peer_rows[PEER].solo_button.view):
            self.assertFalse(control.isEnabled())
        self.assertEqual(page.master_volume_label.text, '35%')

    def test_zero_limit_silences_only_the_output_and_lifting_it_keeps_the_saved_level(self):
        self.page.open_more()
        self.activate(self.page.limit_slider, 0)
        self.assertEqual(self.page.master_volume_label.text, '0%')
        self.assertFalse(self.page.master_slider.isEnabled())
        self.assertTrue(self.page.local_row.slider.isEnabled())
        self.assertTrue(self.page._peer_rows[PEER].slider.isEnabled())
        self.activate(self.page.limit_slider, 80)
        self.assertTrue(self.page.master_slider.isEnabled())
        self.assertEqual(self.page.master_slider.maxValue(), 80)
        self.assertEqual(self.page.master_slider.doubleValue(), 0)

    def test_default_view_shows_audio_switch_output_and_mic_without_blackhole_requirement(self):
        self.assertFalse(self.page.is_mixer_open)
        self.assertTrue(self.page.local_row.mixer_well.view.isHidden())
        self.assertEqual(self.page.local_row.name_label.text, 'MacBook Pro')
        self.assertEqual(self.page.local_row.play_on_popup.titleOfSelectedItem(), 'This Mac')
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
        self.assertEqual(row.play_on_popup.titleOfSelectedItem(), 'This Mac')
        self.assertEqual(list(row.play_on_popup.itemTitles()),
                         ['This Mac', 'Studio PC', 'Follow keyboard and mouse'])
        self.assertEqual(row.volume_label.text, '60%')
        self.assertEqual(row.mute_button.view.title(), 'Muted')

    def test_unmuting_a_declined_pc_route_reviews_playback_on_this_mac(self):
        link = self.service.switch_model['peer_links'][PEER]
        link.update(playback_decision='declined', approved=False)
        self.page.review_paired_playback = Mock()
        self.page.set_peer_route(PEER, play_on='local', muted=True)
        self.page.set_peer_route(PEER, volume=65)
        self.page.review_paired_playback.assert_not_called()
        row = self.page._peer_rows[PEER]
        self.assertIn('Sound from Studio PC is muted on MacBook Pro', row.status_label.text)
        row._clicked_mute()
        self.page.review_paired_playback.assert_called_once_with(PEER)
        self.assertEqual(row.mute_button.view.title(), 'Mute')
        self.assertFalse(self.service.settings['audio_follow']['peer_routes'][PEER]['muted'])
        self.assertEqual(row.action_button.view.title(), 'Review audio')
        row._clicked_action()
        self.assertEqual(self.page.review_paired_playback.call_count, 2)

    def test_computer_volume_columns_align_with_mixed_mute_and_mixer_states(self):
        self.page.set_local_mix(volume=100)
        self.page.set_peer_route(PEER, volume=45, muted=True)
        rows = [self.page.local_row, *self.page._peer_rows.values()]
        panel = self.page.switch_panel.view
        local = rows[0]
        for width, mixer_open in ((900, False), (510, True)):
            with self.subTest(width=width, mixer_open=mixer_open):
                self.page.set_mixer_open(mixer_open)
                panel.setFrameSize_((width, panel.fittingSize().height))
                panel.layoutSubtreeIfNeeded()
                self.assertGreaterEqual(local.slider.frame().size.width, 100)
                for peer in rows[1:]:
                    self.assertAlmostEqual(peer.slider.frame().origin.x, local.slider.frame().origin.x)
                    self.assertAlmostEqual(peer.slider.frame().size.width, local.slider.frame().size.width)
                    self.assertAlmostEqual(peer.volume_label.view.frame().origin.x,
                                           local.volume_label.view.frame().origin.x)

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

        self.assertFalse(music_row.local_mute_button.view.isHidden())
        music_row._clicked_local_mute()
        route = self.service.settings['audio_follow']['app_routes']['macos:music']
        self.assertTrue(route['local_muted'])
        self.assertFalse(route['muted'])
        self.assertEqual(route['volume'], 55)
        self.assertEqual(music_row.local_mute_button.view.title(), 'Unmute here')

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

    def test_switch_panel_leads_and_older_peer_lacking_switch_degrades_cleanly(self):
        from core.audio_page_model import UPDATE_PAGE
        arranged = list(self.page.view.arrangedSubviews())
        self.assertLess(arranged.index(self.page.switch_panel.view), arranged.index(self.page.output_panel.view))
        self.service.switch_model['peer_links'][PEER].update(switch_capable=False, approved=False)
        self.page.set_local_route(PEER)
        self.assertEqual(self.page.local_row.status_label.text, 'Update Beamer on Studio PC to route audio directly')
        self.assertEqual(self.page.local_row.action_button.view.title(), 'Check for updates')
        self.page.local_row._clicked_action()
        self.open_url.assert_called_once_with(UPDATE_PAGE)

        self.page.set_peer_route(PEER, play_on=audio_product.ROUTE_LOCAL)
        peer_row = self.page._peer_rows[PEER]
        self.assertEqual(peer_row.status_label.text, 'Update Beamer on Studio PC to route audio directly')
        self.assertEqual(peer_row.action_button.view.title(), 'Check for updates')

        self.page.set_mixer_open(True)
        self.page.set_app_route('macos:music', name='Music', play_on=PEER)
        self.assertEqual(self.page._programme_rows['macos:music'].status_label.text,
                         'Update Beamer on Studio PC to route audio directly')

        self.page.set_peer_route(PEER, play_on=audio_product.ROUTE_FOLLOW)
        self.assertEqual(peer_row.status_label.text, 'Follows keyboard and mouse · Playing on Studio PC')
        self.assertTrue(peer_row.action_bar.isHidden())


if __name__ == '__main__':
    unittest.main()
