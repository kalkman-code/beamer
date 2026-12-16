import unittest
import json
from collections import deque
from unittest.mock import Mock

from core import alpha, clipboard, file_transfer, peerlist, protocol
from core.tests.app_methods import load_methods


def _png_with_padding(size):
    """A real 1x1 PNG whose private chunk pads it to about `size` bytes, so it spans chunks."""
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

    return (protocol.PNG_SIGNATURE + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b'\x00' * 5, 9)) + chunk(b'prVt', b'\xff' * size) + chunk(b'IEND', b''))


class ClipboardTests(unittest.TestCase):
    def test_both_desktops_name_the_peer_and_limit_repeat_notices(self):
        for path, name in (("mac_app/bridge.py", "KVMController"),
                           ("win_app/kvm_bridge_win.py", "WindowsApplication")):
            with self.subTest(app=name):
                cls = load_methods(path, name, ["_clipboard_progress", "_file_send_notice"], {
                    "clipboard_sync": clipboard, "core_alpha": alpha, "protocol": protocol,
                    "send_status_text": file_transfer.send_status_text,
                })
                app = cls()
                app._name_of = app._label_of = lambda peer: "Office"
                app._transfer_notices = peerlist.RefusalThrottle()
                app.bridge = Mock()
                app._alert = app.bridge.alert.emit
                for _ in range(2):
                    app._clipboard_progress(dict(state="error", peer=b"p" * 16, detail="receive_off"))
                    app._file_send_notice(dict(state="rejected", peer="70" * 16, error="Receiving files is switched off"))
                self.assertEqual(app._alert.call_count, 2)
                self.assertIn("On Office, turn on Accept shared clipboard", app._clipboard_status["detail"])
                self.assertIn("On Office, turn on Allow incoming file offers", app._alert.call_args.args[1])

    def pair(self, accept=lambda *args: True):
        queue = deque()
        self.applied = []
        self.a = clipboard.ClipboardChannel(lambda peer, msg: queue.append(('b', msg)) or True,
                                            lambda *args: True)
        self.b = clipboard.ClipboardChannel(lambda peer, msg: queue.append(('a', msg)) or True,
                                            lambda peer, bundle, token: self.applied.append(bundle) or True,
                                            allowed=accept)
        self.queue = queue

    def drain(self):
        count = 0
        while self.queue:
            target, msg = self.queue.popleft()
            self.assertLess(len(json.dumps(msg).encode()), protocol.SMALL_MESSAGE_BYTES)
            getattr(self, target).receive('peer', msg, token=123)
            count += 1
            self.assertLess(count, 10000)

    def test_all_formats_round_trip_together_with_bounded_chunks(self):
        self.pair()
        # An image representation must at least look like its format (clipboard.image_fits), so
        # each one starts with its signature; the PNG is a real one with a large trailing chunk.
        heads = {'image/png': _png_with_padding(30000), 'image/jpeg': b'\xff\xd8\xff', 'image/tiff': b'II*\x00',
                 'image/bmp': b'BM', 'image/webp': b'RIFF\x00\x00\x00\x00WEBP'}
        reps = {mime: heads.get(mime, b'') + (mime.encode() + b'\x00\xff') * 3000
                for mime in clipboard.SUPPORTED_REPRESENTATIONS}
        reps['image/png'] = heads['image/png']
        self.assertTrue(self.a.send('peer', {'representations': reps}, [clipboard.CAPABILITY]))
        self.drain()
        self.assertEqual(self.applied[0]['representations'], reps)
        self.assertEqual(self.a.status()['state'], 'complete')

    def test_large_text_over_old_limit_round_trips(self):
        self.pair()
        raw = ('café ' * 100000).encode()
        self.a.send('peer', {'representations': {'text/plain': raw}}, [clipboard.CAPABILITY])
        self.drain()
        self.assertEqual(self.applied[0]['representations']['text/plain'], raw)

    def test_old_peer_only_receives_legacy_text(self):
        self.pair()
        self.a.send('peer', {'representations': {'text/plain': b'fallback', 'text/html': b'<b>fallback</b>'}}, ['clipboard'])
        self.assertEqual(self.queue.popleft()[1], protocol.clipboard_msg('fallback'))
        self.assertFalse(self.queue)

    def test_blocked_and_oversize_copies_are_explained_without_sending_content(self):
        self.pair()
        self.assertIn("Pair the computers directly", clipboard.send_problem_text("pairing", "Office"))
        self.assertIn("Clipboard exclusions", clipboard.send_problem_text("Clipboard source is excluded from sharing", "Office"))
        for bundle, caps, words in (
            ({'blocked': True, 'reason': clipboard.privacy_reason(['org.nspasteboard.ConcealedType'])},
             [clipboard.CAPABILITY], 'private'),
            ({'representations': {'text/plain': b'x' * (protocol.CLIPBOARD_MAX_BYTES + 1)}},
             ['clipboard'], 'too large'),
            ({'representations': {'image/png': b'bad'}}, [clipboard.CAPABILITY], 'format'),
        ):
            self.assertFalse(self.a.send('peer', bundle, caps))
            status = self.a.status()
            self.assertEqual((status['peer'], status['state']), ('peer', 'blocked'))
            self.assertIn(words, clipboard.send_problem_text(status['detail'], 'Office'))
            self.assertFalse(self.queue)

    def test_failed_write_is_explained_but_cancellation_is_quiet(self):
        self.pair()
        self.b._apply = lambda *args: False
        self.a.send('peer', {'representations': {'text/plain': b'x'}}, [clipboard.CAPABILITY])
        self.drain()
        self.assertEqual(self.a.status()['detail'], 'apply')
        self.a.send('peer', {'representations': {'text/plain': b'x'}}, [clipboard.CAPABILITY])
        self.b.receive('peer', self.queue.popleft()[1])
        self.b.forget('peer')
        self.drain()
        self.assertEqual(self.a.status()['state'], 'idle')

    def test_receive_revocation_discards_partial_data(self):
        allowed = [True]
        self.pair(lambda *args: allowed[0])
        self.a.send('peer', {'representations': {'text/plain': b'x' * 100000}}, [clipboard.CAPABILITY])
        target, msg = self.queue.popleft()
        self.b.receive('peer', msg, token=123)
        allowed[0] = False
        self.drain()
        self.assertEqual(self.applied, [])
        self.assertEqual(self.a.status()['state'], 'error')

    def test_privacy_markers_and_password_managers(self):
        for marker in ('org.nspasteboard.ConcealedType', 'org.nspasteboard.TransientType',
                       'ExcludeClipboardContentFromMonitorProcessing', 'x-kde-passwordManagerHint'):
            self.assertTrue(clipboard.privacy_reason([marker]))
        self.assertTrue(clipboard.privacy_reason({'CanIncludeInClipboardHistory': b'\x00\x00\x00\x00'}))
        self.assertFalse(clipboard.privacy_reason({'CanIncludeInClipboardHistory': b'\x01\x00\x00\x00'}))
        self.assertTrue(clipboard.app_is_excluded('com.1password.1password'))
        self.assertTrue(clipboard.app_is_excluded('my-editor.exe', ['editor']))

    def test_remote_paths_cannot_enter_wire_bundle(self):
        self.pair()
        self.assertFalse(self.a.send('peer', {'files': ['/secret'], 'representations': {}}, [clipboard.CAPABILITY]))
        self.assertFalse(self.queue)

    def test_corrupt_chunk_never_reaches_clipboard(self):
        self.pair()
        self.a.send('peer', {'representations': {'text/plain': b'hello'}}, [clipboard.CAPABILITY])
        while self.queue:
            target, msg = self.queue.popleft()
            if msg['data']['kind'] == 'chunk':
                msg['data']['bytes'] = 'eHh4eHg='
            getattr(self, target).receive('peer', msg, token=123)
        self.assertEqual(self.applied, [])
