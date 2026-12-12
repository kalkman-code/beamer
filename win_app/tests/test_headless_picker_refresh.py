"""Paired Macs and current outputs reach the retained setup controls offscreen."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'win_app'))

import app_config
import kvm_bridge_win as kvm
from core.return_edge import Rect
import test_asks3_rows as rows_fixture
import test_settings_layout_acceptance as layout_fixture


class HeadlessPickerRefreshTests(unittest.TestCase):
    setUpClass = classmethod(rows_fixture.Asks3Rows.setUpClass.__func__)
    tearDown = rows_fixture.Asks3Rows.tearDown
    settle = rows_fixture.Asks3Rows.settle

    def setUp(self):
        self.outputs = {'0': Rect(0, 0, 1920, 1080), '1': Rect(1920, 0, 1920, 1080)}
        self.native_refresh = kvm.WindowsApplication._refresh_own_displays
        writer = layout_fixture.write_synthetic_settings
        def write_macs(folder):
            path = writer(folder)
            raw = app_config.load_settings(path)
            for peer in raw['peers']:
                peer['platform'] = 'macos'
            app_config.write_settings(path, raw)
            return path
        self.enterContext(patch.object(layout_fixture, 'write_synthetic_settings', write_macs))
        self.enterContext(patch.object(kvm.WindowsApplication, '_refresh_own_displays',
                                      lambda window: setattr(window, '_own_display_map', dict(self.outputs))))
        rows_fixture.Asks3Rows.setUp(self)
        self.macs = [peer for peer in self.window.book.peers() if peer['platform'] == 'macos']
        self.window.install_headless_session = Mock(side_effect=AssertionError('refresh must not install a session'))

    @staticmethod
    def choices(combo):
        return [combo.itemData(index) for index in range(combo.count())]

    def test_fresh_window_lists_already_paired_macs(self):
        self.assertEqual(self.choices(self.window.headless_viewer_peer), [peer['id'] for peer in self.macs])
        self.assertEqual(self.choices(self.window.headless_viewer_output), ['0', '1'])
        self.assertTrue(self.window.headless_viewer_configure.isEnabled())
        self.assertEqual(self.path.read_bytes(), self.before)
        self.window.install_headless_session.assert_not_called()

    def test_peer_refresh_keeps_valid_choice_and_handles_removal(self):
        window = self.window
        selected = self.macs[1]['id']
        self.assertGreaterEqual(window.headless_viewer_peer.findData(selected), 0)
        window.headless_viewer_peer.setCurrentIndex(window.headless_viewer_peer.findData(selected))
        window.headless_viewer_output.setCurrentIndex(window.headless_viewer_output.findData('1'))
        window._refresh_peers()
        self.assertEqual(window.headless_viewer_peer.currentData(), selected)
        self.assertEqual(window.headless_viewer_output.currentData(), '1')
        raw = app_config.load_settings(self.path)
        raw['peers'] = [peer for peer in raw['peers'] if peer['id'] != selected]
        app_config.write_settings(self.path, raw)
        window._refresh_peers()
        self.assertEqual(window.headless_viewer_peer.currentData(), self.macs[0]['id'])
        self.assertTrue(window.headless_viewer_configure.isEnabled())
        # Removing a peer also reconciles its crossing zones; isolate the settled picker refresh.
        before = self.path.read_bytes()
        window._refresh_peers()
        self.assertEqual(self.path.read_bytes(), before)
        raw['peers'] = [peer for peer in raw['peers'] if peer['platform'] != 'macos']
        app_config.write_settings(self.path, raw)
        window._refresh_peers()
        self.assertEqual(window.headless_viewer_peer.count(), 0)
        self.assertFalse(window.headless_viewer_configure.isEnabled())
        raw['peers'].append(self.macs[1])
        app_config.write_settings(self.path, raw)
        window._refresh_peers()
        self.assertEqual(window.headless_viewer_peer.currentData(), selected)
        self.assertTrue(window.headless_viewer_configure.isEnabled())
        window.install_headless_session.assert_not_called()

    def test_output_refresh_preserves_choice_and_updates_availability(self):
        window = self.window
        window.headless_viewer_output.setCurrentIndex(window.headless_viewer_output.findData('1'))
        desktop = SimpleNamespace(display_map=lambda: {}, refresh_qt_screens=lambda: None)
        with patch.object(kvm.platform, 'system', return_value='Windows'), \
                patch.object(window.sender, '_desktop_module', return_value=desktop), \
                patch('physical_sizes.measure', side_effect=lambda *_args, **_kwargs: dict(self.outputs)):
            self.native_refresh(window)
            self.assertEqual(window.headless_viewer_output.currentData(), '1')
            self.outputs = {'0': self.outputs['0']}
            self.native_refresh(window)
            self.assertEqual(self.choices(window.headless_viewer_output), ['0'])
            self.assertEqual(window.headless_viewer_output.currentData(), '0')
            self.assertTrue(window.headless_viewer_configure.isEnabled())
            self.outputs = {}
            self.native_refresh(window)
            self.assertEqual(window.headless_viewer_output.count(), 0)
            self.assertFalse(window.headless_viewer_configure.isEnabled())
        self.assertEqual(self.path.read_bytes(), self.before)
        window.install_headless_session.assert_not_called()

    def test_saved_choices_are_used_when_no_current_selection_exists(self):
        window = self.window
        original = window._config.headless_session
        window._config.headless_session = dict(peer_id=self.macs[1]['id'], source_display='1')
        window.headless_viewer_peer.setCurrentIndex(-1)
        window.headless_viewer_output.setCurrentIndex(-1)
        try:
            window._refresh_peers()
            self.assertEqual(window.headless_viewer_peer.currentData(), self.macs[1]['id'])
            self.assertEqual(window.headless_viewer_output.currentData(), '1')
        finally:
            window._config.headless_session = original
        self.assertEqual(self.path.read_bytes(), self.before)
        window.install_headless_session.assert_not_called()

    def test_current_selection_changes_update_setup_availability(self):
        window = self.window
        self.assertTrue(window.headless_viewer_configure.isEnabled())
        window.headless_viewer_peer.setCurrentIndex(-1)
        self.assertFalse(window.headless_viewer_configure.isEnabled())
        window.headless_viewer_peer.setCurrentIndex(0)
        self.assertTrue(window.headless_viewer_configure.isEnabled())
        window.headless_viewer_output.setCurrentIndex(-1)
        self.assertFalse(window.headless_viewer_configure.isEnabled())
        window.headless_viewer_output.setCurrentIndex(0)
        self.assertTrue(window.headless_viewer_configure.isEnabled())
        self.assertEqual(self.path.read_bytes(), self.before)
        window.install_headless_session.assert_not_called()


if __name__ == '__main__':
    unittest.main()
