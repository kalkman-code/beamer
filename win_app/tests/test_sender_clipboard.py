"""Rich clipboard ownership, negotiation, privacy and local-copy races."""

import base64
import hashlib
import threading
import unittest
from unittest import mock

from links_rig import B, C, CAPS, Rig
from core import clipboard, owner, protocol
from core.tests.responder_harness import entry
from core.tests import waiting


class RichSender(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(entries=[entry(B, 'Mac', side='left'), entry(C, 'Other')])
        self.sender = self.rig.sender
        self.settings = {}
        self.sender._clipboard_settings = lambda: self.settings
        self.rig.links.caps_of[B] = CAPS | {clipboard.CAPABILITY}
        self.bundle = {'representations': {'text/plain': b'caption', 'text/html': b'<b>caption</b>',
                                            'text/rtf': b'{\\rtf1 caption}', 'image/jpeg': b'\xff\xd8\xffjpeg'}}
        self.rig.clipboard.get_bundle = mock.Mock(return_value=self.bundle)
        self.rig.clipboard.set_bundle = mock.Mock(return_value=True)
        self.remote_applied = threading.Event()
        self.final_ack_ready = threading.Event()
        self.hold_final_ack = False
        self.final_ack = None

        def remote_applied(peer, bundle, token):
            self.remote_applied.set()
            return True

        def remote_post(peer, message):
            if self.hold_final_ack and self.remote_applied.is_set() and message['data']['kind'] == 'ack':
                self.final_ack = message
                self.final_ack_ready.set()
            else:
                self.sender.on_message(peer, message)
            return True

        self.remote = clipboard.ClipboardChannel(remote_post, remote_applied)
        post = self.rig.links.post
        def linked_post(peer, message):
            ok = post(peer, message)
            if ok and message['type'] == clipboard.MESSAGE:
                self.remote.receive(peer, message)
            return ok
        self.rig.links.post = linked_post

    def test_new_peer_gets_rich_offer_and_old_peer_gets_plain_fallback(self):
        self.sender.set_redirecting(True)
        offers = [message['data'] for message in self.rig.sent(B, clipboard.MESSAGE)
                  if message['data']['kind'] == 'offer']
        self.assertEqual(len(offers), 1)
        offer = offers[0]
        self.assertEqual({item['mime'] for item in offer['formats']}, set(self.bundle['representations']))
        self.assertEqual(self.rig.sent(B, 'clipboard'), [])
        self.rig.links.caps_of[B] = CAPS
        self.sender._send(B, {'type': 'clipboard_bundle', 'bundle': self.bundle})
        self.assertEqual(self.rig.sent(B, 'clipboard')[-1]['data'], {'text': 'caption'})

    def test_paste_waits_for_the_remote_apply_acknowledgement(self):
        self.hold_final_ack = True
        self.sender.set_redirecting(True)
        self.sender.on_key('v', True, 0x56, 'v')
        while not self.sender._outbound.empty():
            self.sender._deliver(self.sender._outbound.get_nowait())
        try:
            self.assertTrue(waiting.happened(self.final_ack_ready), 'remote application never reached final ACK')
            self.assertTrue(self.remote_applied.is_set())
            self.assertFalse(any(message['type'] == protocol.MSG_KEYDOWN
                                 for peer, message in self.rig.links.sent if peer == B))
        finally:
            if self.final_ack is not None:
                self.sender.on_message(B, self.final_ack)
            else:
                self.sender.clipboard_channel.forget(B)
        self.rig.flush()
        self.assertEqual(len(self.rig.sent(B, protocol.MSG_KEYDOWN)), 1)

    def test_relayed_bundle_holds_following_paste_until_the_destination_ack(self):
        self.returning()
        self.rig.bring_up(C)
        self.rig.links.caps_of[C] = CAPS | {clipboard.CAPABILITY}
        self.sender._owner.on = C
        self.remote_applied.clear()
        self.hold_final_ack = True
        for message in self.incoming():
            self.sender.on_message(B, message)
        self.sender.on_key('v', True, 0x56, 'v')
        while not self.sender._outbound.empty():
            self.sender._deliver(self.sender._outbound.get_nowait())
        try:
            self.assertTrue(waiting.happened(self.final_ack_ready))
            self.assertFalse(any(message['type'] == protocol.MSG_KEYDOWN
                                 for peer, message in self.rig.links.sent if peer == C))
        finally:
            if self.final_ack is not None:
                self.sender.on_message(C, self.final_ack)
            else:
                self.sender.clipboard_channel.forget(C)
        self.rig.flush()
        self.assertEqual(len(self.rig.sent(C, protocol.MSG_KEYDOWN)), 1)
        relay_offer = next(message['data'] for message in self.rig.sent(C, clipboard.MESSAGE)
                           if message['data']['kind'] == 'offer')
        self.assertEqual([item['mime'] for item in relay_offer['formats']], ['text/html'])

    def test_queued_relay_is_rejected_after_a_new_local_copy(self):
        self.returning()
        self.rig.bring_up(C)
        self.rig.links.caps_of[C] = CAPS | {clipboard.CAPABILITY}
        self.sender._owner.on = C
        for message in self.incoming():
            self.sender.on_message(B, message)
        self.rig.clipboard.copy('new local copy')
        self.rig.flush()
        self.assertEqual(self.rig.sent(C, clipboard.MESSAGE), [])
        self.assertEqual(self.rig.clipboard.text, 'new local copy')

    def test_relay_waiting_for_the_clipboard_worker_keeps_its_original_stamp(self):
        self.returning()
        self.rig.bring_up(C)
        self.rig.links.caps_of[C] = CAPS | {clipboard.CAPABILITY}
        self.sender._owner.on = C
        for message in self.incoming():
            self.sender.on_message(B, message)
        jobs = []
        with mock.patch.object(self.sender, '_on_clipboard_locked', side_effect=jobs.append):
            while not self.sender._outbound.empty():
                self.sender._deliver(self.sender._outbound.get_nowait())
        self.assertEqual(len(jobs), 1)
        self.rig.clipboard.copy('new local copy')
        jobs[0]()
        self.assertEqual(self.rig.sent(C, clipboard.MESSAGE), [])

    def test_queued_relay_is_rejected_when_its_source_link_changes(self):
        self.returning()
        self.rig.bring_up(C)
        self.rig.links.caps_of[C] = CAPS | {clipboard.CAPABILITY}
        self.sender._owner.on = C
        for message in self.incoming():
            self.sender.on_message(B, message)
        self.rig.drop(B)
        self.assertEqual(self.rig.sent(C, clipboard.MESSAGE), [])

    def test_send_off_reads_nothing(self):
        self.settings['send_enabled'] = False
        self.sender.set_redirecting(True)
        self.rig.flush()
        self.rig.clipboard.get_bundle.assert_not_called()
        self.assertEqual(self.rig.sent(B, clipboard.MESSAGE), [])
        self.assertEqual(self.rig.sent(B, 'clipboard'), [])

    def test_private_copy_never_becomes_an_offer(self):
        self.rig.clipboard.get_bundle.return_value = {'blocked': True, 'reason': 'Private content'}
        self.sender.set_redirecting(True)
        self.assertEqual(self.rig.sent(B, clipboard.MESSAGE), [])

    def test_file_references_go_only_to_transfer_callback(self):
        self.rig.clipboard.get_bundle.return_value = {'representations': {'text/plain': b'/local/report.pdf'},
                                                    'files': ['/local/report.pdf']}
        self.sender._clipboard_files = mock.Mock()
        self.sender.set_redirecting(True)
        self.rig.flush()
        self.sender._clipboard_files.assert_called_once_with(B, ['/local/report.pdf'])
        self.assertEqual(self.rig.sent(B, clipboard.MESSAGE), [])
        self.assertEqual(self.rig.sent(B, 'clipboard'), [])

    def test_files_with_no_transfer_callback_do_not_leak_as_text(self):
        self.rig.clipboard.get_bundle.return_value = {'representations': {'text/plain': b'/local/report.pdf'},
                                                    'files': ['/local/report.pdf']}
        self.rig.links.caps_of[B] = CAPS
        self.sender.set_redirecting(True)
        self.assertEqual(self.rig.sent(B, 'clipboard'), [])

    def returning(self):
        self.sender.set_redirecting(True)
        self.rig.accept_take()
        self.sender.set_redirecting(False)
        self.rig.flush()

    def incoming(self, ident='a' * 32):
        payload = b'<b>remote</b>'
        messages = [
            {'type': clipboard.MESSAGE, 'data': {'kind': 'offer', 'id': ident, 'formats': [
                {'mime': 'text/html', 'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}]}},
            {'type': clipboard.MESSAGE, 'data': {'kind': 'chunk', 'id': ident, 'offset': 0,
                                                'bytes': base64.b64encode(payload).decode()}},
            {'type': clipboard.MESSAGE, 'data': {'kind': 'finish', 'id': ident}},
        ]
        return messages

    def test_returning_bundle_uses_original_offer_time_when_transfer_is_slow(self):
        self.returning()
        offer, chunk, finish = self.incoming()
        began = self.sender._clock()
        self.sender.on_message(B, offer, began)
        with mock.patch.object(self.sender, '_clock', return_value=began + 30):
            self.sender.on_message(B, chunk, began + 25)
            self.sender.on_message(B, finish, began + 30)
            self.rig.flush()
        self.rig.clipboard.set_bundle.assert_called_once()
        self.assertEqual(self.rig.clipboard.set_bundle.call_args.args[0]['representations'], {'text/html': b'<b>remote</b>'})

    def test_local_copy_during_receive_prevents_overwrite(self):
        self.returning()
        offer, chunk, finish = self.incoming()
        self.sender.on_message(B, offer)
        self.rig.clipboard.stamp += 1
        self.sender.on_message(B, chunk)
        self.sender.on_message(B, finish)
        self.rig.flush()
        self.rig.clipboard.set_bundle.assert_not_called()

    def test_receive_off_rejects_legacy_and_rich(self):
        self.returning()
        self.settings['receive_enabled'] = False
        self.sender.on_message(B, protocol.clipboard_msg('old'))
        for message in self.incoming():
            self.sender.on_message(B, message)
        self.rig.flush()
        self.rig.clipboard.set_bundle.assert_not_called()
        self.assertEqual(self.rig.clipboard.set_calls, [])

    def test_rich_offer_without_capability_is_ignored(self):
        self.returning()
        self.rig.links.caps_of[B] = CAPS
        for message in self.incoming():
            self.sender.on_message(B, message)
        self.rig.flush()
        self.rig.clipboard.set_bundle.assert_not_called()

    def test_reconnected_peer_cannot_complete_old_offer(self):
        self.returning()
        offer, chunk, finish = self.incoming()
        self.sender.on_message(B, offer)
        self.rig.drop(B)
        self.rig.bring_up(B)
        self.sender.on_message(B, chunk)
        self.sender.on_message(B, finish)
        self.rig.flush()
        self.rig.clipboard.set_bundle.assert_not_called()

    def test_native_apply_completes_before_final_success_ack(self):
        self.returning()
        for message in self.incoming():
            self.sender.on_message(B, message)
        self.rig.clipboard.set_bundle.assert_called_once()
        replies = [message['data'] for peer, message in self.rig.links.sent
                   if message['type'] == clipboard.MESSAGE and message['data']['id'] == 'a' * 32]
        self.assertEqual(replies[-1]['kind'], 'ack')

    def test_native_writer_has_no_sender_lock_and_may_advance_its_stamp(self):
        self.returning()
        def guarded(bundle, expected_stamp, allowed):
            acquired = []
            def probe_lock():
                got = self.sender._lock.acquire(blocking=False)
                acquired.append(got)
                if got:
                    self.sender._lock.release()
            worker = threading.Thread(target=probe_lock)
            worker.start()
            worker.join(waiting.HANG_SECONDS)
            self.assertEqual(acquired, [True], 'sender lock held while native writer waits for GUI')
            self.assertEqual(expected_stamp, self.rig.clipboard.stamp)
            self.assertTrue(allowed())
            self.rig.clipboard.stamp += 1
            return True
        self.rig.clipboard.set_bundle_if_unchanged = mock.Mock(side_effect=guarded)
        for message in self.incoming():
            self.sender.on_message(B, message)
        self.rig.clipboard.set_bundle_if_unchanged.assert_called_once()
        self.rig.clipboard.set_bundle.assert_not_called()
        self.assertEqual(self.sender._clipboard_stamp, self.rig.clipboard.stamp)
        replies = [message['data'] for peer, message in self.rig.links.sent
                   if message['type'] == clipboard.MESSAGE and message['data']['id'] == 'a' * 32]
        self.assertEqual(replies[-1]['kind'], 'ack')

    def test_failed_native_apply_returns_cancel_instead_of_success_ack(self):
        self.returning()
        self.rig.clipboard.set_bundle.return_value = False
        for message in self.incoming():
            self.sender.on_message(B, message)
        self.assertEqual(self.rig.clipboard.set_bundle.call_count, 3)
        self.rig.clipboard.set_bundle.assert_has_calls([
            mock.call({'representations': {'text/html': b'<b>remote</b>'}})
        ] * 3)
        replies = [message['data'] for peer, message in self.rig.links.sent
                   if message['type'] == clipboard.MESSAGE and message['data']['id'] == 'a' * 32]
        self.assertEqual(replies[-1]['kind'], 'cancel')
