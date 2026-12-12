"""A Zorin copy made during Windows control returns when that visit ends.

The portal bus is scripted; MIME decoding, fd reads, ownership, clipboard policy and
the encrypted loopback link use production code. No desktop clipboard is accessed.
"""

import os
import unittest
from unittest import mock

import clipboard_portal
import inject_portal
import portal
from core import clipboard, protocol
from core.tests.responder_harness import B, CAPS, HERE, Initiator, Machine, entry, wait_for
from core.tests.test_clipboard import _png_with_padding
from portal_fakes import FakeBus


SESSION = '/org/freedesktop/portal/desktop/session/1_42/zorin'


@unittest.skipIf(os.name == 'nt', 'Wayland clipboard fd reads require POSIX pipes')
class ZorinClipboardReturnTests(unittest.TestCase):
    def setUp(self):
        self.bus = FakeBus()
        self.remote = inject_portal.Remote(connect=lambda: self.bus)
        for fd in (self.bus._read, self.bus._write,
                   self.remote._wake_read, self.remote._wake_write):
            self.addCleanup(os.close, fd)
        self.remote.portal = portal.Portal(self.bus)
        self.remote.handle = SESSION
        self.remote.clipboard_enabled = True
        self.remote.ready.set()
        # The session's event loop is the OS seam, not the MIME or clipboard logic.
        self.enterContext(mock.patch.object(self.remote, 'ask',
                                           side_effect=lambda work, **kwargs: work(self.remote)))
        self.enterContext(mock.patch.object(inject_portal, '_remote', self.remote))
        self.enterContext(mock.patch.object(clipboard_portal, '_synced', None))
        self.caps = tuple(CAPS) + (clipboard.CAPABILITY,)
        self.machine = Machine([entry(B, 'Windows')], caps=self.caps)
        self.machine.responder._clipboard = clipboard_portal
        self.machine.start()
        self.addCleanup(self.machine.stop)
        self.link = Initiator(self.machine)
        self.addCleanup(self.link.close)
        self.link.handshake(hello=self.link.hello(caps=list(self.caps), platform='windows'))
        self.link.take(reach=[])
        self.assertTrue(wait_for(lambda: self.machine.responder.owner == B))
        self.payloads = {}
        self.reads = []
        self.bus.returns['SelectionRead'] = self.selection

    def selection(self, body):
        session, mime = body
        self.assertEqual(session, SESSION)
        self.reads.append(mime)
        read, write = os.pipe()
        try:
            os.write(write, self.payloads[mime])
        except BaseException:
            os.close(read)
            raise
        finally:
            os.close(write)
        return (read,)

    def owner_changed(self, *, old=True, ours=False):
        formats = list(self.payloads)
        wrapped = ('(as)', (formats,)) if old else ('as', formats)
        self.bus.emit(portal.OBJECT_PATH, inject_portal.CLIPBOARD, 'SelectionOwnerChanged',
                      (SESSION, {'mime_types': wrapped, 'session_is_owner': ('b', ours)}))
        for signal in self.remote.portal.signals():
            self.remote._signal(*signal)

    def return_copy(self):
        received = []
        channel = clipboard.ClipboardChannel(
            lambda peer, message: self.link.send(message) or True,
            lambda peer, bundle, token: received.append(bundle) or True)
        self.link.let_go()
        for _ in range(20):
            data = self.link.expect(clipboard.MESSAGE)
            self.assertIsNotNone(data, 'Zorin copy never returned to the Windows peer')
            channel.receive(HERE, {'type': clipboard.MESSAGE, 'data': data})
            if received:
                break
        self.assertEqual(len(received), 1)
        self.assertTrue(wait_for(lambda: self.machine.responder.clipboard_channel.status()['state'] == 'complete'))
        return received[0]['representations']

    def check_text_and_image_return(self, *, old):
        png = _png_with_padding(0)
        for text in ('first Zorin copy', 'second Zorin copy'):
            self.payloads = {'text/plain;charset=utf-8': (text + '\r\nline').encode(),
                             'text/html': ('<b>' + text + '</b>').encode(), 'image/png': png}
            self.owner_changed(old=old)
            self.assertEqual(self.return_copy(), {'text/plain': (text + '\nline').encode(),
                                                 'text/html': self.payloads['text/html'], 'image/png': png})
            self.assertEqual(self.reads[-3:], list(self.payloads))
            self.link.take(reach=[])
            self.assertTrue(wait_for(lambda: self.machine.responder.owner == B))
        self.assertEqual(len(self.reads), 6)

    def test_old_portal_copy_returns_text_and_image_on_repeated_visits(self):
        self.check_text_and_image_return(old=True)

    def test_current_portal_copy_returns_text_and_image_on_repeated_visits(self):
        self.check_text_and_image_return(old=False)

    def test_copy_after_windows_write_returns_local_content_instead_of_echo(self):
        self.link.send(protocol.clipboard_msg('from Windows'))
        self.assertTrue(wait_for(lambda: self.remote.offer.get('text/plain') == b'from Windows'))
        self.assertTrue(wait_for(lambda: self.machine.responder._clipboard_mark == self.remote.stamp))
        written = clipboard_portal.write_stamp()
        self.payloads = {'text/plain': b'new Zorin copy'}
        self.owner_changed()
        self.assertGreater(clipboard_portal.change_stamp(), written)
        self.assertEqual(self.return_copy(), {'text/plain': b'new Zorin copy'})
        self.assertEqual(self.reads, ['text/plain'])

    def test_windows_write_and_its_owner_signal_do_not_echo_on_return(self):
        self.link.send(protocol.clipboard_msg('from Windows'))
        self.assertTrue(wait_for(lambda: self.machine.responder._clipboard_mark == self.remote.stamp
                                 and self.remote.offer.get('text/plain') == b'from Windows'))
        self.payloads = {'text/plain': b'from Windows'}
        self.owner_changed(ours=True)
        self.link.let_go()
        self.assertTrue(wait_for(lambda: self.machine.responder.owner is None))
        self.assertIsNone(self.link.expect(clipboard.MESSAGE, timeout=0.2))
        self.assertEqual(self.reads, [])

    def test_private_zorin_copy_is_never_read_or_returned(self):
        self.payloads = {'text/plain': b'private fixture', 'org.nspasteboard.ConcealedType': b''}
        self.owner_changed()
        self.link.let_go()
        self.assertTrue(wait_for(lambda: self.machine.responder.clipboard_channel.status()['state'] == 'blocked'))
        self.assertIsNone(self.link.expect(clipboard.MESSAGE, timeout=0.2))
        self.assertEqual(self.reads, [])


if __name__ == '__main__':
    unittest.main()
