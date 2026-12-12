import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))

import bridge
from bridge_fakes import FakeClock, stop_controller
from test_bridge import make_controller
from core.tests.test_video_source_service import Capture


class PhoneVideoBridgeTests(unittest.TestCase):
    def test_disabled_video_never_installs_capture_or_advertises_capability(self):
        controller = make_controller(FakeClock())
        self.addCleanup(stop_controller, controller)
        self.assertFalse(controller.install_phone_video_source(Capture(), indicator=lambda _active: None))
        self.assertNotIn('video-v1', controller.identity()['caps'])
        self.assertNotIn('screen-view-v1', controller.identity()['caps'])

    @mock.patch.object(bridge.feature_flags, 'PHONE_VIDEO_ENABLED', True)
    def test_explicit_source_installs_in_both_directions_with_required_indicator(self):
        controller = make_controller(FakeClock())
        self.addCleanup(stop_controller, controller)
        controller.beam_endpoint = SimpleNamespace(runtime=SimpleNamespace(local_approval=lambda _serial: True, close=lambda: None, stop_all=lambda: True))
        controller.responder = SimpleNamespace(_video_service=None)
        self.assertFalse(controller.install_phone_video_source(Capture(), indicator=None))
        self.assertTrue(controller.install_phone_video_source(Capture(), indicator=lambda _active: None))
        self.addCleanup(controller.video_service.close)
        self.assertIs(controller.responder._video_service, controller.video_service)
        self.assertIn('video-v1', controller.identity()['caps'])
        self.assertNotIn('screen-view-v1', controller.identity()['caps'])


if __name__ == '__main__':
    unittest.main()
