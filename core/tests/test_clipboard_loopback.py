"""Rich clipboard over the actual authenticated encrypted v6 socket."""
import unittest

from core import clipboard, protocol
from core.tests import made_up_time
from core.tests.responder_harness import B, C, CAPS, HERE, Initiator, Machine, entry, wait_for
from core.tests.test_clipboard import _png_with_padding


@made_up_time.each_test
class EncryptedClipboardTests(unittest.TestCase):
    def pair(self, rich=True):
        caps = tuple(CAPS) + ((clipboard.CAPABILITY,) if rich else ())
        machine = Machine([entry(B, 'Peer'), entry(C, 'Other')], caps=caps).start()
        self.addCleanup(machine.stop)
        link = Initiator(machine)
        self.addCleanup(link.close)
        link.handshake(hello=link.hello(caps=list(caps)))
        link.send(protocol.focus_v6(1, HERE, reach=[]))
        self.assertTrue(wait_for(lambda: machine.responder.owner == B))
        return machine, link

    def test_every_format_and_large_image_cross_encrypted_link_with_input_between_chunks(self):
        machine, link = self.pair()
        applied = []
        machine.clipboard.set_bundle = lambda bundle: applied.append(bundle) or True
        channel = clipboard.ClipboardChannel(lambda peer, msg: link.send(msg) or True, lambda *args: True)
        # Image representations must look like their format (clipboard.image_fits), so each
        # carries its signature and the PNG is a real one, padded past the legacy byte cap.
        heads = {'image/jpeg': b'\xff\xd8\xff', 'image/tiff': b'II*\x00', 'image/bmp': b'BM',
                 'image/webp': b'RIFF\x00\x00\x00\x00WEBP'}
        reps = {mime: heads.get(mime, b'') + mime.encode() * 40 for mime in clipboard.SUPPORTED_REPRESENTATIONS}
        reps['image/png'] = _png_with_padding(9 * 1024 * 1024)
        self.assertGreater(len(reps['image/png']), protocol.CLIPBOARD_IMAGE_MAX_BYTES)
        channel.send(HERE, {'representations': reps}, [clipboard.CAPABILITY])
        for _ in range(2000):
            data = link.expect(clipboard.MESSAGE)
            self.assertIsNotNone(data)
            channel.receive(HERE, {'type': clipboard.MESSAGE, 'data': data})
            if data.get('offset') == clipboard.CHUNK_BYTES:
                link.send(protocol.ping_msg())
                self.assertFalse(applied)
            if channel.status()['state'] == 'complete':
                break
        else:
            self.fail('Rich transfer did not finish')
        self.assertEqual(applied, [{'representations': reps}])
        self.assertEqual(channel.status()['done'], sum(map(len, reps.values())))

    def test_old_receiver_cannot_accept_unnegotiated_rich_frames(self):
        machine, link = self.pair(rich=False)
        applied = []
        machine.clipboard.set_bundle = lambda bundle: applied.append(bundle) or True
        channel = clipboard.ClipboardChannel(lambda peer, msg: link.send(msg) or True, lambda *args: True)
        channel.send(HERE, {'representations': {'text/plain': b'hello'}}, [clipboard.CAPABILITY])
        self.assertIsNone(link.expect(clipboard.MESSAGE, timeout=0.15))
        self.assertEqual(applied, [])
        link.send(protocol.clipboard_msg('legacy still works'))
        self.assertTrue(wait_for(lambda: machine.clipboard.set_calls == [('legacy still works', None)]))
