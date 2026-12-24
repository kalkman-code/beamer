"""Headless controls share Beamer's paired authenticated TCP connection."""

import unittest

from core import headless_media, protocol
from core.tests import made_up_time
from core.tests.test_audio_link_hooks import AudioHooks
from core.tests.responder_harness import B, CAPS, HERE, Machine, entry, wait_for
from core.tests.test_link import Side
from core.tests.test_headless_media_security import MODE


@made_up_time.each_test
class HeadlessLinkTests(unittest.TestCase):
    def connection(self):
        inbound, outbound = AudioHooks(), AudioHooks()
        caps = list(CAPS) + ['headless_display_v1', 'display_peer_v1', 'displays']
        machine = Machine([entry(B, 'Near', host='untrusted.invalid')], caps=caps)
        machine.responder._headless_service = inbound
        machine.start()
        self.addCleanup(machine.stop)
        side = Side(machine)
        identity = side.identity
        side.identity = lambda: identity(caps=caps)
        try:
            link = side.link(headless_service=outbound)
        except TypeError:
            self.fail('existing paired link has no headless media service hook')
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: inbound.attached and outbound.attached))
        return machine, side, link, inbound, outbound, caps

    def test_controls_traverse_real_encrypted_tcp_and_close_revokes_before_detach(self):
        machine, side, link, inbound, outbound, caps = self.connection()
        session = outbound.attached[0][1]
        source = session.headless_media_session(caps, caps)
        offer = source.offer('mini-display', '66'*16, MODE, '55'*16, 1, 24830,
                             approved=True, safe=True)
        self.assertEqual(outbound.attached[0][2], protocol.id_text(HERE))
        self.assertEqual(inbound.attached[0][3], '127.0.0.1')
        self.assertTrue(outbound.attached[0][5](offer))
        self.assertTrue(wait_for(lambda: inbound.messages))
        self.assertEqual(inbound.messages[0][1], offer)
        state = headless_media.state_message(offer, 1, safe=True, reason='ready')
        self.assertTrue(inbound.attached[0][5](state))
        self.assertTrue(wait_for(lambda: outbound.messages))
        self.assertEqual(outbound.messages[0][1], state)
        self.assertNotIn(state, side.messages)
        key = inbound.attached[0][0]
        link.stop()
        self.assertTrue(wait_for(lambda: key in inbound.detached))
        self.assertTrue(all(inbound.detached_revoked))
        self.assertTrue(all(outbound.detached_revoked))

    def test_tunnel_secure_endpoint_and_non_mutual_capability_fail_closed(self):
        _m, _s, link, _i, outbound, _caps = self.connection()
        for attribute in ('via_tunnel', '_secure_endpoint'):
            setattr(link, attribute, True)
            self.assertFalse(link.post({'type':'headless_offer'}))
            link._deal({'type':'headless_offer'}, 0)
            self.assertEqual(outbound.messages, [])
            setattr(link, attribute, False)
        link._caps = frozenset()
        self.assertFalse(link.post({'type':'headless_offer'}))


if __name__ == '__main__':
    unittest.main()
