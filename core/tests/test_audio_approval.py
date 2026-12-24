"""Approval negotiation without native audio or desktop settings."""

from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import protocol
from core.audio_approval import APPROVAL_TIMEOUT, AudioApprovals, approval_store
from core.audio_page_model import activate_audio_approval, approval_countdown
from core.audio_product import CAPABILITY
from core.audio_service import AudioService
from core.tests import made_up_time, test_link
from core.tests.test_audio_security import A, B, C, TOKEN, pair

APPROVAL = protocol.AUDIO_APPROVAL_CAPABILITY
A_ID, B_ID, C_ID = map(protocol.id_text, (A, B, C))


@made_up_time.each_test
class AudioApprovalTests(unittest.TestCase):
    def setUp(self):
        self.a, self.b = AudioApprovals(), AudioApprovals()
        self.connect()

    def connect(self, own=A, peer=B, token=TOKEN):
        self.sa, self.sb = pair(token)
        self.sa.bind_media_peer(own, peer)
        self.sb.bind_media_peer(peer, own)
        self.to_b, self.to_a = deque(), deque()

        def post(queue, session):
            def enqueue(message):
                queue.append(session.seal(message)[4:])
                return True
            return enqueue

        self.a.attach('a', self.sa, post(self.to_b, self.sa))
        self.b.attach('b', self.sb, post(self.to_a, self.sb))

    def deliver_a(self):
        return self.a.handle('a', self.sa.open(self.to_a.popleft()))

    def deliver_b(self):
        return self.b.handle('b', self.sb.open(self.to_b.popleft()))

    def test_approval_requires_ack_and_revoke_matches_grant(self):
        self.assertTrue(self.a.request(B_ID))
        request = self.a.snapshot(B_ID).request
        self.assertTrue(self.deliver_b())
        self.assertEqual(self.b.snapshot(A_ID).state, 'incoming')
        self.assertTrue(self.b.respond(A_ID, request, allow=True))
        self.assertEqual(self.b.snapshot(A_ID).state, 'confirming')
        self.assertTrue(self.deliver_a())
        self.assertIsNone(self.a.snapshot(B_ID).grant)
        self.assertIsNone(self.a.active_grant("a"))
        self.assertTrue(self.deliver_b())
        self.assertIsNone(self.b.active_grant("b"))
        self.assertTrue(self.deliver_a())
        self.assertTrue(self.deliver_b())
        self.assertEqual(self.a.active_grant("a"), request)
        self.assertEqual(self.b.active_grant("b"), request)
        self.assertTrue(self.a.revoke(B_ID))
        revoke = self.sb.open(self.to_b.popleft())
        self.assertFalse(self.b.handle('b', dict(revoke, request=C_ID)))
        self.assertEqual(self.b.snapshot(A_ID).grant, request)
        self.assertTrue(self.b.handle('b', revoke))
        self.assertEqual(self.b.snapshot(A_ID).state, 'off')

    def test_cancel_discards_late_accept_and_duplicate_request(self):
        self.assertTrue(self.a.request(B_ID))
        incoming = self.sb.open(self.to_b.popleft())
        self.assertTrue(self.b.handle('b', incoming))
        self.assertFalse(self.b.handle('b', incoming))
        self.assertTrue(self.b.respond(A_ID, incoming['request'], allow=True))
        self.assertTrue(self.a.cancel(B_ID, incoming['request']))
        self.assertFalse(self.deliver_a())
        self.assertTrue(self.deliver_b())
        self.assertFalse(self.b.handle('b', incoming))
        self.assertEqual(self.a.snapshot(B_ID).state, 'off')
        self.assertEqual(self.b.snapshot(A_ID).state, 'off')

    def test_incoming_approval_times_out_as_expired_not_declined(self):
        with patch('core.audio_approval.monotonic', return_value=100) as clock, \
                self.assertLogs('core.audio_approval', level='INFO') as logs:
            self.assertTrue(self.a.request(B_ID))
            self.assertTrue(self.deliver_b())
            pending = self.b.snapshot(A_ID)
            self.assertEqual(pending.expires_at, 120)
            self.assertEqual(approval_countdown(pending.expires_at, now=100), 'Expires in 0:20')
            self.assertEqual(approval_countdown(pending.expires_at, now=119.1), 'Expires in 0:01')
            clock.return_value = 120
            self.assertFalse(self.b.respond(A_ID, pending.request, allow=True))
            self.assertFalse(activate_audio_approval(SimpleNamespace(approvals=self.b), A_ID, pending.request,
                                                    lambda: self.fail('opened stale request'), allow=True))
            self.assertEqual(self.b.refresh(), [A_ID])
            self.assertFalse(self.b.refresh())
            wire = self.sa.open(self.to_a.popleft())
            self.assertEqual(wire['type'], 'audio_approval_expired')
            self.assertTrue(self.a.handle('a', wire))
            self.assertEqual(self.a.snapshot(B_ID).state, 'expired')
            self.assertEqual(self.b.snapshot(A_ID).state, 'off')
            self.assertTrue(self.a.request(B_ID))
            self.assertNotEqual(self.a.snapshot(B_ID).request, pending.request)
        joined = '\n'.join(logs.output)
        self.assertIn('Audio approval request sent:', joined)
        self.assertIn('Audio approval request received:', joined)
        self.assertIn('Audio approval expired:', joined)
        self.assertIn('Audio approval expired by peer:', joined)

    def test_unanswered_outgoing_request_can_still_be_retried(self):
        with patch('core.audio_approval.monotonic', return_value=100) as clock:
            self.assertTrue(self.a.request(B_ID))
            pending = self.a.snapshot(B_ID)
            self.assertEqual(pending.expires_at, 100 + APPROVAL_TIMEOUT)
            clock.return_value = pending.expires_at
            self.assertEqual(self.a.snapshot(B_ID).state, 'expired')
            self.assertFalse(self.a.request(B_ID, expired_request=C_ID))
            self.assertTrue(self.a.request(B_ID, expired_request=pending.request))
            self.assertNotEqual(self.a.snapshot(B_ID).request, pending.request)

    def test_decline_requires_explicit_retry_and_new_request(self):
        self.assertTrue(self.a.request(B_ID))
        first = self.a.snapshot(B_ID).request
        self.assertTrue(self.deliver_b())
        self.assertTrue(self.b.respond(A_ID, first, allow=False))
        self.assertTrue(self.deliver_a())
        self.assertEqual(self.a.snapshot(B_ID).state, 'declined')
        self.assertFalse(self.to_b)
        self.assertTrue(self.a.request(B_ID))
        second = self.a.snapshot(B_ID).request
        self.assertNotEqual(first, second)
        self.assertTrue(self.deliver_b())
        self.assertFalse(self.b.respond(A_ID, first, allow=True))
        self.assertTrue(self.b.respond(A_ID, second, allow=True))

    def test_simultaneous_requests_converge_on_one_grant(self):
        self.assertTrue(self.a.request(B_ID))
        self.assertTrue(self.b.request(A_ID))
        winning_request = self.a.snapshot(B_ID).request
        self.assertTrue(self.deliver_b())
        self.assertFalse(self.deliver_a())
        self.assertTrue(self.deliver_a())
        self.assertTrue(self.deliver_b())
        self.assertTrue(self.deliver_a())
        self.assertTrue(self.deliver_b())
        self.assertEqual(self.a.snapshot(B_ID).grant, winning_request)
        self.assertEqual(self.b.snapshot(A_ID).grant, winning_request)

    def test_cancel_simultaneous_request_even_after_peer_queued_ack(self):
        self.assertTrue(self.a.request(B_ID))
        self.assertTrue(self.b.request(A_ID))
        local_request = self.b.snapshot(A_ID).request
        self.assertTrue(self.deliver_b())
        self.assertFalse(self.deliver_a())
        self.assertTrue(self.deliver_a())
        self.assertEqual(self.a.snapshot(B_ID).state, 'confirming')
        self.assertEqual(self.b.snapshot(A_ID).request, local_request)
        self.assertTrue(self.b.cancel(A_ID, local_request))
        self.assertFalse(self.deliver_b())
        self.assertTrue(self.deliver_a())
        self.assertEqual(self.a.snapshot(B_ID).state, 'off')
        self.assertEqual(self.b.snapshot(A_ID).state, 'off')

    def test_simultaneous_requests_on_crossed_connections(self):
        a2, b2 = pair()
        a2.bind_media_peer(A, B)
        b2.bind_media_peer(B, A)
        second_frames = deque()
        self.b.detach('b')
        self.b.attach('b2', b2, lambda message: second_frames.append(b2.seal(message)[4:]) or True)
        self.b.attach('b', self.sb, lambda message: self.to_a.append(self.sb.seal(message)[4:]) or True)
        self.a.attach('a2', a2, lambda _: True)
        self.assertTrue(self.a.request(B_ID))
        self.assertTrue(self.b.request(A_ID))
        self.assertFalse(self.a.handle('a2', a2.open(second_frames.popleft())))
        winning_request = self.a.snapshot(B_ID).request
        self.assertTrue(self.deliver_b())
        self.assertTrue(self.deliver_a())
        self.assertTrue(self.deliver_b())
        self.assertTrue(self.deliver_a())
        self.assertTrue(self.deliver_b())
        self.assertEqual(self.a.snapshot(B_ID).grant, winning_request)
        self.assertEqual(self.b.snapshot(A_ID).grant, winning_request)

    def test_rejected_scope_and_wrong_source_or_destination(self):
        self.assertTrue(self.a.request(B_ID))
        incoming = self.sb.open(self.to_b.popleft())
        for changes in ({'version': True}, {'version': 2}, {'scope': 'sound'},
                        {'source': C_ID}, {'destination': C_ID}, {'request': ''},
                        {'unexpected': True}):
            self.assertFalse(self.b.handle('b', dict(incoming, **changes)))
        self.assertTrue(self.b.handle('b', incoming))
        self.sb.revoke_media()
        self.assertFalse(self.b.respond(A_ID, incoming['request'], allow=True))
        self.b.detach('b')
        self.assertEqual(self.b.snapshot(A_ID).state, 'off')

    def durable(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store_a = approval_store(Path(temp.name) / 'a.json')
        self.store_b = approval_store(Path(temp.name) / 'b.json')
        self.restart()

    def restart(self):
        self.a = AudioApprovals(self.store_a)
        self.b = AudioApprovals(self.store_b)
        self.connect()

    def begin_approval(self):
        self.assertTrue(self.a.request(B_ID))
        request = self.a.snapshot(B_ID).request
        self.assertTrue(self.deliver_b())
        self.assertTrue(self.b.respond(A_ID, request, allow=True))
        self.assertTrue(self.deliver_a())
        return request

    def approve(self):
        grant = self.begin_approval()
        self.assertTrue(self.deliver_b())
        self.assertTrue(self.deliver_a())
        self.assertTrue(self.deliver_b())
        return grant

    def test_not_now_survives_restart_but_new_pairing_can_offer_again(self):
        self.durable()
        self.assertTrue(self.a.dismiss_first_visit(B_ID))
        self.assertFalse(self.to_b)
        self.restart()
        self.assertEqual(self.a.snapshot(B_ID).state, 'dismissed')
        self.assertIsNone(self.a.active_grant('a'))
        self.assertFalse(self.to_b)
        self.a.retain_pairs(A_ID, [])
        self.assertEqual(self.a.snapshot(B_ID).state, 'off')

    def test_grant_and_disabled_mode_survive_restart_and_reenable(self):
        self.durable()
        grant = self.approve()
        self.assertTrue(self.a.set_mode(B_ID, 'manual'))
        self.assertIsNone(self.a.active_grant('a'))
        self.assertTrue(self.deliver_b())
        self.assertIsNone(self.b.active_grant('b'))
        self.restart()
        self.assertEqual(self.a.snapshot(B_ID).mode, 'manual')
        self.assertEqual(self.a.snapshot(B_ID).grant, grant)
        self.assertIsNone(self.b.active_grant('b'))
        self.assertTrue(self.deliver_b())
        self.assertTrue(self.deliver_a())
        self.assertIsNone(self.b.active_grant('b'))
        self.assertTrue(self.a.set_mode(B_ID, 'automatic'))
        self.assertEqual(self.a.active_grant('a'), grant)
        self.assertTrue(self.deliver_b())
        self.assertEqual(self.b.active_grant('b'), grant)

    def test_lost_ack_leaves_neither_side_authorised_and_allows_fresh_request(self):
        self.durable()
        grant = self.begin_approval()
        self.assertIsNone(self.a.active_grant('a'))
        self.assertEqual(self.store_a.load()['pairs'][B_ID]['state'], 'provisional')
        self.assertEqual(self.store_b.load(), {})
        self.restart()  # Lose the queued ACK and the responder's unacknowledged prompt.
        self.assertIsNone(self.a.active_grant('a'))
        self.assertFalse(self.deliver_b())  # The responder reports the grant absent.
        self.assertTrue(self.deliver_a())
        self.assertIsNone(self.a.active_grant('a'))
        self.assertEqual(self.a.snapshot(B_ID).state, 'off')
        self.assertTrue(self.a.request(B_ID))
        self.assertNotEqual(self.a.snapshot(B_ID).request, grant)

    def test_lost_confirmation_reconciles_only_the_matching_grant(self):
        self.durable()
        grant = self.begin_approval()
        self.assertTrue(self.deliver_b())
        self.assertIsNone(self.a.active_grant('a'))
        self.assertIsNone(self.b.active_grant('b'))
        self.restart()  # The responder committed the grant, but its sync did not arrive.
        self.assertTrue(self.deliver_b())
        self.assertTrue(self.deliver_a())
        self.assertTrue(self.deliver_b())
        self.assertEqual(self.a.active_grant('a'), grant)
        self.assertEqual(self.b.active_grant('b'), grant)

    def test_offline_revoke_survives_lost_notice_and_restarts(self):
        self.durable()
        self.approve()
        self.a.detach('a')
        self.b.detach('b')
        self.assertTrue(self.a.revoke(B_ID))
        self.restart()
        self.assertIsNone(self.b.active_grant('b'))
        self.restart()  # Lose the first revoke before any message is delivered.
        self.assertTrue(self.deliver_b())
        self.assertTrue(self.deliver_a())
        self.assertIsNone(self.a.active_grant('a'))
        self.assertIsNone(self.b.active_grant('b'))
        self.assertEqual(self.b.snapshot(A_ID).state, 'off')
        self.assertTrue(self.a.request(B_ID))

    def test_unpair_removes_the_grant_and_mode_from_disk(self):
        self.durable()
        self.approve()
        self.a.retain_pairs(A_ID, [])
        self.assertIsNone(self.a.active_grant('a'))
        self.assertEqual(self.store_a.load()['pairs'], {})
        self.assertEqual(AudioApprovals(self.store_a).snapshot(B_ID).state, 'off')
        self.assertFalse(self.a.attach('a2', self.sa, lambda _: True))

    def test_changed_scope_pairing_key_or_machine_needs_fresh_approval(self):
        self.durable()
        self.approve()
        remote = self.b
        self.restart()
        self.b = AudioApprovals()
        self.connect(token=protocol.id_text(b'x' * 32))
        self.assertFalse(self.to_b)
        self.assertEqual(self.a.snapshot(B_ID).state, 'off')
        self.assertIsNone(self.a.active_grant('a'))
        self.b = remote
        self.connect(own=C)
        self.assertEqual(self.a.snapshot(B_ID).state, 'off')
        self.assertIsNone(self.a.active_grant('a'))
        saved = self.store_a.load()
        self.store_a.save(dict(saved, scope='sound_only'))
        self.assertEqual(AudioApprovals(self.store_a).snapshot(B_ID).state, 'off')

    def test_agreement_is_checked_on_each_new_link(self):
        self.durable()
        grant = self.approve()
        a2, b2 = pair()
        a2.bind_media_peer(A, B)
        b2.bind_media_peer(B, A)
        to_a, to_b = deque(), deque()
        self.a.attach('a2', a2, lambda message: to_b.append(message) or True)
        self.b.attach('b2', b2, lambda message: to_a.append(message) or True)
        self.assertEqual(self.a.active_grant('a'), grant)
        self.assertIsNone(self.a.active_grant('a2'))
        self.assertTrue(self.a.handle('a2', to_a.popleft()))
        self.sa.revoke_media()
        self.assertIsNone(self.a.active_grant('a'))
        self.assertEqual(self.a.active_grant('a2'), grant)

    def test_recipient_can_switch_to_manual_before_acknowledgement(self):
        self.durable()
        self.begin_approval()
        self.assertTrue(self.b.set_mode(A_ID, 'manual'))
        self.assertFalse(self.deliver_b())
        self.assertTrue(self.deliver_a())
        self.assertEqual(self.a.snapshot(B_ID).state, 'off')
        self.assertEqual(self.b.snapshot(A_ID).state, 'off')
        self.assertIsNone(self.a.active_grant('a'))
        self.assertIsNone(self.b.active_grant('b'))

    def test_mode_and_revoke_fail_closed_while_journal_write_is_retried(self):
        self.durable()
        self.approve()
        with patch.object(self.store_a, 'save', side_effect=OSError), self.assertLogs('core.audio_approval'):
            self.assertTrue(self.a.set_mode(B_ID, 'manual'))
            self.assertTrue(self.a.snapshot(B_ID).save_pending)
            self.assertIsNone(self.a.active_grant('a'))
            self.assertTrue(self.deliver_b())
            self.assertIsNone(self.b.active_grant('b'))
            self.assertFalse(self.a.set_mode(B_ID, 'automatic'))
            self.assertTrue(self.a.revoke(B_ID))
            self.assertTrue(self.a.snapshot(B_ID).save_pending)
            self.assertTrue(self.deliver_b())
            self.assertEqual(self.b.snapshot(A_ID).state, 'off')
        with patch('core.audio_approval.monotonic', return_value=float('inf')):
            self.a.refresh()
        self.assertFalse(self.a.snapshot(B_ID).save_pending)
        self.assertEqual(self.store_a.load()['pairs'][B_ID]['state'], 'revoked')

    def test_failed_unpair_write_cannot_reuse_an_old_grant(self):
        self.durable()
        self.approve()
        with patch.object(self.store_a, 'save', side_effect=OSError), self.assertLogs('core.audio_approval'):
            self.a.retain_pairs(A_ID, [])
            self.assertTrue(self.a.snapshot(B_ID).save_pending)
            self.assertFalse(self.a.attach('a2', self.sa, lambda _: True))
            self.a.retain_pairs(A_ID, [{'id': B_ID, 'token': TOKEN}])
            self.assertTrue(self.a.attach('a2', self.sa, lambda _: True))
            self.assertEqual(self.a.snapshot(B_ID).state, 'off')
        with patch('core.audio_approval.monotonic', return_value=float('inf')):
            self.a.refresh()
        self.assertEqual(self.store_a.load()['pairs'], {})

    def test_new_to_old_peer_compatibility_for_expired_and_permission_needed(self):
        old_types = frozenset(
            'audio_approval_' + kind for kind in (
                'request', 'accept', 'decline', 'cancel', 'ack', 'revoke', 'sync', 'disabled', 'check', 'missing'
            )
        )
        with patch('core.audio_approval.monotonic', return_value=100) as clock:
            self.assertTrue(self.a.request(B_ID))
            request = self.a.snapshot(B_ID).request
            self.assertTrue(self.deliver_b())
            clock.return_value = 120
            self.assertEqual(self.b.refresh(), [A_ID])
            expired_msg = self.sa.open(self.to_a.popleft())
            self.assertEqual(expired_msg['type'], 'audio_approval_expired')
            perm_msg = dict(expired_msg, type='audio_approval_permission_needed')
            with patch('core.protocol.AUDIO_APPROVAL_TYPES', old_types):
                self.assertIsNone(protocol.read_audio_approval(expired_msg))
                self.assertIsNone(protocol.read_audio_approval(perm_msg))
                self.assertFalse(self.a.handle('a', expired_msg))
                self.assertFalse(self.a.handle('a', perm_msg))
            self.assertEqual(self.a.snapshot(B_ID).state, 'waiting')
            self.assertEqual(self.a.snapshot(B_ID).request, request)
            self.assertIsNone(self.a.active_grant('a'))

    def test_old_to_new_peer_compatibility_preserves_decline(self):
        self.assertTrue(self.a.request(B_ID))
        request = self.a.snapshot(B_ID).request
        self.assertTrue(self.deliver_b())
        old_decline = {
            'type': 'audio_approval_decline',
            'version': 1,
            'scope': protocol.AUDIO_APPROVAL_SCOPE,
            'source': B_ID,
            'destination': A_ID,
            'request': request,
        }
        with self.assertLogs('core.audio_approval', level='INFO') as logs:
            self.assertTrue(self.a.handle('a', old_decline))
        self.assertEqual(self.a.snapshot(B_ID).state, 'declined')
        self.assertIsNone(self.a.active_grant('a'))
        self.assertIn('decision=decline', '\n'.join(logs.output))

    def test_deferred_prompt_does_not_start_20s_timer_until_unlocked(self):
        visible = [(False, 'locked_session')]
        self.b = AudioApprovals(prompt_visibility=lambda: visible[0])
        self.connect()
        with patch('core.audio_approval.monotonic', return_value=100) as clock, \
                self.assertLogs('core.audio_approval', level='INFO') as logs:
            self.assertTrue(self.a.request(B_ID))
            self.assertTrue(self.deliver_b())
            pending = self.b.snapshot(A_ID)
            self.assertEqual(pending.state, 'incoming')
            self.assertIsNone(pending.expires_at)
            # After 25 s while still locked, it must not have silently timed out.
            clock.return_value = 125
            self.assertEqual(self.b.refresh(), [])
            self.assertEqual(self.b.snapshot(A_ID).state, 'incoming')
            # Session unlocks: prompt is shown and gets a fresh 20 s timer.
            visible[0] = (True, '')
            deadline = self.b.mark_prompt_shown(A_ID, pending.request)
            self.assertEqual(deadline, 145)
            self.assertEqual(self.b.snapshot(A_ID).expires_at, 145)
            self.assertTrue(self.b.respond(A_ID, pending.request, allow=True))
        joined = '\n'.join(logs.output)
        self.assertIn('deferred_reason=locked_session', joined)
        self.assertIn('decision=allow', joined)

    def test_unshowable_prompt_expires_with_reason_in_log(self):
        self.b = AudioApprovals(prompt_visibility=lambda: (False, 'no_window_server'))
        self.connect()
        with patch('core.audio_approval.monotonic', return_value=100), \
                self.assertLogs('core.audio_approval', level='INFO') as logs:
            self.assertTrue(self.a.request(B_ID))
            self.assertTrue(self.deliver_b())
            self.assertEqual(self.b.refresh(), [A_ID])
            wire = self.sa.open(self.to_a.popleft())
            self.assertEqual(wire['type'], 'audio_approval_expired')
            self.assertTrue(self.a.handle('a', wire))
            self.assertEqual(self.a.snapshot(B_ID).state, 'expired')
        joined = '\n'.join(logs.output)
        self.assertIn('reason=no_window_server', joined)

    def test_mac_not_determined_permission_reports_permission_needed_without_decline(self):
        self.b = AudioApprovals(local_permission_check=lambda: 'not_determined')
        self.connect()
        with self.assertLogs('core.audio_approval', level='INFO') as logs:
            self.assertTrue(self.a.request(B_ID))
            self.assertTrue(self.deliver_b())
            self.assertEqual(self.b.snapshot(A_ID).state, 'off')
            wire = self.sa.open(self.to_a.popleft())
            self.assertEqual(wire['type'], 'audio_approval_permission_needed')
            self.assertTrue(self.a.handle('a', wire))
            self.assertEqual(self.a.snapshot(B_ID).state, 'permission_needed')
            # Requester can retry once permission is granted.
            self.assertTrue(self.a.request(B_ID))
        joined = '\n'.join(logs.output)
        self.assertIn('action=permission_needed', joined)
        self.assertIn('needs permission on peer', joined)

    def test_extended_desktop_capability_preserves_legacy_offer(self):
        caps = [*test_link.CAPS, CAPABILITY]
        for platform in ('macos', 'windows', 'linux'):
            with self.subTest(platform=platform):
                legacy = protocol.caps_for_peer(caps, platform)
                self.assertEqual(protocol.caps_for_peer([*caps, APPROVAL], platform), legacy)
                self.assertEqual(protocol.caps_for_peer([*caps, APPROVAL], platform, extended=True),
                                 [*protocol.caps_for_peer(caps, platform, extended=True), APPROVAL])
        for platform in ('ios', 'android'):
            self.assertNotIn(APPROVAL, protocol.caps_for_peer([*caps, APPROVAL], platform, extended=True))


@made_up_time.each_test
class AudioApprovalLinkTests(unittest.TestCase):
    def connected(self, *, legacy=False):
        def service():
            with patch('core.audio_service.library_path', return_value='synthetic-test-codec'):
                item = AudioService(adapter=object(), feature_enabled=True)
            self.addCleanup(item.close)
            return item

        near, far = service(), service()
        manual = (*test_link.CAPS, CAPABILITY)
        current = (*manual, APPROVAL)
        machine = test_link.machine_with_peer(caps=manual if legacy else current)
        self.addCleanup(machine.stop)
        machine.responder._audio_service = far
        side = test_link.Side(machine)
        side.identity = lambda: test_link.Side.identity(side, caps=list(current))
        link = side.link(audio_service=near)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(test_link.wait_for(lambda: bool(near.links) and bool(far.links)))
        return near, far, protocol.id_text(machine.own), protocol.id_text(side.own)

    def test_approval_messages_round_trip_on_the_real_link(self):
        near, far, far_id, near_id = self.connected()
        self.assertTrue(near.approvals.request(far_id))
        self.assertTrue(test_link.wait_for(lambda: far.approvals.snapshot(near_id).state == 'incoming'))
        request = far.approvals.snapshot(near_id).request
        self.assertTrue(far.approvals.respond(near_id, request, allow=True))
        self.assertTrue(test_link.wait_for(lambda: far.approvals.snapshot(near_id).grant == request))
        self.assertTrue(test_link.wait_for(lambda: near.approvals.snapshot(far_id).grant == request))
        self.assertTrue(far.approvals.revoke(near_id))
        self.assertTrue(test_link.wait_for(lambda: near.approvals.snapshot(far_id).state == 'off'))

    def test_old_desktop_still_attaches_for_manual_audio(self):
        near, far, far_id, near_id = self.connected(legacy=True)
        self.assertFalse(near.approvals.supports(far_id))
        self.assertFalse(far.approvals.supports(near_id))
        self.assertFalse(near.approvals.request(far_id))


if __name__ == '__main__':
    unittest.main()
