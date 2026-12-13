"""Paired setup delivery, consent, preferences and the real transport gates."""

from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import TestCase
from unittest.mock import Mock, patch

from core import feature_flags, picture_in_picture as pip, pinned_portal, protocol, setup_once
from core.tests.responder_harness import B, CAPS, HERE, Machine, entry, wait_for
from core.tests.test_link import Side


def setUpModule():
    unittest.enterModuleContext(patch.object(feature_flags, 'PAIRED_SETUP_ENABLED', True))


class SetupTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.a = protocol.id_text(HERE)
        self.b = protocol.id_text(B)
        self.token = protocol.id_text(b"pair token arranged for testing!".ljust(32, b"!"))
        self.key = protocol.key_id(self.token)
        self.now = 0
        self.connected = True
        self.delivered = deque()
        self.applied = []
        self.known = {
            self.a: [{"id": self.b, "token": self.token, "platform": "windows"}],
            self.b: [{"id": self.a, "token": self.token, "platform": "macos"}],
        }
        self.ends = {ident: self.make_end(ident) for ident in self.known}

    def make_end(self, ident):
        def send(_target, message):
            if not self.connected:
                return False
            self.delivered.append((ident, _target, message))
            return True

        def apply(peer, feature, value):
            self.applied.append((ident, peer, feature, value))
            return True

        return setup_once.Setup(setup_once.journal(self.root / ident), lambda: self.known[ident],
                                send, apply, lambda *_: False, own_id=ident, clock=lambda: self.now)

    def deliver(self):
        while self.delivered:
            source, target, message = self.delivered.popleft()
            self.ends[target].receive(source, self.key, message)

    def test_offline_edit_survives_restart_and_prompts_only_once(self):
        self.connected = False
        sender, receiver = self.ends[self.a], self.ends[self.b]
        self.assertTrue(sender.change("file_staging", True))
        self.assertEqual((self.b,), sender.pending(setup_once.TRANSFER_FEATURES))
        self.assertEqual("Will set up on Work PC when it's connected",
                         setup_once.status_text(sender, setup_once.TRANSFER_FEATURES,
                                                lambda _: "Work PC", lambda _: (False, False)))
        sender = self.ends[self.a] = self.make_end(self.a)
        self.connected = True
        sender.tick()
        self.deliver()
        self.assertEqual(((self.a, "file_staging"),), receiver.prompts())
        self.assertEqual([], self.applied)
        self.assertEqual((), sender.pending(setup_once.TRANSFER_FEATURES))
        self.assertEqual("ask", sender.decision(self.b, "file_staging"))
        receiver = self.ends[self.b] = self.make_end(self.b)
        self.assertTrue(receiver.answer(self.a, "file_staging", True))
        self.deliver()
        self.assertEqual("allowed", sender.decision(self.b, "file_staging"))
        self.assertEqual([(self.b, self.a, "file_staging", True)], self.applied)
        for value in (False, True):
            sender.change("file_staging", value)
            self.deliver()
        self.assertEqual((), receiver.prompts())
        self.assertEqual(1, len(self.applied))

    def test_not_now_survives_restart_and_a_new_setup_attempt(self):
        sender, receiver = self.ends[self.a], self.ends[self.b]
        sender.change("clipboard_send", True)
        self.deliver()
        self.assertTrue(receiver.answer(self.a, "clipboard_send", False))
        self.deliver()
        receiver = self.ends[self.b] = self.make_end(self.b)
        for value in (False, True):
            sender.change("clipboard_send", value)
            self.deliver()
        self.assertEqual((), receiver.prompts())
        self.assertEqual([], self.applied)

    def test_portal_size_position_and_opacity_apply_without_consent(self):
        values = setup_once.portal_preferences(dict(enabled=True, size="large",
                                                    position="top_left", idle_opacity=70))
        sender, receiver = self.ends[self.a], self.ends[self.b]
        sender.change("portal", values, peer=self.b)
        self.deliver()
        self.assertEqual([(self.b, self.a, "portal", values)], self.applied)
        self.assertEqual((), receiver.prompts())
        self.assertEqual((), sender.pending(setup_once.TRANSFER_FEATURES))

    def test_offline_portal_retarget_withdraws_only_its_own_request(self):
        sender, receiver = self.ends[self.a], self.ends[self.b]
        off = pinned_portal.normalise({})
        on = dict(off, peer_id=self.b, enabled=True, receive_enabled=True)
        self.connected = False
        sender.change_many(setup_once.portal_changes(off, on), portal=True)
        sender.change_many(setup_once.portal_changes(on, off), portal=True)
        self.connected = True
        self.now += setup_once.RETRY_SECONDS
        sender.tick()
        self.deliver()
        self.assertFalse(receiver.prompts())
        self.assertFalse(any(value["enabled"] for _, _, feature, value in self.applied if feature == "portal"))
        self.assertFalse(any(value for _, _, feature, value in self.applied if feature == "portal_arrival"))
        sender.change("files_receive", True)
        sender.change_many(setup_once.portal_changes(off, on), portal=True)
        sender.change_many(setup_once.portal_changes(on, off), portal=True)
        self.deliver()
        self.assertEqual(((self.a, "files_receive"),), receiver.prompts())

    def test_can_restore_a_local_preference_after_a_remote_edit(self):
        sender, receiver = self.ends[self.a], self.ends[self.b]
        sender.change("portal_arrival", True)
        self.deliver()
        receiver.change("portal_arrival", False)
        self.deliver()
        sender.change("portal_arrival", True)
        self.deliver()
        self.assertEqual([True, False, True], [change[-1] for change in self.applied])

    def test_prompt_answer_matches_pairing_and_revision_and_suppresses_remote_input(self):
        answers = []
        applied = Mock(return_value=True)
        responder = Mock()
        book = SimpleNamespace(peers=lambda: self.known[self.b])
        def show(name, feature, answer):
            self.assertTrue(book.setup_consent_active)
            responder.release_for_consent.assert_called()
            answers.append(answer)
            return True

        app = setup_once.DesktopSetup(setup_once.journal(self.root / "prompt"), book, self.b,
                                      lambda _: (False, None), str, applied, lambda *_: False,
                                      show, lambda: None, lambda: responder)
        request = setup_once.Setup._message("set", "control_receive", 1, value=True)
        app.receive(self.a, self.key, request)
        app.poll()
        self.assertEqual(len(answers), 1)
        for revision, value in [(2, False), (3, True)]:
            app.receive(self.a, self.key, setup_once.Setup._message(
                "set", "control_receive", revision, value=value))
        answers[0](True)
        self.assertFalse(book.setup_consent_active)
        applied.assert_not_called()
        app.poll()
        new_token = protocol.id_text(b"r" * 32)
        self.known[self.b][0]["token"] = new_token
        app.receive(self.a, protocol.key_id(new_token), request)
        answers[1](True)
        applied.assert_not_called()
        app.poll()
        answers[1](True)
        self.assertTrue(book.setup_consent_active)
        answers[2](True)
        applied.assert_called_once_with(self.a, "control_receive", True)
        self.assertFalse(book.setup_consent_active)

    def test_declining_setup_still_allows_an_explicit_attended_view_request(self):
        book = SimpleNamespace(peers=lambda: self.known[self.a])
        sent = []
        app = setup_once.DesktopSetup(setup_once.journal(self.root / "screen"), book, self.a,
                                      lambda _: (True, sent.append), str, Mock(), lambda *_: False,
                                      Mock(), lambda: None, lambda: None)
        self.assertTrue(app.setup_screen(self.b))
        self.assertTrue(app.setup_screen(self.b))
        app.receive(self.b, self.key, setup_once.Setup._message("ack", "screen_view", 1,
                                                               decision="declined"))
        self.assertFalse(app.setup_screen(self.b))
        self.assertFalse(app.can_set_up_screen(self.b))
        self.assertEqual(len(sent), 1)

    def test_setup_uses_the_same_screen_binding_as_the_viewer_and_revokes_it(self):
        capture = Mock()
        capture.main_display_binding.return_value = "display-1"
        store = pip.approval_store(self.root / "viewer")
        service = pip.Service(capture, approvals=store)
        self.addCleanup(service.close)
        self.assertTrue(service.setup_display(self.a, self.key))
        for i, (key, expected) in enumerate(((self.key, "display-1"), (b"x" * 16, None),
                                             (self.key, None))):
            if i == 2:
                self.assertTrue(service.setup_display(self.a, self.key, revoke=True))
            link = object()
            service.attach(link, self.a, "Desk", {pip.CAPABILITY}, lambda _: True, pairing=key)
            self.assertEqual(service._remembered(service._peers[link]), expected)
            service.detach(link)

    def test_concurrent_portal_edits_converge_on_the_same_author(self):
        for ident, size in ((self.a, "small"), (self.b, "large")):
            self.ends[ident].change("portal", setup_once.portal_preferences({"size": size}))
        self.deliver()
        self.assertEqual(1, len(self.applied))
        self.assertEqual(max(self.a, self.b), self.applied[0][1])

    def test_repair_drops_old_queue_and_approval(self):
        sender, receiver = self.ends[self.a], self.ends[self.b]
        sender.change("screen_view", True)
        self.deliver()
        self.assertTrue(receiver.answer(self.a, "screen_view", True))
        self.assertTrue(receiver.granted(self.a, "screen_view"))
        self.known[self.b][0]["token"] = protocol.id_text(b"x" * 32)
        self.assertFalse(receiver.granted(self.a, "screen_view"))
        receiver.receive(self.a, self.key, setup_once.Setup._message(
            "set", "screen_view", 99, value=True))
        self.assertEqual((), receiver.prompts())

    def test_unacknowledged_edit_retries_after_failed_delivery(self):
        sender = self.ends[self.a]
        sender.change("files_receive", True)
        first = self.delivered.popleft()
        self.now += setup_once.RETRY_SECONDS
        sender.tick()
        self.assertEqual(first, self.delivered[0])
        self.deliver()
        self.assertEqual((), sender.pending(setup_once.TRANSFER_FEATURES))

    def test_setup_cannot_change_audio_permissions_or_device_choices(self):
        for feature in ("mic_send", "mic_receive", "sound_send", "sound_receive"):
            message = setup_once.Setup._message("set", feature, 1, value=True)
            self.assertIsNone(setup_once.read(message))
        portal = setup_once.portal_preferences({"enabled": True})
        self.assertIsNone(setup_once.read(setup_once.Setup._message(
            "set", "portal", 1, value=dict(portal, screen_id="private"))))


class SetupTransportTests(TestCase):
    def connect(self, client_caps, server_caps):
        machine = Machine([entry(B, "Client", allow_drive=False)], caps=server_caps).start()
        self.addCleanup(machine.stop)
        side = Side(machine)
        server_seen, client_seen = [], []
        machine.book.setup_once_received = lambda *args: server_seen.append(args)
        side.book.setup_once_received = lambda *args: client_seen.append(args)
        original_identity = side.identity
        side.identity = lambda: original_identity(caps=client_caps)
        link = side.link()
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: side.ups))
        return machine, link, server_seen, client_seen

    def test_authenticated_delivery_in_both_directions(self):
        caps = (*CAPS, setup_once.CAPABILITY)
        machine, link, server_seen, client_seen = self.connect(caps, caps)
        message = setup_once.Setup._message("set", "files_receive", 1, value=True)
        self.assertTrue(link.post(message))
        self.assertTrue(machine.responder.send(B, message))
        self.assertTrue(wait_for(lambda: server_seen and client_seen))
        self.assertEqual((protocol.id_text(B), link.key_id, message), server_seen[0])
        self.assertEqual((protocol.id_text(HERE), link.key_id, message), client_seen[0])

    def test_old_peer_cannot_send_or_receive(self):
        machine, link, server_seen, client_seen = self.connect(CAPS, (*CAPS, setup_once.CAPABILITY))
        message = setup_once.Setup._message("set", "files_receive", 1, value=True)
        self.assertFalse(link.post(message))
        self.assertFalse(machine.responder.send(B, message))
        self.assertTrue(link._enqueue(message, seq=False))
        link.flush()
        self.assertFalse(server_seen)
        self.assertFalse(client_seen)
