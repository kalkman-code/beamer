"""Synthetic authenticated iOS sources remain view-only at the desktop boundary."""
import base64
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from core import picture_in_picture as pip, protocol
from core import feature_flags
from core.tests import made_up_time
from core.tests.responder_harness import B, Initiator, Machine, entry, wait_for
from core.tests.test_picture_in_picture import Capture, JPEG


@made_up_time.each_test
@patch.object(feature_flags, "PHONE_FEATURES", True)
@patch.object(feature_flags, "PHONE_VIDEO_ENABLED", True)
class IOSScreenReceiverTests(unittest.TestCase):
    def connect(self, *, platform='ios', caps=(pip.CAPABILITY,)):
        self.states = []
        self.capture = Capture()
        self.service = pip.Service(self.capture, lambda *state: self.states.append(state))
        self.addCleanup(self.service.close)
        self.machine = Machine([entry(B, 'Pocket', platform=platform, port=0,
                                      send=False, allow_drive=False)], caps=['ping_rtt'])
        self.machine.responder._screen_view_service = self.service
        self.machine.start()
        self.addCleanup(self.machine.stop)
        self.phone = Initiator(self.machine)
        self.addCleanup(self.phone.close)
        self.welcome = self.phone.handshake(self.phone.hello(platform=platform, port=0, caps=[*caps, 'ping_rtt']))
        self.assertTrue(wait_for(lambda: B in self.machine.responder.links()))
        self.peer = protocol.id_text(B)

    def barrier(self):
        self.phone.send(protocol.ping_msg(173))
        self.assertIsNotNone(self.phone.expect(protocol.MSG_PING, where=lambda data: data.get('echo') == 173))

    def test_release_phone_cannot_negotiate_or_start_screen_view(self):
        with patch.object(feature_flags, "PHONE_VIDEO_ENABLED", False):
            self.connect()
            self.assertNotIn(pip.CAPABILITY, self.welcome['caps'])
            self.assertFalse(self.service.available(self.peer))
            self.assertFalse(self.machine.responder._screen_allowed(self.machine.responder._links[B]))
            self.assertIsNone(self.service.request(self.peer))

    def test_ios_port_zero_source_negotiates_and_receives_request_before_live_frames(self):
        self.connect()
        self.assertIn(pip.CAPABILITY, self.welcome['caps'])
        self.assertTrue(wait_for(lambda: self.service.available(self.peer)))
        request = self.service.request(self.peer)
        self.assertIsNotNone(request)
        message = self.phone._claim(lambda value: value.get('type') == pip.MESSAGE, 2)
        self.assertEqual(message, dict(type=pip.MESSAGE, action='request', request=request))
        frame = dict(type=pip.MESSAGE, action='frame', request=request, width=1, height=1,
                     data=base64.b64encode(JPEG).decode('ascii'))
        self.phone.send(frame)
        self.barrier()
        self.assertFalse(any(state[1] == 'frame' for state in self.states))
        self.phone.send(dict(type=pip.MESSAGE, action='status', request=request, status='live'))
        self.phone.send(frame)
        self.assertTrue(wait_for(lambda: any(state[1] == 'frame' for state in self.states)))
        self.assertIsNone(self.capture.approve)
        self.assertEqual(self.machine.injected(), [])
        self.service.cancel(self.peer)
        stop = self.phone._claim(lambda value: value.get('type') == pip.MESSAGE, 2)
        self.assertEqual(stop, dict(type=pip.MESSAGE, action='stop', request=request))
        self.phone.send(frame)
        self.barrier()
        self.assertEqual(sum(state[1] == 'frame' for state in self.states), 1)

    def test_phone_cannot_request_desktop_capture_or_gain_input_from_screen_messages(self):
        self.connect()
        self.assertTrue(wait_for(lambda: self.service.available(self.peer)))
        self.phone.send(dict(type=pip.MESSAGE, action='request', request='1' * 32))
        self.phone.take()
        self.phone.key('keydown', 'a')
        self.barrier()
        self.assertIsNone(self.capture.approve)
        self.assertFalse(self.service.consent_pending.is_set())
        self.assertFalse(self.service.needs_tick())
        self.assertEqual(self.machine.injected(), [])

    def test_production_swift_encrypted_frame_reaches_desktop_viewer(self):
        self.connect()
        self.assertTrue(wait_for(lambda: self.service.available(self.peer)))
        request = self.service.request(self.peer)
        self.assertIsNotNone(request)
        self.phone._claim(lambda value: value.get('type') == pip.MESSAGE, 2)
        # Exported after real CI/ImageIO encoding and the Swift encrypted transport round trip.
        frame = json.loads((Path(__file__).parent / 'fixtures/swift-screen-stills.json').read_text())
        frame['request'] = request
        self.phone.send(dict(type=pip.MESSAGE, action='status', request=request, status='live'))
        self.phone.send(frame)
        self.assertTrue(wait_for(lambda: any(state[1] == 'frame' for state in self.states)))
        image = next(state[2] for state in self.states if state[1] == 'frame')
        self.assertEqual((image.width, image.height, image.codec), (443, 959, 'jpeg'))
        self.assertEqual(image.data, base64.b64decode(frame['data'], validate=True))
        self.assertEqual(self.machine.injected(), [])
        self.phone.close()
        self.assertTrue(wait_for(lambda: any(state[1] == 'stopped' for state in self.states)))

    def test_android_source_and_ios_without_capability_stay_unavailable(self):
        for platform, caps in [('android', (pip.CAPABILITY,)), ('ios', ())]:
            with self.subTest(platform=platform, caps=caps):
                self.connect(platform=platform, caps=caps)
                self.assertNotIn(pip.CAPABILITY, self.welcome['caps'])
                self.assertFalse(self.service.available(self.peer))
                self.assertIsNone(self.service.request(self.peer))

    def test_unpair_and_replaced_link_revoke_source_admission(self):
        self.connect()
        self.assertTrue(wait_for(lambda: self.service.available(self.peer)))
        link = self.machine.responder._links[B]
        self.assertTrue(self.machine.responder._screen_allowed(link))
        self.machine.settings.peer(self.peer)['in_use'] = False
        self.assertFalse(self.machine.responder._screen_allowed(link))
        self.machine.settings.peer(self.peer)['in_use'] = True
        self.machine.responder._links.pop(B)
        try:
            self.assertFalse(self.machine.responder._screen_allowed(link))
        finally:
            self.machine.responder._links[B] = link
