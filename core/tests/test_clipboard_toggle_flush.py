"""PR #81 clipboard toggle hardening: outbox purge, send epoch validation, and mid-visit mark refresh."""

import threading
import unittest
from types import SimpleNamespace

from core import clipboard, link as link_module, owner, protocol, receiver
from core.owner import Send, SendClipboard, SetClipboard
from core.tests import made_up_time
from core.tests.responder_harness import B, HERE, Machine, Settings, entry, reset_receiver_cursor, wait_for
from core.tests.test_link import Side
from core.tests.test_owner import Clock


@made_up_time.each_test
class OutboxPurgeTests(unittest.TestCase):
    def test_outbound_link_discard_clipboard_drops_clipboard_but_keeps_input_control_and_files(self):
        side = Side()
        outbound = side.link()
        outbound._live = True
        outbound.peer_id = protocol.id_text(HERE)
        outbound._caps = frozenset({"clipboard", "clipboard_image", clipboard.CAPABILITY,
                                    protocol.FILE_CAPABILITY, protocol.FILE_V2_CAPABILITY})
        outbound._own_caps = outbound._caps
        outbound._stall.set()

        focus_msg = protocol.focus_v6(1, HERE)
        clip_msg = protocol.clipboard_msg("secret text")
        v2_offer = {"type": clipboard.MESSAGE, "data": {"kind": "offer", "id": "a" * 32,
                                                         "representations": {"text/plain": 6}, "total": 6}}
        v2_chunk = {"type": clipboard.MESSAGE, "data": {"kind": "chunk", "id": "a" * 32,
                                                         "representation": "text/plain", "offset": 0, "bytes": "c2VjcmV0"}}
        v2_cancel = {"type": clipboard.MESSAGE, "data": {"kind": "cancel", "id": "a" * 32, "reason": "off"}}
        key_msg = protocol.key_msg("keydown", "a", us="a")
        file_msg = protocol.file_msg("cancel", id="b" * 32, reason="keep")

        self.assertTrue(outbound.post(focus_msg))
        self.assertTrue(outbound.post(clip_msg))
        self.assertTrue(outbound.post(v2_offer))
        self.assertTrue(outbound.post(v2_chunk))
        self.assertTrue(outbound.post(v2_cancel))
        self.assertTrue(outbound.send_input(key_msg))
        self.assertTrue(outbound.post(file_msg))

        file_weight = link_module._weight(file_msg)
        cancel_weight = link_module._weight(v2_cancel)
        outbound.discard_clipboard()

        outbox_types = [m.get("type") for m in outbound._outbox]
        self.assertEqual(outbox_types, [protocol.MSG_FOCUS, clipboard.MESSAGE, protocol.MSG_KEYDOWN])
        self.assertEqual(outbound._outbox[1]["data"]["kind"], "cancel")
        self.assertEqual(list(outbound._bulk_outbox), [file_msg])
        self.assertEqual(outbound._queued_bytes, file_weight + cancel_weight)

    def test_receiver_link_discard_clipboard_keeps_non_clipboard_and_bulk_file_frames(self):
        session = protocol.LinkSession(protocol.id_text(b"t" * 32), protocol.ROLE_RESPONDER)
        peer_link = receiver._Link(
            sock=SimpleNamespace(shutdown=lambda *_: None),
            session=session,
            peer_id=B,
            key_id=b"k" * 16,
            host="127.0.0.1",
            name="Peer",
            caps=("clipboard", clipboard.CAPABILITY, protocol.FILE_CAPABILITY),
            own_id=HERE,
            own_caps=("clipboard", clipboard.CAPABILITY, protocol.FILE_CAPABILITY),
            allow_drive=True,
        )
        switch_msg = protocol.switch_v6(1, B)
        clip_msg = protocol.clipboard_msg("secret")
        v2_finish = {"type": clipboard.MESSAGE, "data": {"kind": "finish", "id": "a" * 32}}
        v2_ready = {"type": clipboard.MESSAGE, "data": {"kind": "ready", "id": "a" * 32}}
        ctx_delivery = receiver._ContextDelivery(1, {"type": "desktop_context", "data": {}})
        file_msg = protocol.file_msg("cancel", id="c" * 32, reason="keep")

        self.assertTrue(peer_link.post(switch_msg))
        self.assertTrue(peer_link.post(clip_msg))
        self.assertTrue(peer_link.post(v2_finish))
        self.assertTrue(peer_link.post(v2_ready))
        with peer_link.cond:
            peer_link.outbox.append(ctx_delivery)
        self.assertTrue(peer_link.post(file_msg))

        peer_link.discard_clipboard()

        self.assertEqual(list(peer_link.outbox), [switch_msg, v2_ready, ctx_delivery])
        self.assertEqual(list(peer_link.bulk_outbox), [file_msg])


@made_up_time.each_test
class OwnerClipboardEpochTests(unittest.TestCase):
    def test_rapid_off_on_toggle_invalidates_prior_send_epoch(self):
        clock = Clock()
        model = owner.Owner("A", clock)
        model.link_up("B", True)
        actions = model.go("B")
        send_clip = [a for a in actions if isinstance(a, SendClipboard)]
        self.assertEqual(len(send_clip), 1)
        epoch_before = send_clip[0].clipboard_epoch
        self.assertTrue(model.allows_clipboard(epoch_before))

        self.assertTrue(model.set_clipboard_sharing(False))
        self.assertFalse(model.allows_clipboard(epoch_before))
        self.assertFalse(model.allows_clipboard())
        self.assertTrue(model.set_clipboard_sharing(True))
        self.assertFalse(model.allows_clipboard(epoch_before))
        self.assertTrue(model.allows_clipboard(model.clipboard_epoch))

    def test_directional_receiving_stays_active_when_outgoing_send_is_off(self):
        clock = Clock()
        model = owner.Owner("A", clock, share_clipboard=False)
        model.link_up("B", True)
        model.link_up("C", True)
        model.on = "C"
        model._let_go["B"] = clock()
        msg = protocol.clipboard_msg("from B")
        self.assertTrue(model.expects_clipboard("B", clock()))
        actions = model.clipboard_arrived("B", clock(), msg)
        self.assertEqual(actions, [SetClipboard(msg)])
        self.assertFalse(any(isinstance(a, Send) for a in actions))

    def test_clipboard_settings_changed_advances_epoch_and_clears_cache(self):
        clock = Clock()
        model = owner.Owner("A", clock)
        model.link_up("B", True)
        model.go("B")
        epoch0 = model.clipboard_epoch
        epoch1 = model.clipboard_settings_changed()
        self.assertGreater(epoch1, epoch0)
        self.assertFalse(model.allows_clipboard(epoch0))
        self.assertTrue(model.allows_clipboard(epoch1))
        self.assertEqual(model._clipboard_at, set())


@made_up_time.each_test
class ReceiverClipboardToggleTests(unittest.TestCase):
    def _make_responder(self):
        class Adapter:
            def __init__(self):
                self.stamp = 1
                self.text = "initial"
                self.writes = []

            def change_stamp(self):
                return self.stamp

            def copy(self, text):
                self.text = text
                self.stamp += 1

            def get_bundle(self, *, exclusions):
                return {"representations": {"text/plain": self.text.encode("utf-8")}}

            def set_bundle(self, bundle):
                self.writes.append(bundle)
                self.stamp += 1
                return True

            def set_contents(self, text, image):
                return self.set_bundle({"text": text, "image": image})

        adapter = Adapter()
        prefs = {"send_enabled": True, "receive_enabled": True, "excluded_apps": []}
        settings = Settings([entry(B, "Peer", token=protocol.id_text(b"t" * 32))], own=HERE)
        book = receiver.PeerBook(settings.load, settings.save)
        responder = receiver.LinkResponder(
            book,
            lambda: {"id": HERE, "name": "Here", "platform": "macos", "app": "1.6.0", "caps": ()},
            status_callback=lambda *_: None,
            clipboard=adapter,
            clipboard_settings=lambda: prefs,
        )
        session = protocol.LinkSession(protocol.id_text(b"t" * 32), protocol.ROLE_RESPONDER)
        peer_link = receiver._Link(
            sock=SimpleNamespace(shutdown=lambda *_: None),
            session=session,
            peer_id=B,
            key_id=b"k" * 16,
            host="127.0.0.1",
            name="Peer",
            caps=("clipboard", protocol.FILE_CAPABILITY),
            own_id=HERE,
            own_caps=("clipboard", protocol.FILE_CAPABILITY),
            allow_drive=True,
        )
        reset_receiver_cursor(peer_link)
        responder._links[B] = peer_link
        return responder, peer_link, adapter, prefs

    def test_rapid_off_on_toggle_cancels_queued_return_clipboard(self):
        responder, peer_link, adapter, prefs = self._make_responder()
        responder._owner = peer_link
        responder._visit = 1
        responder._clipboard_mark = adapter.stamp
        adapter.copy("secret before toggle")
        stamp = adapter.stamp
        epoch = responder.clipboard_send_epoch
        responder._owner = None

        prefs["send_enabled"] = False
        responder.clipboard_settings_changed()
        prefs["send_enabled"] = True
        responder.clipboard_settings_changed()

        responder._clipboard_back(peer_link, 1, stamp, epoch)
        self.assertEqual(list(peer_link.outbox), [])

    def test_live_toggle_off_purges_queued_outbox_clipboard_and_keeps_files(self):
        responder, peer_link, adapter, prefs = self._make_responder()
        file_msg = protocol.file_msg("cancel", id="d" * 32, reason="keep")
        peer_link.post(protocol.clipboard_msg("queued secret"))
        peer_link.post(file_msg)
        self.assertEqual(len(peer_link.outbox), 1)
        self.assertEqual(len(peer_link.bulk_outbox), 1)

        prefs["send_enabled"] = False
        responder.clipboard_settings_changed()
        self.assertEqual(list(peer_link.outbox), [])
        self.assertEqual(list(peer_link.bulk_outbox), [file_msg])

    def test_mid_visit_reenable_refreshes_mark_so_off_period_copy_never_leaks(self):
        responder, peer_link, adapter, prefs = self._make_responder()
        responder._owner = peer_link
        responder._visit = 1
        responder._clipboard_mark = adapter.stamp

        prefs["send_enabled"] = False
        responder.clipboard_settings_changed()
        adapter.copy("copied while sharing was off")

        prefs["send_enabled"] = True
        responder.clipboard_settings_changed()
        self.assertEqual(responder._clipboard_mark, adapter.stamp)

        # Letting go without a new copy sends nothing.
        stamp = adapter.stamp
        epoch = responder.clipboard_send_epoch
        responder._owner = None
        responder._clipboard_back(peer_link, 1, stamp, epoch)
        self.assertEqual(list(peer_link.outbox), [])

        # A copy made after re-enabling is sent normally.
        responder._owner = peer_link
        adapter.copy("copied after re-enabling")
        stamp2 = adapter.stamp
        epoch2 = responder.clipboard_send_epoch
        responder._owner = None
        responder._clipboard_back(peer_link, 1, stamp2, epoch2)
        self.assertEqual(list(peer_link.outbox), [protocol.clipboard_msg("copied after re-enabling")])

    def test_send_off_still_accepts_large_file_v2_frames_in_read_ahead(self):
        files_seen = []
        prefs = {"send_enabled": False, "receive_enabled": True, "excluded_apps": []}
        caps = ["clipboard", protocol.FILE_CAPABILITY, protocol.FILE_V2_CAPABILITY]
        machine = Machine([entry(B, "Peer")], caps=caps).start()
        machine.responder._clipboard_settings_provider = lambda: prefs
        machine.responder._callbacks["file"] = lambda peer, msg: files_seen.append((peer, msg))
        self.addCleanup(machine.stop)
        side = Side(machine)
        side.identity = lambda: dict(id=B, name="Peer", platform="macos", app="1.6.0",
                                     caps=caps, port=24820)
        outbound = side.link()
        self.addCleanup(outbound.stop)
        outbound.start()
        self.assertTrue(wait_for(outbound.live))

        import base64
        payload = base64.b64encode(b"x" * (64 * 1024)).decode("ascii")
        big_chunk = protocol.file_msg("chunk", id="e" * 32, offset=0, bytes=payload)
        self.assertGreater(len(protocol.dumps_message(big_chunk)), protocol.SMALL_MESSAGE_BYTES)
        self.assertTrue(outbound.post(big_chunk))
        self.assertTrue(wait_for(lambda: len(files_seen) == 1))
        self.assertEqual(files_seen[0][1]["data"]["id"], "e" * 32)


if __name__ == "__main__":
    unittest.main()
