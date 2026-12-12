"""Peer revocation history must be bounded without reviving queued frames."""

import unittest
from unittest import mock

from core.file_transfer import FileTransfers


class PeerLifetime(unittest.TestCase):
    def setUp(self):
        self.service = FileTransfers(lambda *args: True, lambda: {})
        self.addCleanup(self.service.close)
        self.dispatch = mock.patch.object(self.service, '_put', side_effect=lambda action, *args: action(*args))
        self.dispatch.start()
        self.addCleanup(self.dispatch.stop)

    def test_forgotten_peer_epochs_do_not_accumulate(self):
        for index in range(1000):
            peer = index.to_bytes(16, 'big')
            self.service.peer_up(peer, ['files_v1'])
            self.service.peer_down(peer)
            self.service.forget_peer(peer)
        self.assertEqual(len(self.service._known_peers), 0)
        self.assertEqual(len(self.service._peers), 0)
        self.assertEqual(len(self.service._peer_epochs), 0)

    def test_repairing_peer_does_not_revive_previous_epoch(self):
        peer = b'p' * 16
        self.service.peer_up(peer, ['files_v1'])
        old_epoch = self.service._peer_epochs.get(peer, 0)
        self.service.forget_peer(peer)
        self.service.peer_up(peer, ['files_v1'])
        self.assertNotEqual(self.service._peer_epochs.get(peer, 0), old_epoch)
        frame = dict(kind='offer', id='a' * 32)
        with mock.patch.object(self.service, '_incoming_offer') as incoming:
            self.service._receive(peer, frame, epoch=old_epoch)
            incoming.assert_not_called()
            self.service._receive(peer, frame, epoch=self.service._peer_epochs[peer])
            incoming.assert_called_once()

    def test_disconnect_between_forget_and_worker_retirement_does_not_retain_epoch(self):
        peer = b'p' * 16
        self.service.peer_up(peer, ['files_v1'])
        with mock.patch.object(self.service, '_put'):
            self.service.forget_peer(peer)
            self.service.peer_down(peer)
            self.service._forget(peer)
        self.assertNotIn(peer, self.service._known_peers)
        self.assertNotIn(peer, self.service._peer_epochs)


if __name__ == '__main__':
    unittest.main()
