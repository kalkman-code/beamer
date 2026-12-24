import threading

from core import clipboard, owner, protocol
from core.tests import waiting
from test_mac_links import Base, _wait
from fake_link import CAPS


class RichClipboardOrdering(Base):
    def delayed_peer(self):
        self.up(caps=(*CAPS, clipboard.CAPABILITY))
        self.controller._note_clipboard()
        self.controller.owner.on = self.peer
        self.applied, self.held = [], []
        self.ready = threading.Event()

        def reply(peer, message):
            if self.applied and message['data']['kind'] == 'ack':
                self.held.append(message)
                self.ready.set()
            else:
                self.controller.clipboard_channel.receive(self.peer, message)
            return True

        remote = clipboard.ClipboardChannel(reply, lambda peer, bundle, token: self.applied.append(bundle) or True)
        post = self.link.post

        def send(message):
            ok = post(message)
            if message['type'] == clipboard.MESSAGE:
                remote.receive(self.peer, message)
            return ok

        self.link.post = send
        self.addCleanup(self.controller.clipboard_channel.forget)

    def barrier(self, action):
        self.delayed_peer()
        key = {'type': protocol.MSG_KEYDOWN, 'data': {'key': 'v'}}
        self.controller._step(lambda _: [action, owner.Send(self.peer, key)])
        self.assertTrue(waiting.happened(self.ready))
        self.assertEqual(self.link._sent, [])
        self.controller.clipboard_channel.receive(self.peer, self.held.pop())
        self.assertTrue(_wait(lambda: self.link._sent == [key]))

    def test_crossing_waits_for_remote_apply_before_paste(self):
        self.barrier(owner.SendClipboard(self.peer))

    def test_forwarded_copy_waits_for_remote_apply_before_paste(self):
        bundle = {'representations': {'text/plain': b'relay', 'text/html': b'<b>relay</b>'}}
        self.barrier(owner.Send(self.peer, {'type': 'clipboard_bundle', 'bundle': bundle}))
        self.assertEqual(self.applied, [bundle])

    def test_disconnect_discards_data_and_releases_waiter(self):
        self.delayed_peer()
        self.controller._step(lambda _: [owner.SendClipboard(self.peer)])
        self.assertTrue(waiting.happened(self.ready))
        self.controller._drop_up(self.link)
        self.assertEqual(self.controller.clipboard_channel._out, {})
        self.assertTrue(_wait(lambda: not self.controller._pasteboard_busy))

    def test_new_local_copy_cancels_relay_waiting_for_clipboard_worker(self):
        self.up(caps=(*CAPS, clipboard.CAPABILITY))
        jobs = []
        self.controller._on_pasteboard_locked = jobs.append
        stamp = [1]
        self.controller._clipboard_stamp_now = lambda: stamp[0]
        bundle = {'representations': {'text/plain': b'old relay'}}
        self.controller._step(lambda _: [owner.Send(self.peer, {'type': 'clipboard_bundle', 'bundle': bundle})])
        self.assertEqual(len(jobs), 1)
        stamp[0] += 1
        jobs.pop()()
        self.assertFalse(any(message['type'] == clipboard.MESSAGE for message in self.link.posted))
        self.assertNotIn(self.peer, self.controller._clip_wait)
