from types import SimpleNamespace
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import kvm_bridge_win
from core.tests.test_video_source_service import Capture
from core.screen_view_service import ScreenViewService


class PhoneVideoBridgeTests(unittest.TestCase):
    def window(self):
        stream = ScreenViewService(start_worker=False)
        return SimpleNamespace(video_service=None, _closing=False,
            screen_stream_service=stream,
            _config=SimpleNamespace(name='test', machine_id='test'),
            _settings_port=0,
            sender=SimpleNamespace(video_service=None, redirecting=False,
                beam_endpoint=SimpleNamespace(runtime=SimpleNamespace(local_approval=lambda _serial: True))),
            server=SimpleNamespace(_video_service=None, driven=False))

    def test_disabled_video_keeps_both_link_directions_unmodified(self):
        window = self.window()
        self.addCleanup(window.screen_stream_service.close)
        self.assertFalse(kvm_bridge_win.WindowsApplication.install_phone_video_source(
            window, Capture(), indicator=lambda _active: None))
        self.assertIsNone(window.sender.video_service)
        self.assertIsNone(window.server._video_service)
        self.assertNotIn('screen-view-v1', kvm_bridge_win.WindowsApplication._identity(window)['caps'])

    @mock.patch.object(kvm_bridge_win.feature_flags, 'PHONE_VIDEO_ENABLED', True)
    def test_explicit_source_installs_both_link_directions_and_refuses_absent_indicator(self):
        window = self.window()
        self.addCleanup(window.screen_stream_service.close)
        self.assertFalse(kvm_bridge_win.WindowsApplication.install_phone_video_source(window, Capture(), indicator=None))
        self.assertTrue(kvm_bridge_win.WindowsApplication.install_phone_video_source(
            window, Capture(), indicator=lambda _active: None))
        self.addCleanup(window.video_service.close)
        self.assertIs(window.video_service, window.sender.video_service)
        self.assertIs(window.video_service, window.server._video_service)
        self.assertIn('video-v1', kvm_bridge_win.WindowsApplication._identity(window)['caps'])


if __name__ == '__main__':
    unittest.main()
