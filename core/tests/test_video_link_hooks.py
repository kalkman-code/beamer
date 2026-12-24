"""Video controls use the admitted encrypted link, independently of input ownership."""

import unittest

from core import protocol
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, Machine, entry, wait_for
from core.tests.test_audio_link_hooks import AudioHooks
from core.tests.test_link import Side
from core.tests.test_video_security import state


class VideoHooks(AudioHooks):
    def attach(self, *args, allowed):
        self.allowed = allowed
        super().attach(*args)


@made_up_time.each_test
class VideoLinkTests(unittest.TestCase):
    def connection(self):
        inbound, outbound = VideoHooks(), VideoHooks()
        inbound.may_send = outbound.may_send = lambda _key, _message: True
        caps = list(CAPS) + ['video-v1']
        machine = Machine([entry(B, 'Near', host='untrusted.invalid')], caps=caps)
        machine.responder._video_service = inbound
        machine.start()
        self.addCleanup(machine.stop)
        side = Side(machine)
        identity = side.identity
        side.identity = lambda: identity(caps=caps)
        link = side.link(video_service=outbound)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: inbound.attached and outbound.attached))
        return machine, side, link, inbound, outbound, caps

    def test_controls_traverse_authenticated_tcp_and_close_revokes(self):
        _machine, side, link, inbound, outbound, caps = self.connection()
        session = outbound.attached[0][1]
        source = session.video_session(caps, caps)
        offer = source.offer('locally-selected-display', 'small', 24830, approved=True, safe=True)
        self.assertEqual(outbound.attached[0][3], '127.0.0.1')
        self.assertTrue(outbound.attached[0][5](offer))
        self.assertTrue(wait_for(lambda: inbound.messages))
        self.assertEqual(inbound.messages[0][1], offer)
        reply = state(offer)
        self.assertTrue(inbound.attached[0][5](reply))
        self.assertTrue(wait_for(lambda: outbound.messages))
        self.assertEqual(outbound.messages[0][1], reply)
        self.assertNotIn(reply, side.messages)
        key = inbound.attached[0][0]
        link.stop()
        self.assertTrue(wait_for(lambda: key in inbound.detached))
        self.assertTrue(all(inbound.detached_revoked + outbound.detached_revoked))

    def test_tunnel_secure_endpoint_missing_capability_and_invalid_fields_refuse(self):
        machine, _side, link, _inbound, outbound, _caps = self.connection()
        for attribute in ('via_tunnel', '_secure_endpoint'):
            setattr(link, attribute, True)
            self.assertFalse(link.post({'type': 'video_offer'}))
            link._deal({'type': 'video_offer'}, 0)
            self.assertEqual(outbound.messages, [])
            setattr(link, attribute, False)
        self.assertFalse(link.post({'type': 'video_offer'}))
        self.assertFalse(machine.responder.send(B, {'type': 'video_offer'}))
        link._caps = frozenset()
        self.assertFalse(link.post({'type': 'video_offer'}))

    def test_screen_view_results_require_admission_and_use_the_link_send_path(self):
        machine, _side, link, _inbound, outbound, caps = self.connection()
        from unittest import mock

        caps = caps + ['screen-view-v1']
        link._caps = link._own_caps = frozenset(caps)
        stream = mock.Mock()
        stream.may_send.return_value = True
        link._screen_stream_service = stream
        machine.responder._screen_stream_service = stream
        responder_link = machine.responder._links[B]
        responder_link.caps = responder_link.own_caps = frozenset(caps)
        message = {'type': 'screen_view_result', 'version': 1,
                   'request': 'a' * 32, 'status': 'pending'}
        self.assertTrue(link.post(message))
        stream.may_send.assert_called_once()
        self.assertTrue(machine.responder.send(B, message))
        self.assertEqual(stream.may_send.call_count, 2)

        link._caps = frozenset(caps[:-1])
        responder_link.caps = responder_link.own_caps = frozenset(caps[:-1])
        self.assertFalse(link.post(message))
        self.assertFalse(machine.responder.send(B, message))


if __name__ == '__main__':
    unittest.main()
