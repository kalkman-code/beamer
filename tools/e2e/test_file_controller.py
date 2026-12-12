"""Check HTTP-to-encrypted-file wiring before running native phone matrices."""

import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from core import protocol
from core.file_transfer import FileTransfers
from core.tests.responder_harness import ident, wait_for
from core.tests.spec_phone import Phone, PhoneLink
from tools.e2e.test_desktop import control


class FileControllerTests(unittest.TestCase):
    def test_batch_uses_encrypted_responder_without_input_ownership(self):
        pairing = control('/pair?method=code')
        phone = Phone(ident(119), 'File wire probe', 'android')
        phone.pair(pairing['port'], pairing['code'])
        original = PhoneLink.send
        def send(link, kind, **data):
            if kind == 'hello':
                data['caps'] = ['files_v1', 'files_v2']
            return original(link, kind, **data)
        with patch.object(PhoneLink, 'send', send):
            link = phone.connect(pairing['desktop_id'])
        self.addCleanup(link.close)
        self.assertIn('files_v2', link.welcome['caps'])
        desktop = protocol.read_id(pairing['desktop_id'])
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            receiver = FileTransfers(lambda _, msg: link.send('file', **msg['data']) or True,
                                     lambda: {'files_receive': True, 'files_destination': root})
            receiver.peer_up(desktop, ['files_v1', 'files_v2'])
            stop = threading.Event()
            def receive():
                while not stop.is_set():
                    data = link.expect('file', timeout=.1)
                    if data:
                        receiver.receive(desktop, {'type': 'file', 'data': data})
            worker = threading.Thread(target=receive)
            worker.start()
            try:
                offer = control('/files/offer', {'case': 'batch'})
                transfer = offer['id']
                self.assertTrue(wait_for(lambda: any(row['id'] == transfer and row['state'] == 'offered'
                                                     for row in receiver.snapshot())), (receiver.snapshot(), control('/state')['files'], link.pending))
                self.assertEqual([], list(Path(root).iterdir()))
                receiver.accept(transfer)
                self.assertTrue(wait_for(lambda: any(row['id'] == transfer and row['state'] == 'complete'
                                                     for row in control('/state')['files']), timeout=15))
                row = next(row for row in receiver.snapshot() if row['id'] == transfer)
                for expected in offer['files']:
                    saved = Path(row['path']) / expected['name']
                    self.assertEqual(expected['size'], saved.stat().st_size)
                    self.assertEqual(expected['sha256'], hashlib.sha256(saved.read_bytes()).hexdigest())
                self.assertIsNone(control('/state')['owner'])
                abandoned = control('/files/offer', {'case': 'decline'})['id']
                self.assertTrue(wait_for(lambda: any(row['id'] == abandoned and row['state'] == 'offered'
                                                     for row in receiver.snapshot())))
                control('/pair?method=code')
                self.assertTrue(wait_for(lambda: any(row['id'] == abandoned and row['state'] == 'cancelled'
                                                     for row in control('/state')['files'])),
                                'Resetting the peer book must forget its pending transfers')
            finally:
                stop.set()
                worker.join(2)
                receiver.close()


if __name__ == '__main__':
    unittest.main()
