"""All-app capture policy without devices, settings files or GUI imports."""

import os
import gc
import weakref
import unittest
from unittest.mock import Mock, patch

from core import audio_apps, audio_product
from core.audio_macos import MacAudioAdapter
from core.audio_service import AudioService
from core.audio_windows import WindowsAudioAdapter


class AllAppsTests(unittest.TestCase):
    def test_first_choice_and_new_pairing_default_on_both_platforms(self):
        for platform in ('macos', 'windows'):
            with self.subTest(platform=platform):
                self.assertEqual(audio_apps.capture_choices([], platform), [('all', 'All apps')])
                choices = audio_apps.capture_choices([dict(id='42', name='Player')], platform)
                self.assertEqual(choices, [('all', 'All apps'), ('42', 'Player')])
                self.assertEqual(audio_apps.capture_choice({}, platform), 'all')

    def test_saved_single_app_migration_and_roundtrip_never_widen_selection(self):
        for identity in ('macos:com.example.Player', 'windows:C:/Apps/Player.exe', '42', ''):
            for platform in ('macos', 'windows'):
                with self.subTest(identity=identity, platform=platform):
                    raw = dict(capture_app=identity, capture_consent=False, output='phones')
                    normal = audio_product.normalise(raw)
                    self.assertEqual(normal['capture_app'], identity)
                    self.assertEqual(audio_apps.capture_choice(normal, platform), identity)
                    self.assertFalse(normal['capture_consent'])
        self.assertNotIn('capture_app', audio_product.normalise({}))

    def test_linux_supports_all_apps_default(self):
        self.assertEqual(audio_apps.capture_choice({}, 'linux'), 'all')
        self.assertEqual(audio_apps.capture_choices([], 'linux'), [('all', 'All apps')])

    def test_all_apps_does_not_enumerate_or_authorise_a_process(self):
        for platform in ('macos', 'windows'):
            adapter = Mock()
            service = AudioService(platform=platform, adapter=adapter, feature_enabled=False)
            try:
                with patch.object(service, 'select_sources', return_value=True) as select:
                    self.assertTrue(service.select_app('all'))
                select.assert_called_once_with(all_apps=True)
                adapter.enumerate_sources.assert_not_called()
                adapter.request_permission.assert_not_called()
            finally:
                service.close()

    def test_linux_accepts_all_apps(self):
        adapter = Mock()
        service = AudioService(platform='linux', adapter=adapter, feature_enabled=False)
        try:
            with patch.object(service, 'select_sources', return_value=True) as select:
                self.assertTrue(service.select_app('all'))
            select.assert_called_once_with(all_apps=True)
            adapter.enumerate_sources.assert_not_called()
        finally:
            service.close()

    def test_mac_all_apps_permission_and_live_request_exclude_owner(self):
        adapter = MacAudioAdapter(helper='synthetic', supported=True)
        adapter.set_sources(('all',))
        with self.assertRaises(PermissionError):
            adapter.capture(('all',))
        with patch.object(adapter, '_worker', return_value=Mock()) as start:
            self.assertEqual(adapter.request_permission(), 'ready')
            start.assert_called_once_with(['tap-all-permission', str(os.getpid())])
            start.reset_mock()
            adapter.capture(('all',))
            start.assert_called_once_with(['tap-all-live', str(os.getpid())])
            with self.assertRaises(PermissionError):
                adapter.capture((42,))
        adapter.set_sources((42,))
        self.assertNotEqual(adapter.permission, 'ready')

    def test_windows_all_apps_excludes_beamer_tree_without_app_discovery(self):
        adapter = WindowsAudioAdapter(helper='synthetic')
        guard = Mock()
        guard.alive.return_value = True
        with patch.object(adapter, '_available', return_value=True), patch.object(
                adapter, 'enumerate_sources') as discover, patch(
                'core.audio_windows._ProcessGuard', return_value=guard) as opened, patch(
                'core.audio_windows.WindowsCaptureWorker') as start:
            adapter.set_sources(('all',))
            self.assertFalse(adapter._consented)
            with self.assertRaises(PermissionError):
                adapter.capture(('all',))
            self.assertEqual(adapter.request_permission(), 'ready')
            adapter.capture(('all',))
            opened.assert_called_once_with(os.getpid())
            start.assert_called_once_with('synthetic', os.getpid(), guard=guard,
                                          owns_guard=False, exclude_tree=True)
            discover.assert_not_called()
            with self.assertRaises(PermissionError):
                adapter.capture((42,))
            adapter.close()
        guard.close.assert_called_once()

    def test_mac_playback_cannot_start_before_or_during_all_app_capture(self):
        adapter = MacAudioAdapter(helper='synthetic', supported=True)
        adapter.set_sources(('all',))
        adapter.permission = 'ready'
        player, capture = Mock(closed=False), Mock(closed=False)
        with patch.object(adapter, 'enumerate_outputs', return_value=[dict(id='phones', available=True)]), patch.object(
                adapter, '_worker', side_effect=[player, capture]) as start:
            adapter.playback('phones')
            with self.assertRaisesRegex(OSError, 'Stop Beamer playback'):
                adapter.capture(('all',))
            self.assertEqual(start.call_count, 1)
            # Closing is insufficient unless the native playback process has also exited.
            player.closed = True
            player.process.poll.return_value = None
            adapter.permission = 'ready'
            with self.assertRaises(OSError):
                adapter.capture(('all',))
            player.process.poll.return_value = 0
            adapter.permission = 'ready'
            self.assertIs(adapter.capture(('all',)), capture)
            with self.assertRaisesRegex(OSError, 'Stop all-app capture'):
                adapter.playback('phones')
            capture.closed = True
            capture.process.poll.return_value = None
            with self.assertRaises(OSError):
                adapter.playback('phones')
            capture.process.poll.return_value = 0
            start.side_effect = None
            adapter.playback('phones')
        adapter.close()

    def test_mac_keeps_failed_close_workers_after_callers_drop_them(self):
        adapter = MacAudioAdapter(helper='synthetic', supported=True)
        adapter.set_sources(('all',))
        adapter.permission = 'ready'
        player = Mock(closed=True)
        player.process.poll.return_value = None
        held = weakref.ref(player)
        adapter._players.add(player)
        del player
        gc.collect()
        self.assertIsNotNone(held())
        with self.assertRaisesRegex(OSError, 'Stop Beamer playback'):
            adapter.capture(('all',))
        held().process.poll.return_value = 0
        self.assertFalse(adapter._has_live_workers(adapter._players))
        gc.collect()
        self.assertIsNone(held())

    def test_mac_failed_permission_probe_close_also_blocks_playback(self):
        adapter = MacAudioAdapter(helper='synthetic', supported=True)
        adapter.set_sources(('all',))
        probe = Mock(closed=True)
        probe.process.poll.return_value = None
        probe.close.side_effect = OSError('Native child ownership could not be verified')
        with patch.object(adapter, '_worker', return_value=probe) as start:
            self.assertEqual(adapter.request_permission(), 'denied')
            with self.assertRaisesRegex(OSError, 'Stop all-app capture'):
                adapter.playback('phones')
            self.assertEqual(start.call_count, 1)
        self.assertIn(probe, adapter._all_captures)


if __name__ == '__main__':
    unittest.main()
