"""A portal offer retains receiver consent, destination policy and verified publication."""
import tempfile
from pathlib import Path
import time
import unittest
from core import pinned_portal, protocol
from core.file_transfer import FileTransfers


class PinnedTransferTests(unittest.TestCase):
    def test_deliberate_drop_waits_for_accept_then_publishes_and_receipts_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            destination = root/'chosen-destination'
            source = root/'source.txt'
            payload = b'PORTAL1 synthetic transfer\n' * 64
            source.write_bytes(payload)
            aid, bid = b'a'*16, b'b'*16
            settings = dict(files_receive=True, files_max_mib=2, files_destination=str(destination))
            a = FileTransfers(lambda peer, message: b.receive(aid, message) or True, lambda: settings)
            b = FileTransfers(lambda peer, message: a.receive(bid, message) or True, lambda: settings)
            try:
                a.peer_up(bid, ['files_v1'])
                b.peer_up(aid, ['files_v1'])
                outgoing = pinned_portal.Controller(lambda peer, paths: a.offer(peer, paths, regular_files_only=True),
                    [dict(id=bid, platform='windows', port=24820, name='Destination', connected=True, caps=['files_v1'])],
                    dict(enabled=True, peer_id=protocol.id_text(bid)))
                incoming = pinned_portal.Controller(lambda *_: self.fail('Receiver must not send a new offer'),
                    [dict(id=aid, platform='macos', port=24820, name='Source', connected=True, caps=['files_v1'])],
                    dict(receive_enabled=True, peer_id=protocol.id_text(aid)))
                self.assertEqual(outgoing.enter()['state'], 'candidate')
                self.assertEqual(a.snapshot(), [])
                result = outgoing.drop([str(source)])
                self.assertEqual(result['state'], 'sent')
                ident = result['transfer_id']
                def wait_for_state(endpoint, state):
                    deadline = time.monotonic()+8
                    while time.monotonic() < deadline:
                        row = next((r for r in endpoint.snapshot() if r['id'] == ident), {})
                        if row.get('state') == state:
                            return row
                        time.sleep(.01)
                    self.fail('Synthetic transfer did not reach '+state)
                wait_for_state(b, 'offered')
                self.assertIsNone(incoming.received(b.snapshot()))
                self.assertFalse(destination.exists())
                b.accept(ident)
                row = wait_for_state(b, 'complete')
                published = Path(row['paths'][0])
                self.assertTrue(published.is_relative_to(destination))
                self.assertEqual(published.read_bytes(), payload)
                self.assertEqual(incoming.received(b.snapshot())['state'], 'arrival')
                self.assertIsNone(incoming.received(b.snapshot()))
                self.assertEqual(source.read_bytes(), payload)
            finally:
                a.close()
                b.close()
