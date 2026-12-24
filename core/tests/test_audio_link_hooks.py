"""Audio gets authenticated sessions and the TCP peer address, never announced hosts."""

import unittest
from unittest import mock

from core import protocol
from core.tests import made_up_time
from core.tests.responder_harness import B, C, CAPS, HERE, TOKENS, Machine, entry, reset_receiver_cursor, wait_for
from core.tests.test_link import Side


class AudioHooks:
    def __init__(self):
        self.attached = []
        self.detached = []
        self.detached_revoked = []
        self.messages = []

    def attach(self, key, session, peer_id, peer_host, peer_caps, post, *, local_host=''):
        self.attached.append((key, session, peer_id, peer_host, peer_caps, post, local_host))

    def detach(self, key):
        self.detached.append(key)
        for attached in self.attached:
            if attached[0] is key:
                self.detached_revoked.append(attached[1]._media_revoked)

    def handle(self, key, message):
        self.messages.append((key, message))


@made_up_time.each_test
class AudioLinkHookTests(unittest.TestCase):
    def connection(self, *, own_refusal=True, peer_refusal=True):
        inbound, outbound = AudioHooks(), AudioHooks()
        peer_caps = list(CAPS) + ["audio_follow_v1"]
        own_caps = list(CAPS) + ["audio_follow_v1"]
        if peer_refusal:
            peer_caps.append("audio_refusal_v1")
        if own_refusal:
            own_caps.append("audio_refusal_v1")
        machine = Machine([entry(B, "Near", host="untrusted.invalid")],
                          caps=peer_caps)
        machine.responder._audio_service = inbound
        machine.start()
        self.addCleanup(machine.stop)
        side = Side(machine)
        identity = side.identity
        side.identity = lambda: identity(caps=own_caps)
        link = side.link(audio_service=outbound)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: inbound.attached and outbound.attached))
        return machine, side, link, inbound, outbound

    def test_attach_uses_authenticated_ids_sessions_and_socket_peer(self):
        _machine, _side, link, inbound, outbound = self.connection()
        self.assertIs(outbound.attached[0][0], link)
        self.assertIs(outbound.attached[0][1], link._session)
        self.assertEqual(outbound.attached[0][2], protocol.id_text(HERE))
        self.assertEqual(inbound.attached[0][2], protocol.id_text(B))
        self.assertEqual(outbound.attached[0][3], "127.0.0.1")
        self.assertEqual(inbound.attached[0][3], "127.0.0.1")
        self.assertEqual(outbound.attached[0][6], "127.0.0.1")
        self.assertEqual(inbound.attached[0][6], "127.0.0.1")
        self.assertIn("audio_follow_v1", outbound.attached[0][4])
        self.assertIn("audio_refusal_v1", outbound.attached[0][4])
        self.assertIn("audio_refusal_v1", inbound.attached[0][4])

    def test_refusal_capability_must_be_mutual_on_inbound_and_outbound_links(self):
        _machine, _side, _link, inbound, outbound = self.connection(own_refusal=False)
        self.assertNotIn("audio_refusal_v1", outbound.attached[0][4])
        self.assertNotIn("audio_refusal_v1", inbound.attached[0][4])

    def test_controls_use_existing_authenticated_outboxes_both_ways(self):
        _machine, side, _link, inbound, outbound = self.connection()
        outgoing = {"type": "audio_mute", "version": 1, "muted": True}
        incoming = {"type": "audio_stop", "version": 1}
        self.assertTrue(outbound.attached[0][5](outgoing))
        self.assertTrue(inbound.attached[0][5](incoming))
        self.assertTrue(wait_for(lambda: inbound.messages and outbound.messages))
        self.assertEqual(inbound.messages[0][1], outgoing)
        self.assertEqual(outbound.messages[0][1], incoming)
        self.assertNotIn(incoming, side.messages)

    def test_readiness_and_highlight_use_the_same_authenticated_outboxes(self):
        _machine, side, _link, inbound, outbound = self.connection()
        status = dict(type='audio_follows_status', version=1, control_route=1,
                      sequence=1, row='mic', state='blocked', reason='virtual_mic_missing')
        highlight = dict(type='audio_follows_highlight', version=1, control_route=1,
                         sequence=1, row='mic', reason='virtual_mic_missing')
        self.assertTrue(inbound.attached[0][5](status))
        self.assertTrue(outbound.attached[0][5](highlight))
        self.assertTrue(wait_for(lambda: inbound.messages and outbound.messages))
        self.assertEqual(outbound.messages[0][1], status)
        self.assertEqual(inbound.messages[0][1], highlight)
        self.assertNotIn(status, side.messages)

    def test_close_detaches_both_authenticated_sessions(self):
        _machine, _side, link, inbound, outbound = self.connection()
        key = inbound.attached[0][0]
        link.stop()
        self.assertTrue(wait_for(lambda: key in inbound.detached))
        self.assertIn(link, outbound.detached)
        self.assertTrue(all(inbound.detached_revoked))
        self.assertTrue(all(outbound.detached_revoked))

    def test_ended_responder_link_cannot_dispatch_audio(self):
        machine, _side, _link, inbound, _outbound = self.connection()
        stale = reset_receiver_cursor(mock.Mock(peer_id=B, name="Old"))
        stale.closed.is_set.return_value = False
        with self.assertNoLogs("core.receiver", level="ERROR"):
            machine.responder._dispatch(stale, {"type": "audio_offer"})
        self.assertEqual(inbound.messages, [])

    def test_tunnel_and_secure_desktop_do_not_dispatch_audio(self):
        _machine, _side, link, _inbound, outbound = self.connection()
        for attribute in ("via_tunnel", "_secure_endpoint"):
            with self.subTest(attribute=attribute):
                setattr(link, attribute, True)
                link._deal({"type": "audio_offer"}, 0)
                self.assertEqual(outbound.messages, [])
                setattr(link, attribute, False)

    def test_confirmed_crossing_explains_unavailable_audio_on_the_controller(self):
        _machine, _side, link, _inbound, outbound = self.connection()
        outbound.confirm_control = mock.Mock(return_value=False)
        outbound.report_audio_problem = mock.Mock()
        for field, value, reason in (('via_tunnel', True, 'indirect'), ('_secure_endpoint', True, 'secure'),
                                     ('_caps', frozenset(), 'unsupported'), ('_own_caps', frozenset(), 'missing')):
            with self.subTest(field=field), mock.patch.object(link, field, value):
                link.confirm_audio_control(1)
                outbound.report_audio_problem.assert_called_once_with(link.peer_id, reason)
                outbound.report_audio_problem.reset_mock()
        link.confirm_audio_control(1)
        outbound.report_audio_problem.assert_not_called()

    def test_peer_identity_refusal_never_attaches_audio(self):
        inbound, outbound = AudioHooks(), AudioHooks()
        machine = Machine([entry(B, "Near")])
        machine.responder._audio_service = inbound
        machine.start()
        self.addCleanup(machine.stop)
        side = Side(machine, own=C, token=TOKENS[B])
        link = side.link(audio_service=outbound)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: link.kind == "wrong_id"))
        self.assertEqual(inbound.attached, [])
        self.assertEqual(outbound.attached, [])


if __name__ == "__main__":
    unittest.main()
