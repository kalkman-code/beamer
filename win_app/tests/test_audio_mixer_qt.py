"""Qt Audio switch and per-programme mixer tests for Windows and Linux (offscreen)."""

import os
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QAccessible, QAccessibleActionInterface
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from audio_page import AudioPage
from core import audio_product, feature_flags, i18n
from core.tests.audio_page_fixture import AudioFixture, PEER, PEER_TWO
import theme


class QtReleaseAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    @patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=False, AUDIO_MIXER_ENABLED=False)
    def test_follow_stays_visible_and_dormant_routes_survive_a_device_change(self):
        service = AudioFixture(platform='windows')
        service.switch_status = Mock(side_effect=AssertionError('hidden switch queried'))
        saved = audio_product.set_app_route(service.settings['audio_follow'], 'music', play_on=PEER)
        service.settings['audio_follow'] = dict(saved, output='lost')
        page = AudioPage(lambda: service.settings, service.save, 'windows', service=service)
        self.addCleanup(page.close)
        self.assertIsNone(page.switch_panel)
        self.assertIsNone(page.local_row)
        self.assertIsNone(page.master_slider)
        self.assertIsNone(page.limit_slider)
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
        self.assertFalse(page.set_output_mix(volume=32, only=PEER))
        self.assertFalse(page.is_mixer_open)
        self.assertFalse(service.calls)
        page.open_more()
        page._change(output='phones')
        self.assertEqual(service.settings['audio_follow'], dict(saved, output='phones'))
        self.assertTrue(page.output_row.description.isHidden())
        service.switch_status.assert_not_called()

    @patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=False)
    def test_switch_alone_does_not_create_mixer_controls(self):
        service = AudioFixture(platform='windows')
        page = AudioPage(lambda: service.settings, service.save, 'windows', service=service)
        self.addCleanup(page.close)
        self.assertIsNone(page.local_row.mixer_button)
        self.assertIsNone(page.local_row.mixer_well)
        self.assertIsNone(page.local_row.local_mute_button)
        self.assertIsNone(page._peer_rows[PEER].solo_button)
        self.assertIsNone(page.master_mute_button)
        self.assertIsNone(page.limit_slider)
        self.assertFalse(page.set_local_mix(mute_shared_here=True))
        self.assertFalse(page.set_output_mix(muted=True))
        self.assertFalse(service.calls)
        self.assertEqual(page.local_row.mute_button.text(), 'Mute')
        page.local_row.mute_button.click()
        self.assertTrue(service.settings['audio_follow']['local_muted'])
        self.assertEqual(page.local_row.mute_button.text(), 'Muted')
        self.assertFalse(page._programme_rows)
        page.set_mixer_open(True)
        self.assertFalse(page.is_mixer_open)

    @patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=False)
    def test_switch_only_requires_explicit_reset_before_sharing_a_saved_exception(self):
        service = AudioFixture(platform='windows')
        prefs = audio_product.set_local_route({}, PEER)
        service.settings['audio_follow'] = audio_product.set_app_route(prefs, 'music', muted=True)
        page = AudioPage(lambda: service.settings, service.save, 'windows', service=service)
        self.addCleanup(page.close)
        self.assertIsNone(page.local_row.mixer_button)
        self.assertFalse(audio_product.standalone_device_target(service.settings['audio_follow']))
        self.assertEqual(page.local_row.action_button.text(), 'Reset app routes and share')
        page.local_row.action_button.click()
        self.assertEqual(audio_product.standalone_device_target(service.settings['audio_follow']), PEER)
        self.assertFalse(page._programme_rows)


class QtAudioMixerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE['body']))
        cls.app.setStyleSheet(theme.stylesheet())

    def setUp(self):
        self.assertTrue(feature_flags.AUDIO_SWITCH_ENABLED)
        self.assertTrue(feature_flags.AUDIO_MIXER_ENABLED)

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

    def test_level_here_is_off_until_its_own_switch_is_on(self):
        page, fixture, _ = self.make_page('linux')
        self.assertIsNone(page.local_row.here_slider)
        self.assertTrue(page.local_row.local_mute_button.isHidden())
        self.assertFalse(page.set_local_mix(shared_here_volume=10))
        self.assertNotIn('shared_here_volume', fixture.settings['audio_follow'])

    @patch.object(feature_flags, 'AUDIO_LOCAL_LEVEL_ENABLED', True)
    def test_level_here_changes_only_what_shared_apps_play_on_this_computer(self):
        for platform in ('windows', 'linux'):
            with self.subTest(platform=platform):
                page, fixture, _ = self.make_page(platform)
                fixture.switch_model['capabilities']['supports_per_app_remote_only'] = True
                page.set_local_route(PEER)
                local = page.local_row
                self.assertFalse(local.here_row.isHidden())
                self.assertFalse(local.local_mute_button.isHidden())
                self.assertIn('Volume here', local.here_slider.accessibleName())
                self.assertEqual(local.here_slider.accessibleDescription(), 'Shared apps only')
                local.here_slider.setValue(35)
                prefs = fixture.settings['audio_follow']
                self.assertEqual((prefs['shared_here_volume'], prefs['local_volume']), (35, 100))
                self.assertNotIn('mute_shared_here', prefs)
                self.assertEqual(local.here_label.text(), '35%')
                local.local_mute_button.click()
                self.assertEqual(local.here_slider.value(), 35)  # Unmuting returns to the chosen level.
                self.assertTrue(local.here_slider.property('quiet'))
                self.assertTrue(local.here_note.isHidden())
                fixture.switch_model['local_playback_problem'] = 'full'
                page.refresh()
                self.assertFalse(local.here_note.isHidden())
                self.assertIn('normal volume', local.here_note.text())
                fixture.switch_model['capabilities']['supports_local_level'] = False
                page.refresh()
                self.assertTrue(local.here_row.isHidden())

    def test_live_meters_do_not_rebuild_rows_discover_apps_or_keep_ticking_when_hidden(self):
        page, service, _ = self.make_page()
        service.mixer_levels = Mock(return_value=service.switch_model)
        page.refresh()
        self.assertFalse(page._meter_timer.isActive())
        service.switch_model.update(active_send_peers=[PEER], active_receive_peers=[PEER])
        page.refresh()
        self.assertTrue(page._meter_timer.isActive())
        self.assertLess(page._meter_timer.interval(), page._refresh_timer.interval())
        service.switch_model.update(local_level=.66, master_level=.41, peer_levels={PEER: .54},
                                    programme_levels={'windows:music': .34})
        with patch.object(service, 'snapshot', wraps=service.snapshot) as snapshot:
            page._meter_timer.timeout.emit()
            service.mixer_levels.assert_called_once_with(include_programmes=False)
            self.assertEqual(page.local_row.meter._level, .66)
            self.assertEqual(page.master_meter._level, .41)
            self.assertEqual(page._peer_rows[PEER].meter._level, .54)
            service.mixer_levels.return_value = None
            page._meter_timer.timeout.emit()
            self.assertEqual(page.master_meter._level, .41)
            snapshot.assert_not_called()
        service.mixer_levels.return_value = service.switch_model
        page.set_mixer_open(True)
        music = page._programme_rows['windows:music']
        service.switch_model['programme_levels']['windows:music'] = .25
        page._meter_timer.timeout.emit()
        service.mixer_levels.assert_called_with(include_programmes=True)
        self.assertEqual(music.meter._level, .25)
        self.assertFalse(service.calls)
        page.hide()
        self.assertFalse(page._meter_timer.isActive())

    def test_computer_volume_columns_align_with_mixed_mute_and_mixer_states(self):
        page, _, _ = self.make_page()
        page.set_local_mix(volume=100)
        page.set_peer_route(PEER, volume=45, muted=True)
        rows = [page.local_row, *page._peer_rows.values()]
        for width, mixer_open in ((900, False), (510, True)):
            with self.subTest(width=width, mixer_open=mixer_open):
                page.resize(width, 720)
                page.set_mixer_open(mixer_open)
                self.app.processEvents()
                self.assertTrue(page.local_row.mixer_button.isVisible())
                local = rows[0]
                self.assertGreaterEqual(local.slider.width(), 100)
                for peer in rows[1:]:
                    self.assertEqual(peer.slider.x(), local.slider.x())
                    self.assertEqual(peer.slider.width(), local.slider.width())
                    self.assertEqual(peer.volume_label.x(), local.volume_label.x())
                for source in [*rows, page._master]:
                    for control, reference in ((source.meter, local.meter), (source.slider, local.slider),
                                               (source.volume_label, local.volume_label),
                                               (source.mute_button, local.mute_button)):
                        self.assertEqual(control.mapTo(page, QPoint()).x(), reference.mapTo(page, QPoint()).x())
                        self.assertEqual(control.width(), reference.width())

    def test_send_mute_and_shared_app_mute_have_separate_keyboard_controls(self):
        page, fixture, _ = self.make_page()
        local, peer = page.local_row, page._peer_rows[PEER]
        self.assertEqual(local.local_badge_text.text(), 'Send from this PC')
        self.assertEqual(peer.local_badge_text.text(), 'Listen on this PC')
        self.assertEqual(local.slider.accessibleName(), 'Send volume for Gaming PC')
        self.assertEqual(peer.slider.accessibleName(), 'Incoming volume from Studio PC')
        self.assertTrue(local.local_mute_button.isHidden())
        fixture.switch_model['capabilities']['supports_per_app_remote_only'] = True
        page.set_local_route(PEER)
        page.set_mixer_open(True)
        self.app.processEvents()
        music = page._programme_rows['windows:music']
        self.assertEqual(music.mute_button.text(), 'Mute send')
        self.assertEqual(music.slider.accessibleName(), 'Send volume for Music')
        self.assertIn('Music', music.local_mute_button.accessibleName())
        self.assertTrue(local.local_mute_button.isVisible())
        self.assertEqual(local.local_mute_button.accessibleDescription(), 'Shared apps only')
        QTest.keyClick(local.slider, Qt.Key.Key_Left)
        QTest.keyClick(local.local_mute_button, Qt.Key.Key_Space)
        saved = fixture.settings['audio_follow']
        self.assertTrue(saved['mute_shared_here'])
        self.assertFalse(saved['local_muted'])
        self.assertFalse(saved['mute_local_speaker'])
        self.assertEqual(saved['local_volume'], 99)
        self.assertEqual(local.local_mute_button.text(), 'Unmute here')
        self.assertTrue(local.local_mute_button.isChecked())
        self.assertEqual(local.mute_button.text(), 'Mute send')
        QTest.keyClick(local.mute_button, Qt.Key.Key_Space)
        self.assertTrue(fixture.settings['audio_follow']['local_muted'])
        self.assertEqual(local.mute_button.text(), 'Unmute send')
        self.assertIn('Gaming PC', local.mute_button.accessibleName())
        local.local_mute_button.click()
        saved = fixture.settings['audio_follow']
        self.assertTrue(saved['local_muted'])
        self.assertFalse(saved['mute_shared_here'])
        self.assertEqual(saved['local_volume'], 99)
        self.assertEqual(saved['local_route'], PEER)

    def test_limit_caps_master_without_extra_saves_and_each_output_keeps_its_levels(self):
        page, fixture, _ = self.make_page()
        self.assertTrue(page.master_slider.isVisible())
        self.assertFalse(page.limit_slider.isVisible())
        self.assertIn('Incoming sound', page.master_slider.accessibleName())
        page.open_more()
        self.assertEqual(page.limit_slider.accessibleName(), 'Volume limit')
        fixture.switch_model['master_level'] = 0.4
        page.master_slider.setValue(82)
        page.limit_slider.setValue(61)
        self.assertEqual(fixture.calls, [('save',), ('save',)])
        self.assertEqual((page.master_slider.value(), page.master_slider.maximum()), (61, 61))
        self.assertEqual((page.master_label.text(), page.limit_label.text()), ('61%', '61%'))
        self.assertIn('61%', page.master_note.text())
        self.assertEqual(page.master_meter._level, 0.4)
        page.limit_slider.setValue(80)
        self.assertEqual(page.master_slider.value(), 61)
        page.output.setCurrentIndex(page.output.findData('phones'))
        self.assertEqual((page.master_slider.value(), page.limit_slider.value()), (61, 80))
        page.limit_slider.setValue(55)
        page.master_slider.setValue(37)
        QTest.keyClick(page.master_mute_button, Qt.Key.Key_Space)
        self.assertEqual(page.master_mute_button.text(), 'Unmute all')
        self.assertEqual(page.master_label.text(), '37%')
        self.assertTrue(page.master_meter._muted)
        self.assertFalse(fixture.settings['audio_follow']['mic_enabled'])
        page.output.setCurrentIndex(page.output.findData(''))
        self.assertEqual((page.master_slider.value(), page.master_slider.maximum()), (61, 80))
        self.assertTrue(page.master_mute_button.isChecked())
        page.master_mute_button.click()
        page.output.setCurrentIndex(page.output.findData('phones'))
        self.assertEqual((page.master_slider.value(), page.master_slider.maximum()), (37, 55))
        self.assertFalse(page.master_mute_button.isChecked())
        fixture.calls.clear()
        page.refresh()
        self.assertEqual(fixture.calls, [])

    def test_new_device_starts_at_the_quieter_level_shown_for_the_default_headphones(self):
        page, fixture, _ = self.make_page()
        fixture.switch_model['resolved_output'] = 'phones'
        fixture.devices['outputs'].append(dict(id='dock', name='Dock', available=True))
        fixture.settings['audio_follow']['output_levels'] = {
            '': dict(volume=90, limit=95), 'phones': dict(volume=15, limit=20)}
        page.refresh()
        self.assertIn('Desk headphones', page.master_note.text())
        self.assertEqual(page.limit_slider.value(), 95)
        self.assertEqual(page.master_slider.maximum(), 20)
        page.output.setCurrentIndex(page.output.findData('dock'))
        self.assertEqual(fixture.settings['audio_follow']['output_levels']['dock'], dict(volume=20, limit=20))
        self.assertEqual(page.master_label.text(), '20%')

    def test_zero_limit_leaves_source_controls_live_and_lifting_it_does_not_turn_up_the_mix(self):
        page, fixture, _ = self.make_page()
        page.open_more()
        page.limit_slider.setValue(0)
        self.assertFalse(page.master_slider.isEnabled())
        self.assertEqual(page.master_label.text(), '0%')
        self.assertTrue(page.local_row.slider.isEnabled())
        self.assertTrue(page._peer_rows[PEER].slider.isEnabled())
        page.limit_slider.setValue(80)
        self.assertTrue(page.master_slider.isEnabled())
        self.assertEqual((page.master_slider.value(), page.master_slider.maximum()), (0, 80))
        self.assertEqual(len(fixture.calls), 2)

    def test_only_one_preserves_peer_mutes_and_can_be_cleared_after_unpairing(self):
        page, fixture, _ = self.make_page()
        fixture.switch_model['peer_levels'] = {PEER: 0.25, PEER_TWO: 0.85}
        page.set_peer_route(PEER_TWO, volume=45)
        first, second = page._peer_rows[PEER], page._peer_rows[PEER_TWO]
        self.assertEqual(first.solo_button.text(), 'Only this one')
        self.assertIn('Studio PC', first.solo_button.accessibleName())
        first.solo_button.click()
        self.assertEqual(fixture.settings['audio_follow']['listen_only'], PEER)
        self.assertTrue(second.meter._muted)
        self.assertFalse(second.mute_button.isChecked())
        self.assertEqual(first.solo_button.text(), 'Hear all')
        self.assertIn('Studio PC', page.master_note.text())
        second.mute_button.click()
        first.solo_button.click()
        self.assertEqual(fixture.settings['audio_follow']['listen_only'], '')
        self.assertEqual(second.mute_button.text(), 'Muted')
        first.solo_button.click()
        fixture.settings['peers'] = fixture.settings['peers'][1:]
        page.refresh()
        self.assertFalse(page.hear_all_button.isHidden())
        self.assertIn('unavailable', page.master_note.text())
        page.hear_all_button.click()
        saved = fixture.settings['audio_follow']
        self.assertEqual(saved['listen_only'], '')
        self.assertTrue(saved['peer_routes'][PEER_TWO]['muted'])
        self.assertEqual(saved['peer_routes'][PEER_TWO]['volume'], 45)
        self.assertTrue(page._peer_rows[PEER_TWO].solo_button.isHidden())
        self.assertTrue(page.hear_all_button.isHidden())

    def test_failed_mixer_save_restores_values_buttons_and_device(self):
        page, fixture, _ = self.make_page()
        page.set_output_mix(volume=65, limit=80)
        page._save = Mock(side_effect=OSError('No space left'))
        page.limit_slider.setValue(40)
        self.assertEqual(page.feedback.text(), 'No space left')
        self.assertEqual((page.master_slider.value(), page.master_slider.maximum()), (65, 80))
        self.assertEqual(page.limit_slider.value(), 80)
        page.master_mute_button.click()
        self.assertFalse(page.master_mute_button.isChecked())
        page._peer_rows[PEER].solo_button.click()
        self.assertFalse(page._peer_rows[PEER].solo_button.isChecked())
        page.output.setCurrentIndex(page.output.findData('phones'))
        self.assertEqual(page.output.currentData(), '')
        self.assertEqual(page._save.call_count, 4)
        page._save = fixture.save
        page.master_slider.setValue(51)
        self.assertEqual(page.feedback.text(), '')

    def test_mixer_without_a_service_cannot_change_the_saved_mix(self):
        fixture = AudioFixture(platform='windows')
        page = AudioPage(lambda: fixture.settings, fixture.save, 'windows')
        self.addCleanup(page.close)
        for control in (page.master_slider, page.master_mute_button, page.limit_slider,
                        page.local_row.slider, page.local_row.mute_button, page.local_row.mixer_button):
            self.assertFalse(control.isEnabled(), control.accessibleName())
        page.master_mute_button.click()
        self.assertEqual(fixture.calls, [])

    def test_narrow_mixer_keeps_long_names_and_translated_controls_inside_each_row(self):
        self.addCleanup(i18n.install, i18n.language())
        self.enterContext(patch.dict(os.environ, BEAMER_LANGUAGE=i18n.PSEUDO))
        self.assertEqual(i18n.install('auto'), i18n.PSEUDO)
        page, fixture, _ = self.make_page()
        fixture.settings['name'] = 'Synthetic studio workstation with a long display name'
        fixture.devices['sources'][0]['name'] = 'Player with a long display name for testing'
        fixture.switch_model['capabilities']['supports_per_app_remote_only'] = True
        page.set_local_route(PEER)
        page.set_peer_route(PEER_TWO, muted=True)
        page.set_mixer_open(True)
        page.set_app_route('windows:music', volume=23)
        page.open_more()
        page.setStyleSheet('QLabel, QPushButton, QComboBox { font-size: 16px; }')

        def assert_inside(owner, *controls):
            occupied = []
            for control in controls:
                if not control.isVisibleTo(page):
                    continue
                rect = QRect(control.mapTo(owner, QPoint()), control.size())
                self.assertTrue(owner.rect().contains(rect), (control.accessibleName(), rect, owner.rect()))
                self.assertFalse(any(rect.intersects(other) for other in occupied), (rect, occupied))
                occupied.append(rect)

        for width in (640, 510, 360, 640):
            with self.subTest(width=width):
                page.setFixedWidth(width)
                page.resize(width, 2800)
                for _ in range(6):
                    self.app.processEvents()
                for source in (page.local_row, *page._peer_rows.values(), *page._programme_rows.values()):
                    assert_inside(source, source.name_label, source.status_label, source.play_on_caption,
                                  source.play_on_combo, source.mix)
                    assert_inside(source.mix, source.meter, source.slider, source.volume_label, source.mute_button)
                    self.assertGreaterEqual(source.slider.width(), 48)
                assert_inside(page.local_row, page.local_row.local_mute_button, page.local_row.shared_label,
                              page.local_row.mixer_button, page.local_row.mixer_well)
                music = page._programme_rows['windows:music']
                assert_inside(music, music.local_mute_button, music.reset_button, music.mix)
                assert_inside(page._master, page.master_meter, page.master_slider,
                              page.master_label, page.master_mute_button)
                for combo in page._choices.values():
                    assert_inside(combo.parentWidget(), combo.parentWidget().label, combo)
                if width < 540:
                    self.assertGreater(page.output.y(), page.output_row.label.geometry().bottom())

    def test_paired_playback_can_return_to_the_saved_route_without_a_second_approval(self):
        page, fixture, _ = self.make_page()
        link = fixture.switch_model['peer_links'][PEER]
        link.update(setup_receive=True, setup_decision='ask', approved=False)
        page.leave_paired_playback = Mock(side_effect=lambda peer: link.update(setup_receive=False))
        page.set_local_route(PEER)
        page.set_peer_route(PEER, volume=65)
        page.leave_paired_playback.assert_not_called()
        self.assertEqual(page._peer_rows[PEER].play_on_combo.currentText(), 'This PC')
        self.assertTrue(page.set_peer_route(PEER, play_on=audio_product.ROUTE_FOLLOW))
        page.leave_paired_playback.assert_called_once_with(PEER)
        self.assertEqual(page._peer_rows[PEER].play_on_combo.currentText(), 'Follow keyboard and mouse')

    def test_declined_playback_is_not_a_mute_and_local_selection_reopens_review(self):
        page, fixture, _ = self.make_page()
        fixture.switch_model['peer_links'][PEER].update(playback_decision='declined', approved=False)
        page.review_paired_playback = Mock()
        page.set_peer_route(PEER, play_on=audio_product.ROUTE_PEER)
        page.review_paired_playback.assert_not_called()
        page.set_peer_route(PEER, play_on=audio_product.ROUTE_LOCAL)
        page.review_paired_playback.assert_called_once_with(PEER)
        row = page._peer_rows[PEER]
        self.assertEqual(row.mute_button.text(), 'Mute')
        self.assertEqual(row.action_button.text(), 'Review audio')
        row.action_button.click()
        self.assertEqual(page.review_paired_playback.call_count, 2)

    def test_default_view_and_platform_capability_notes(self):
        for platform in ('windows', 'linux'):
            with self.subTest(platform=platform):
                page, fixture, _ = self.make_page(platform)
                self.assertFalse(page.is_mixer_open)
                self.assertTrue(page.local_row.mixer_well.isHidden())
                self.assertEqual(page.local_row.play_on_combo.currentText(),
                                 'This PC' if platform == 'windows' else 'This computer')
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
        self.assertEqual(row.play_on_combo.currentText(), 'This PC')
        self.assertEqual([row.play_on_combo.itemText(i) for i in range(row.play_on_combo.count())],
                         ['This PC', 'MacBook Pro', 'Follow keyboard and mouse'])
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

    def test_local_mute_is_separate_from_send_mute(self):
        page, fixture, _ = self.make_page('windows')
        fixture.switch_status()['capabilities']['supports_per_app_remote_only'] = True
        page.set_mixer_open(True)
        page.set_app_route('windows:music', play_on=PEER, volume=45)
        row = page._programme_rows['windows:music']
        self.assertFalse(row.local_mute_button.isHidden())
        row.local_mute_button.click()
        route = fixture.settings['audio_follow']['app_routes']['windows:music']
        self.assertTrue(route['local_muted'])
        self.assertFalse(route['muted'])
        self.assertEqual(route['volume'], 45)
        self.assertEqual(row.local_mute_button.text(), 'Unmute here')
        row.mute_button.click()
        row.local_mute_button.click()
        route = fixture.settings['audio_follow']['app_routes']['windows:music']
        self.assertTrue(route['muted'])
        self.assertFalse(route.get('local_muted'))
        self.assertTrue(page._programme_rows['other'].local_mute_button.isHidden())

    def test_unpaired_empty_state_opens_computers(self):
        page, fixture, open_computers = self.make_page('linux')
        fixture.settings['peers'] = []
        page.refresh()
        self.app.processEvents()
        self.assertFalse(page._empty_peers.isHidden())
        page._empty_peers.buttons[0].click()
        open_computers.assert_called_once()

    def test_switch_panel_leads_and_older_peer_lacking_switch_degrades_cleanly(self):
        page, fixture, _ = self.make_page('windows')
        layout = page.layout()
        self.assertLess(layout.indexOf(page.switch_panel), layout.indexOf(page.output_panel))
        fixture.switch_model['peer_links'][PEER].update(switch_capable=False, approved=False)
        page.set_local_route(PEER)
        self.assertEqual(page.local_row.status_label.text(), 'Update Beamer on Studio PC to route audio directly')
        self.assertEqual(page.local_row.action_button.text(), 'Check for updates')

        page.set_peer_route(PEER, play_on=audio_product.ROUTE_LOCAL)
        peer_row = page._peer_rows[PEER]
        self.assertEqual(peer_row.status_label.text(), 'Update Beamer on Studio PC to route audio directly')
        self.assertEqual(peer_row.action_button.text(), 'Check for updates')

        page.set_mixer_open(True)
        self.app.processEvents()
        page.set_app_route('windows:music', name='Music', play_on=PEER)
        self.assertEqual(page._programme_rows['windows:music'].status_label.text(),
                         'Update Beamer on Studio PC to route audio directly')

        page.set_peer_route(PEER, play_on=audio_product.ROUTE_FOLLOW)
        self.assertEqual(peer_row.status_label.text(), 'Follows keyboard and mouse · Playing on Studio PC')
        self.assertTrue(peer_row.action_host.isHidden())

    def test_accessible_toggle_and_mouse_click_apply_mute_send_and_mixer_toggles(self):
        page, fixture, _ = self.make_page('windows')
        fixture.switch_model['capabilities']['supports_per_app_remote_only'] = True
        page.set_local_route(PEER)
        page.set_mixer_open(True)
        self.app.processEvents()

        def toggle_accessible(button):
            interface = QAccessible.queryAccessibleInterface(button)
            self.assertIsNotNone(interface)
            action = interface.actionInterface()
            self.assertIsNotNone(action)
            self.assertIn(QAccessibleActionInterface.toggleAction(), action.actionNames())
            action.doAction(QAccessibleActionInterface.toggleAction())
            self.app.processEvents()
            return interface

        # Real mouse click toggles Mute send on and off.
        send_mute = page.local_row.mute_button
        QTest.mouseClick(send_mute, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(fixture.settings['audio_follow']['local_muted'])
        self.assertTrue(send_mute.isChecked())
        self.assertEqual(send_mute.text(), 'Unmute send')
        QTest.mouseClick(send_mute, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertFalse(fixture.settings['audio_follow']['local_muted'])
        self.assertFalse(send_mute.isChecked())
        self.assertEqual(send_mute.text(), 'Mute send')

        # QAccessible toggleAction (Windows UIA TogglePattern) must apply and survive refresh.
        cases = (
            (send_mute, 'Unmute send', 'Mute send',
             lambda: fixture.settings['audio_follow']['local_muted']),
            (page.local_row.local_mute_button, 'Unmute here', 'Mute here',
             lambda: fixture.settings['audio_follow']['mute_shared_here']),
            (page._peer_rows[PEER].mute_button, 'Muted', 'Mute',
             lambda: fixture.settings['audio_follow']['peer_routes'][PEER]['muted']),
            (page._peer_rows[PEER].solo_button, 'Hear all', 'Only this one',
             lambda: fixture.settings['audio_follow']['listen_only'] == PEER),
            (page.master_mute_button, 'Unmute all', 'Mute all',
             lambda: audio_product.output_mix(fixture.settings['audio_follow']).muted),
            (page._programme_rows['windows:music'].mute_button, 'Unmute send', 'Mute send',
             lambda: fixture.settings['audio_follow']['app_routes'].get('windows:music', {}).get('muted', False)),
            (page._programme_rows['windows:music'].local_mute_button, 'Unmute here', 'Mute here',
             lambda: fixture.settings['audio_follow']['app_routes'].get('windows:music', {}).get('local_muted', False)),
        )
        for button, on_text, off_text, read in cases:
            with self.subTest(control=button.accessibleName()):
                fixture.calls.clear()
                interface = toggle_accessible(button)
                self.assertEqual(fixture.calls, [('save',)])
                self.assertTrue(read())
                self.assertTrue(button.isChecked())
                self.assertEqual(button.text(), on_text)
                self.assertTrue(interface.state().checked)
                fixture.calls.clear()
                page.refresh()
                self.app.processEvents()
                self.assertEqual(fixture.calls, [])
                self.assertTrue(read())
                self.assertTrue(button.isChecked())
                self.assertTrue(interface.state().checked)

                interface = toggle_accessible(button)
                self.assertEqual(fixture.calls, [('save',)])
                self.assertFalse(read())
                self.assertFalse(button.isChecked())
                self.assertEqual(button.text(), off_text)
                self.assertFalse(interface.state().checked)

        # Disabled mixer toggle must ignore QAccessible toggleAction too.
        offline = AudioFixture(platform='windows')
        disabled_page = AudioPage(lambda: offline.settings, offline.save, 'windows')
        self.addCleanup(disabled_page.close)
        disabled_iface = QAccessible.queryAccessibleInterface(disabled_page.local_row.mute_button)
        self.assertIsNotNone(disabled_iface)
        disabled_iface.actionInterface().doAction(QAccessibleActionInterface.toggleAction())
        self.app.processEvents()
        self.assertEqual(offline.calls, [])
        self.assertFalse(offline.settings['audio_follow'].get('local_muted', False))
        self.assertFalse(disabled_page.local_row.mute_button.isChecked())


if __name__ == '__main__':
    unittest.main()
