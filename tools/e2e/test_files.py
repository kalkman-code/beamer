import hashlib
from pathlib import Path
import tempfile
import unittest

from core.file_transfer import FileTransfers
from core import protocol
from core.tests.responder_harness import wait_for
from tools.e2e.files import FileHarness


class FileHarnessTests(unittest.TestCase):
    def test_production_offer_pause_resume_and_lost_receipt(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            peer = b'p' * 16
            desktop = b'd' * 16
            destination = Path(root) / 'downloads'
            receiver = FileTransfers(lambda _, msg: harness.receive(peer, msg) or True,
                                     lambda: {'files_receive': True, 'files_destination': str(destination)})
            harness = FileHarness(Path(root) / 'sources', lambda _, msg: receiver.receive(desktop, msg) or True,
                                  lambda: [{'id': protocol.id_text(peer), 'name': 'Phone', 'platform': 'ios', 'port': 0,
                                            'connected': True, 'caps': ['files_v1', 'files_v2']}],
                                  protocol.read_id)
            self.addCleanup(harness.close)
            self.addCleanup(receiver.close)
            receiver.peer_up(desktop, ['files_v1', 'files_v2'])
            harness.link(peer, ['files_v1', 'files_v2'])
            offer = harness.offer({'case': 'resume', 'drop_complete': True})
            ident = offer['id']
            self.assertTrue(wait_for(lambda: any(r['id'] == ident and r['state'] == 'offered' for r in receiver.snapshot())))
            receiver.accept(ident)
            self.assertTrue(wait_for(lambda: harness.snapshot()[0]['state'] == 'paused'))
            self.assertGreater(harness.snapshot()[0]['sent_end'], 0)
            self.assertEqual([], [p for p in destination.glob('*') if not p.name.startswith('.')])
            harness.release(ident)
            self.assertTrue(wait_for(lambda: harness.snapshot()[0]['dropped_complete'] == 1))
            self.assertNotEqual('complete', harness.snapshot()[0]['state'])
            harness.transfers.resume(ident)
            self.assertTrue(wait_for(lambda: harness.snapshot()[0]['state'] == 'complete'))
            row = next(r for r in receiver.snapshot() if r['id'] == ident)
            saved = Path(row['path'])
            if saved.is_dir():
                saved = saved / offer['files'][0]['name']
            self.assertEqual(offer['files'][0]['sha256'], hashlib.sha256(saved.read_bytes()).hexdigest())
            self.assertTrue(any(offset > 0 for offset in harness.snapshot()[0]['ready_offsets']))


if __name__ == '__main__':
    unittest.main()
