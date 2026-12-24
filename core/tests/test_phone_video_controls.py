"""Stop must end an accepted share that began from a phone request."""

import unittest
from unittest import mock

from core.tests import made_up_time
from core.tests.phone_video_fixture import Fixture
from core.tests.test_audio_security import A, B, pair
from core.tests.responder_harness import wait_for


@made_up_time.each_test
class PhoneVideoControlTests(unittest.TestCase):
    def test_stop_ends_sharing_started_from_phone_request(self):
        fixture = Fixture()
        self.addCleanup(fixture.close)
        self.assertTrue(fixture.controller.video_service.handle('synthetic-link', {
            'type': 'screen_view_request', 'version': 1,
            'request': 'b' * 32, 'profile': 'expanded'}))

        self.assertTrue(fixture.model.start(B.hex(), 'first'))
        self.assertTrue(fixture.accept())
        self.assertTrue(fixture.controller.video_service.snapshot()['sharing'])

        fixture.model.stop()

        self.assertFalse(fixture.controller.video_service.snapshot()['sharing'])
        self.assertTrue(wait_for(lambda: fixture.capture.stopped == 1))
        self.assertIn({'type': 'screen_view_result', 'version': 1,
                       'request': 'b' * 32, 'status': 'stopped'}, fixture.messages)

    def test_pending_request_cannot_start_a_different_connected_phone(self):
        fixture = Fixture()
        self.addCleanup(fixture.close)
        other_a, other_b = pair()
        other_id = bytes(range(32, 48))
        other_a.bind_media_peer(A, other_id)
        other_b.bind_media_peer(other_id, A)
        service = fixture.controller.video_service
        self.assertTrue(service.attach('other-link', other_a, other_id.hex(), '127.0.0.1',
            ['video-v1', 'screen-view-v1'], lambda value: fixture.messages.append(value) or True))
        fixture.model._peers = lambda: [
            {'id': B.hex(), 'name': 'Requested phone', 'platform': 'ios'},
            {'id': other_id.hex(), 'name': 'Other phone', 'platform': 'android'},
        ]
        self.assertTrue(service.handle('synthetic-link', {
            'type': 'screen_view_request', 'version': 1,
            'request': 'c' * 32, 'profile': 'expanded'}))

        with mock.patch.object(service, 'start', wraps=service.start) as start:
            self.assertFalse(fixture.model.start(other_id.hex(), 'first'))
            start.assert_not_called()
        self.assertEqual(fixture.capture.prepared, [])
        self.assertEqual(service.request_snapshot(), dict(peer=B.hex(), profile='expanded'))


if __name__ == '__main__':
    unittest.main()
