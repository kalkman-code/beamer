import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from core import clipboard, protocol, receiver
from core.tests.responder_harness import Settings, entry, reset_receiver_cursor


A, B = b"a" * 16, b"b" * 16
CAPS = {"clipboard", "clipboard_image", clipboard.CAPABILITY}


class Link(SimpleNamespace):
    __hash__ = object.__hash__
    __eq__ = object.__eq__


class ClipboardAdapter:
    def __init__(self):
        self.stamp = 1
        self.bundle = {"representations": {"text/plain": b"local", "text/html": b"<b>local</b>"}}
        self.writes = []
        self.reads = []

    def change_stamp(self):
        return self.stamp

    def get_bundle(self, *, exclusions):
        self.reads.append(exclusions)
        return self.bundle

    def set_bundle(self, bundle):
        self.writes.append(bundle)
        self.stamp += 1
        return True

    def set_contents(self, text, image):
        return self.set_bundle({"text": text, "image": image})


class ClipboardReceiverTests(unittest.TestCase):
    def setUp(self):
        self.pending = []
        self.adapter = ClipboardAdapter()
        self.preferences = {"send_enabled": True, "receive_enabled": True, "excluded_apps": ["Private App"]}
        self.files = []
        settings = Settings([entry(B, "Peer", token=protocol.id_text(b"t" * 32))], own=A)
        book = receiver.PeerBook(settings.load, settings.save)
        self.responder = receiver.LinkResponder(
            book, lambda: {}, status_callback=lambda *args: None, clipboard=self.adapter,
            clipboard_settings=lambda: self.preferences,
            clipboard_files=lambda peer, paths: self.files.append((peer, paths)),
        )
        self.link = self.make_link()
        self.responder._links[B] = self.link
        self.responder._owner = self.link
        self.responder._visit = 1
        self.responder._clipboard_mark = self.adapter.stamp
        self.source = clipboard.ClipboardChannel(
            lambda peer, message: self.pending.append(("receiver", message)) or True,
            lambda *args: True,
        )

    def make_link(self, caps=CAPS, own_caps=CAPS):
        return reset_receiver_cursor(Link(
            peer_id=B, caps=frozenset(caps), own_caps=frozenset(own_caps), closed=threading.Event(), name="Peer",
            post=lambda message: self.pending.append(("source", message)) or True,
        ))

    def pump(self):
        for _ in range(100):
            if not self.pending:
                return
            target, message = self.pending.pop(0)
            if target == "receiver":
                self.responder._dispatch(self.link, message)
            else:
                self.source.receive(A, message)
        self.fail("Clipboard exchange did not settle")

    def test_rich_formats_apply_once_without_echoing_them_back(self):
        bundle = {"representations": {"text/plain": b"copied", "text/html": b"<b>copied</b>", "text/rtf": b"{\\rtf1 copied}"}}
        self.source.send(A, bundle, CAPS)
        self.pump()
        self.assertEqual(self.adapter.writes, [bundle])
        self.assertEqual(self.responder._clipboard_mark, self.adapter.stamp)
        self.responder._owner = None
        self.responder._clipboard_back(self.link, 1, self.adapter.stamp)
        self.assertEqual(self.pending, [])

    def test_contended_rich_apply_recovers_within_the_same_stamp_and_visit(self):
        bundle = {"representations": {"text/plain": b"copied"}}
        original = self.adapter.set_bundle
        calls = []

        def apply(value):
            calls.append(value)
            return False if len(calls) == 1 else original(value)

        token = (self.link, 1, self.adapter.stamp)
        with mock.patch.object(self.adapter, "set_bundle", side_effect=apply), \
                mock.patch.object(receiver.time, "sleep"):
            self.assertTrue(self.responder._apply_clipboard_bundle(B, bundle, token))
        self.assertEqual(calls, [bundle, bundle])
        self.assertEqual(self.adapter.writes, [bundle])

    def test_rich_apply_retry_stops_when_group_authorisation_is_revoked(self):
        bundle = {"representations": {"text/plain": b"copied"}}
        token = (self.link, 1, self.adapter.stamp)
        with mock.patch.object(self.responder._book, "group_payload_allowed", return_value=True) as allowed, \
                mock.patch.object(self.adapter, "set_bundle", return_value=False) as apply, \
                mock.patch.object(receiver.time, "sleep", side_effect=lambda _: setattr(allowed, "return_value", False)) as sleep:
            self.assertFalse(self.responder._apply_clipboard_bundle(B, bundle, token))
        self.assertEqual(apply.call_count, 1)
        sleep.assert_called_once()

    def test_rich_apply_retry_stops_for_a_newer_local_copy(self):
        bundle = {"representations": {"text/plain": b"copied"}}
        token = (self.link, 1, self.adapter.stamp)

        def local_copy(_):
            self.adapter.stamp += 1

        with mock.patch.object(self.adapter, "set_bundle", return_value=False) as apply, \
                mock.patch.object(receiver.time, "sleep", side_effect=local_copy) as sleep:
            self.assertFalse(self.responder._apply_clipboard_bundle(B, bundle, token))
        self.assertEqual(apply.call_count, 1)
        sleep.assert_called_once()

    def test_rich_apply_marks_its_write_without_absorbing_the_next_local_copy(self):
        bundle = {"representations": {"text/plain": b"copied"}}
        token = (self.link, 1, self.adapter.stamp)
        original = self.adapter.set_bundle
        written = []

        def apply(value):
            original(value)
            written.append(self.adapter.stamp)
            self.adapter.stamp += 1
            return True

        self.adapter.write_stamp = lambda: written[-1]
        with mock.patch.object(self.adapter, "set_bundle", side_effect=apply):
            self.assertTrue(self.responder._apply_clipboard_bundle(B, bundle, token))
        self.assertEqual(self.responder._clipboard_mark, written[-1])
        self.assertNotEqual(self.responder._clipboard_mark, self.adapter.stamp)

    def test_same_peer_starting_another_visit_cannot_finish_the_previous_copy(self):
        self.source.send(A, {"representations": {"text/plain": b"secret"}}, CAPS)
        _, offer = self.pending.pop(0)
        self.responder._dispatch(self.link, offer)
        self.responder._visit += 1
        self.pump()
        self.assertEqual(self.adapter.writes, [])

    def test_native_apply_does_not_hold_receiver_lock_and_rechecks_queued_copy(self):
        def guarded(bundle, expected_stamp, *, allowed):
            acquired = []
            def other_thread():
                with self.responder._lock:
                    acquired.append(True)
            worker = threading.Thread(target=other_thread, daemon=True)
            worker.start()
            worker.join(1)
            self.assertEqual(acquired, [True])
            self.adapter.stamp += 1
            return allowed() and self.adapter.change_stamp() == expected_stamp
        self.adapter.set_bundle_if_unchanged = guarded
        self.source.send(A, {"representations": {"text/plain": b"old copy"}}, CAPS)
        self.pump()
        self.assertEqual(self.adapter.writes, [])
        self.assertEqual(self.source.status()["state"], "error")

    def test_a_newer_local_copy_is_not_overwritten_by_a_delayed_transfer(self):
        self.source.send(A, {"representations": {"text/plain": b"old copy"}}, CAPS)
        _, offer = self.pending.pop(0)
        self.responder._dispatch(self.link, offer)
        self.adapter.stamp += 1
        self.pump()
        self.assertEqual(self.adapter.writes, [])

    def test_replacement_link_cannot_complete_a_copy_started_on_the_old_link(self):
        self.source.send(A, {"representations": {"text/plain": b"secret"}}, CAPS)
        _, offer = self.pending.pop(0)
        self.responder._dispatch(self.link, offer)
        replacement = self.make_link()
        self.responder._links[B] = replacement
        self.responder._owner = replacement
        self.pump()
        self.assertEqual(self.adapter.writes, [])

    def test_receive_off_blocks_rich_and_legacy_copies(self):
        self.preferences["receive_enabled"] = False
        self.responder._dispatch(self.link, protocol.clipboard_msg("private"))
        self.source.send(A, {"representations": {"text/plain": b"private"}}, CAPS)
        self.pump()
        self.assertEqual(self.adapter.writes, [])
        status = self.source.status()
        self.assertEqual(status["peer"], A)
        self.assertIn("On Office, turn on Accept shared clipboard", clipboard.send_problem_text(status["detail"], "Office"))

    def test_rich_messages_require_both_peers_to_advertise_support(self):
        for caps, own_caps in ((CAPS - {clipboard.CAPABILITY}, CAPS), (CAPS, CAPS - {clipboard.CAPABILITY})):
            self.link.caps, self.link.own_caps = frozenset(caps), frozenset(own_caps)
            with mock.patch.object(self.responder.clipboard_channel, "receive") as receive:
                message = {"type": clipboard.MESSAGE, "data": {"kind": "offer", "id": "a" * 32}}
                self.responder._dispatch(self.link, message)
                receive.assert_not_called()
                self.assertFalse(self.responder.send(B, message))

    def test_return_uses_privacy_guard_and_legacy_fallback(self):
        self.link.caps = frozenset({"clipboard"})
        self.responder._owner = None
        self.adapter.stamp += 1
        self.responder._clipboard_back(self.link, 1, self.adapter.stamp)
        self.assertEqual(self.pending, [("source", protocol.clipboard_msg("local"))])
        self.assertEqual(self.adapter.reads, [["Private App"]])
        self.pending.clear()
        self.preferences["send_enabled"] = False
        self.responder._clipboard_back(self.link, 1, self.adapter.stamp)
        self.assertEqual(self.pending, [])
        self.assertEqual(self.responder.clipboard_channel.status()["state"], "blocked")

    def test_rich_return_finishes_with_progress_and_stops_for_a_new_local_copy(self):
        self.responder._owner = None
        self.adapter.stamp += 1
        self.responder._clipboard_back(self.link, 1, self.adapter.stamp)
        self.assertEqual(self.pending[0][1]["type"], clipboard.MESSAGE)
        self.pump()
        self.assertEqual(self.responder.clipboard_channel.status()["state"], "complete")
        self.adapter.stamp += 1
        self.responder._clipboard_back(self.link, 1, self.adapter.stamp)
        _, offer = self.pending.pop(0)
        self.source.receive(A, offer)
        self.adapter.stamp += 1
        self.pump()
        self.assertNotEqual(self.responder.clipboard_channel.status()["state"], "complete")

    def test_files_are_offered_only_after_guard_and_never_sent_as_path_text(self):
        self.adapter.bundle = {"representations": {"text/plain": b"file:///private/report"}, "files": ["/private/report"]}
        self.adapter.stamp += 1
        self.responder._owner = None
        self.responder._clipboard_back(self.link, 1, self.adapter.stamp)
        self.assertEqual(self.files, [(B, ["/private/report"])])
        self.assertEqual(self.pending, [])
        self.files.clear()
        self.responder._visit += 1
        self.responder._clipboard_back(self.link, 1, self.adapter.stamp)
        self.assertEqual(self.files, [])

    def test_clipboard_changed_while_reading_is_not_returned(self):
        self.responder._owner = None
        self.adapter.stamp += 1
        read = self.adapter.get_bundle

        def changing_read(**kwargs):
            result = read(**kwargs)
            self.adapter.stamp += 1
            return result

        self.adapter.get_bundle = changing_read
        self.responder._clipboard_back(self.link, 1, self.adapter.stamp)
        self.assertEqual(self.pending, [])

    def end_visit(self, independent):
        self.responder._release_locked = lambda link, let_go=False: None
        self.responder._disarm_locked = lambda: None
        self.responder._cancel_forced_locked = lambda: None
        if independent:
            self.responder._independent_mode = True
            self.responder._lease_modes[self.link] = "mouse"
            self.responder._category_owners["mouse"] = self.link
        self.responder._clipboard_running = True
        with self.responder._lock:
            return self.responder._end_locked(self.link, let_go=True)

    def test_both_end_routes_exclude_copies_after_let_go_before_or_after_queueing(self):
        for independent in (False, True):
            for before_queue in (False, True):
                with self.subTest(independent=independent, before_queue=before_queue):
                    self.setUp()
                    self.adapter.stamp += 1
                    after = self.end_visit(independent)
                    if before_queue:
                        self.adapter.stamp += 1
                    self.responder._run(after)
                    if not before_queue:
                        self.adapter.stamp += 1
                    self.responder._clipboard_worker()
                    self.assertEqual(self.adapter.reads, [])
                    self.assertEqual(self.pending, [])

    def test_both_end_routes_return_a_copy_present_at_let_go(self):
        for independent in (False, True):
            with self.subTest(independent=independent):
                self.setUp()
                self.adapter.stamp += 1
                self.responder._run(self.end_visit(independent))
                self.responder._clipboard_worker()
                self.assertEqual(len(self.adapter.reads), 1)
                self.assertEqual(self.pending[0][1]["type"], clipboard.MESSAGE)

    def test_revocation_forgets_partial_rich_data_outside_the_receiver_lock(self):
        self.responder._disarm_locked = lambda: None
        self.responder._cancel_forced_locked = lambda: None
        self.responder._release_locked = lambda link, let_go=False: None
        with mock.patch.object(self.responder.clipboard_channel, "forget") as forget:
            with self.responder._lock:
                after = self.responder._end_locked(self.link)
                forget.assert_not_called()
            self.responder._run(after)
            forget.assert_called_once_with(B)


if __name__ == "__main__":
    unittest.main()
