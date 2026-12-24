"""Paired setup delivery, consent, preferences and the real transport gates."""

from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import TestCase
from unittest.mock import Mock, patch

from core import feature_flags, picture_in_picture as pip, pinned_portal, protocol, setup_once
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, HERE, Machine, entry, wait_for
from core.tests.test_link import Side


def setUpModule():
    if not feature_flags.PAIRED_SETUP_ENABLED:
        raise AssertionError('PAIRED_SETUP_ENABLED must default to True')


@made_up_time.each_test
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

    def test_switch_mute_keeps_only_the_current_approved_destination(self):
        from core import audio_product as audio
        book = SimpleNamespace(peers=lambda: self.known[self.a])
        setup = setup_once.DesktopSetup(setup_once.journal(self.root / "mixer"), book, self.a,
                                        Mock(), str, Mock(), Mock(), Mock(), Mock(), lambda: None)
        setup.queue = sender = self.ends[self.a]
        receiver = self.ends[self.b]
        feature = 'audio_switch_receive'
        route = audio.set_local_route({}, self.b)
        muted = audio.set_local_mix(route, muted=True)
        setup.audio_targets(muted)
        self.assertFalse(sender.requested(self.b, feature))
        self.assertFalse(self.delivered)
        setup.audio_targets(route)
        self.deliver()
        self.assertTrue(receiver.answer(self.a, feature, True))
        self.deliver()
        self.assertEqual(sender.decision(self.b, feature), 'allowed')
        for prefs in (muted, route, audio.set_other_apps_route(route, muted=True), muted):
            setup.audio_targets(prefs)
            self.assertFalse(self.delivered)
            self.assertTrue(receiver.granted(self.a, feature))
        setup.audio_targets(audio.set_local_route(muted, audio.ROUTE_LOCAL))
        self.deliver()
        self.assertFalse(receiver.granted(self.a, feature))
        setup.audio_targets(muted)
        self.assertFalse(sender.requested(self.b, feature))
        self.assertFalse(self.delivered)

    @patch.object(feature_flags, "PAIRED_SETUP_ENABLED", False)
    @patch.object(feature_flags, "AUDIO_SWITCH_ENABLED", True)
    def test_migration_requests_only_existing_destinations_and_withdraws_on_change(self):
        from core import audio_product, key_routes
        book = SimpleNamespace(peers=lambda: self.known[self.a])
        post = Mock(return_value=True)
        setup = setup_once.DesktopSetup(setup_once.journal(self.root / "desktop"), book, self.a,
                                       lambda peer, cap: (True, post), str, Mock(), lambda *_: False,
                                       Mock(), lambda: None, lambda: None)
        audio = audio_product.desktop_preferences(dict(local_route=self.b, output="my-speakers"))
        routes = {key: self.b for key in key_routes.MEDIA_KEYS}
        for _ in range(2):
            setup.migrate(audio, "send", "send", routes)
        self.assertEqual([call.args[0]["data"]["feature"] for call in post.call_args_list],
                         ["media_receive", "audio_switch_receive"])
        self.assertFalse(setup.queue.active_grants("media_receive"))
        self.assertEqual(audio["output"], "my-speakers")
        setup.migrate({}, "local", "off", {})
        self.assertEqual([call.args[0]["data"]["value"] for call in post.call_args_list],
                         [True, True, False, False])
        setup.change("control_receive", True, peer=self.b)
        self.assertFalse(setup.queue.requested(self.b, "control_receive"))

    def test_media_review_requires_fresh_offer_and_access_stops_on_withdrawal(self):
        sender, receiver = self.ends[self.a], self.ends[self.b]
        feature = "media_receive"
        sender.change(feature, True)
        self.deliver()
        self.assertTrue(receiver.answer(self.a, feature, False))
        self.deliver()
        self.assertIn("declined", setup_once.status_text(sender, {feature}, str, lambda _: (True, True)))
        self.assertTrue(receiver.review(self.a, feature))
        receiver.tick()
        self.deliver()
        sender.tick()
        self.deliver()
        self.assertEqual(2, receiver.prompt_id(self.a, feature)[3])
        self.assertTrue(receiver.answer(self.a, feature, True))
        self.deliver()
        self.assertEqual(sender.decision(self.b, feature), "allowed")
        self.assertEqual(receiver.active_grants(feature), (self.a,))
        sender.change(feature, False)
        self.deliver()
        self.assertFalse(receiver.active_grants(feature))
        sender.change(feature, True)
        self.deliver()
        self.assertTrue(receiver.answer(self.a, feature, True))
        self.assertFalse(receiver.prompts())
        self.assertEqual(receiver.active_grants(feature), (self.a,))

    def test_follow_answers_only_current_paired_requests_without_input_lock(self):
        book = SimpleNamespace(peers=lambda: self.known[self.b])
        service, responder, show, notice = Mock(), Mock(), Mock(), Mock()
        setup = setup_once.DesktopSetup(setup_once.journal(self.root / "follow"), book, self.b,
            Mock(), str, Mock(), Mock(), show, lambda: None, lambda: responder, notice=notice)
        state = service.approvals.snapshot.return_value
        state.state, state.revoked, state.save_pending = "off", False, False
        offer = service.hear_prompt.return_value = (self.a, object())
        self.assertTrue(setup.follow_approval(service, self.a))
        service.respond_to_hear_prompt.assert_called_once_with(offer, allow=True)
        state.revoked = True
        self.assertFalse(setup.follow_approval(service, self.a))
        service.respond_to_hear_prompt.assert_called_once()
        state.state, state.request = "incoming", "first"
        self.assertFalse(setup.follow_approval(service, self.b))
        service.respond_to_audio_approval.assert_not_called()
        self.assertTrue(setup.follow_approval(service, self.a))
        service.respond_to_audio_approval.assert_called_once_with(self.a, "first", allow=True, automatic=True)
        state.state, state.request = "waiting", "second"
        setup.follow_approval(service, self.a)
        notice.assert_not_called()
        state.state, state.grant = "approved", "second"
        for _ in range(2):
            setup.follow_approval(service, self.a)
        notice.assert_called_once_with("Also changed on " + self.a)
        show.assert_not_called()
        responder.screen_consent_available.assert_not_called()
        self.assertFalse(setup.needs_poll())

    def test_a_sound_request_that_needs_a_persons_yes_is_never_answered_for_them(self):
        book = SimpleNamespace(peers=lambda: self.known[self.b])
        setup = setup_once.DesktopSetup(setup_once.journal(self.root / "sound"), book, self.b,
            Mock(), str, Mock(), Mock(), Mock(), Mock(), lambda: None)
        service = Mock()
        state = service.approvals.snapshot.return_value
        state.state, state.revoked, state.save_pending, state.request = "incoming", False, False, "r1"
        service.needs_sound_answer.return_value = True
        self.assertFalse(setup.follow_approval(service, self.a))
        service.respond_to_audio_approval.assert_not_called()
        service.needs_sound_answer.return_value = False
        self.assertTrue(setup.follow_approval(service, self.a))
        service.respond_to_audio_approval.assert_called_once_with(self.a, "r1", allow=True, automatic=True)

    def test_follow_approval_clears_save_error_on_retry_success_and_approval(self):
        book = SimpleNamespace(peers=lambda: self.known[self.b])
        service, changed = Mock(), Mock()
        setup = setup_once.DesktopSetup(setup_once.journal(self.root / "follow-err"), book, self.b,
            Mock(), str, Mock(), Mock(), Mock(), changed, lambda: None)
        state = service.approvals.snapshot.return_value
        state.state, state.revoked, state.save_pending, state.request, state.grant = "incoming", False, False, "r1", ""

        # First attempt fails to reach the peer -> sets save error and notifies UI.
        service.respond_to_audio_approval.return_value = False
        self.assertTrue(setup.follow_approval(service, self.a))
        self.assertIn("could not reach", setup.status({"media_receive"}))
        self.assertEqual(changed.call_count, 1)

        # Retry succeeds -> clears stale save error and notifies UI.
        service.respond_to_audio_approval.return_value = True
        self.assertTrue(setup.follow_approval(service, self.a))
        self.assertEqual(setup.status({"media_receive"}), "")
        self.assertEqual(changed.call_count, 2)

        # If a failed send is followed later by approved state -> clears stale save error too.
        service.respond_to_audio_approval.return_value = False
        self.assertTrue(setup.follow_approval(service, self.a))
        self.assertIn("could not reach", setup.status({"media_receive"}))
        self.assertEqual(changed.call_count, 3)

        state.state, state.grant = "approved", "r1"
        self.assertFalse(setup.follow_approval(service, self.a))
        self.assertEqual(setup.status({"media_receive"}), "")
        self.assertEqual(changed.call_count, 4)

    def test_win_on_audio_approval_refreshes_visible_audio_page_when_handled(self):
        import ast
        from pathlib import Path

        path = Path(__file__).resolve().parents[2] / "win_app" / "kvm_bridge_win.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_on_audio_approval"
        )
        module_ast = ast.Module(body=[method], type_ignores=[])
        ns = {}
        exec(compile(module_ast, str(path), "exec"), ns)
        on_audio_approval = ns["_on_audio_approval"]

        for visible in (True, False):
            with self.subTest(visible=visible):
                page = Mock()
                page.isVisible.return_value = visible
                window = SimpleNamespace(
                    _closing=False,
                    paired_setup=Mock(follow_approval=Mock(return_value=True)),
                    audio_service=object(),
                    audio_page=page,
                    _refresh_audio_pending=Mock(),
                )
                on_audio_approval(window, self.a)
                window._refresh_audio_pending.assert_called_once()
                page.show_audio_prompt.assert_called_once_with(window, inline=True)
                if visible:
                    page.refresh.assert_called_once()
                else:
                    page.refresh.assert_not_called()

    def test_two_sided_changes_in_both_directions_notice_only_after_durable_ack(self):
        for source, target in ((self.a, self.b), (self.b, self.a)):
            with self.subTest(source=source):
                notices, edits, wire = [], [], deque()
                def desktop(own):
                    return setup_once.DesktopSetup(
                        setup_once.journal(self.root / (source + own)),
                        SimpleNamespace(peers=lambda: self.known[own]), own,
                        lambda peer, *args: (True, lambda msg: wire.append((own, peer, msg)) or True),
                        str, lambda *edit: edits.append(edit) or True, lambda *_: False,
                        self.fail, lambda: None, lambda: None, notice=notices.append)
                ends = {own: desktop(own) for own in (source, target)}
                def deliver():
                    while wire:
                        origin, dest, msg = wire.popleft()
                        for _ in range(2):
                            ends[dest].receive(origin, self.key, msg)
                for feature in ("media_receive", "audio_switch_receive", "clipboard_receive"):
                    before = len(notices)
                    ends[source].change(feature, True, peer=target)
                    self.assertEqual(len(notices), before)
                    deliver()
                    self.assertEqual(notices[before:], ["Also changed on " + target])
                    self.assertEqual(edits[-1], (source, feature, True))
                    self.assertEqual(ends[source].queue.decision(target, feature), "allowed")
                ends[target].change("clipboard_send", False, peer=source)
                deliver()
                self.assertEqual(edits[-1], (target, "clipboard_send", False))
                self.assertEqual(notices[-1], "Also changed on " + source)
                ends[source].change("clipboard_receive", True, peer=target)
                deliver()
                self.assertEqual(edits[-1], (source, "clipboard_receive", True))
                self.assertEqual(len(edits), 5)
                self.assertEqual(len(notices), 5)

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
        self.assertTrue(receiver.answer(self.a, "file_staging", True))
        self.assertEqual((), receiver.prompts())
        self.assertEqual([True, False, True], [edit[-1] for edit in self.applied])

    def test_decline_survives_replay_but_a_new_choice_replaces_it(self):
        sender, receiver = self.ends[self.a], self.ends[self.b]
        sender.change("clipboard_send", True)
        self.deliver()
        self.assertTrue(receiver.answer(self.a, "clipboard_send", False))
        self.deliver()
        receiver = self.ends[self.b] = self.make_end(self.b)
        for value in (False, True):
            sender.change("clipboard_send", value)
            self.deliver()
        self.assertEqual(((self.a, "clipboard_send"),), receiver.prompts())
        self.assertEqual([(self.b, self.a, "clipboard_send", False)], self.applied)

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

    def test_retarget_during_consent_withdraws_old_request_despite_late_receipt(self):
        sender, old = self.ends[self.a], self.ends[self.b]
        target = protocol.id_text(b"c" * 16)
        self.known[self.a].append(dict(id=target, token=protocol.id_text(b"c" * 32), platform="windows"))
        off = pinned_portal.normalise({})
        first = dict(off, peer_id=self.b, enabled=True, receive_enabled=True)
        sender.change_many(setup_once.portal_changes(off, first), portal=True)
        self.deliver()
        self.assertEqual(old.prompts(), ((self.a, "files_receive"),))
        sender.change_many(setup_once.portal_changes(first, dict(first, peer_id=target)), portal=True)
        self.delivered = deque(item for item in self.delivered if item[1] != target)
        self.deliver()
        self.assertFalse(old.answer(self.a, "files_receive", True))
        sender.receive(self.b, self.key, setup_once.Setup._message("ack", "files_receive", 1, decision="allowed"))
        self.assertEqual(sender.decision(self.b, "files_receive"), "withdrawn")
        self.assertFalse(sender.requested(self.b, "files_receive"))
        self.assertEqual(sender.pending(setup_once.TRANSFER_FEATURES), (target,))
        self.assertEqual([False], [v for _, _, feature, v in self.applied if feature == "files_receive"])

    def test_wrong_pairing_unsupported_link_and_stale_receipts_never_confirm(self):
        post, applied, notice = Mock(), Mock(return_value=True), Mock()
        route = Mock(return_value=(True, post))
        app = setup_once.DesktopSetup(setup_once.journal(self.root / "acks"),
            SimpleNamespace(peers=lambda: self.known[self.a]), self.a,
            route, str, applied, lambda *_: False, self.fail, lambda: None, lambda: None, notice=notice)
        app.change("media_receive", True, peer=self.b)
        ack = setup_once.Setup._message("ack", "media_receive", 1, decision="allowed")
        app.receive(self.b, b"wrong", ack)
        route.return_value = (True, None)
        app.receive(self.b, self.key, ack)
        self.assertTrue(app.queue.pending(setup_once.MEDIA_FEATURES))
        route.return_value = (True, post)
        app.change("media_receive", False, peer=self.b)
        app.receive(self.b, self.key, ack)
        notice.assert_not_called()
        self.assertTrue(app.queue.pending(setup_once.MEDIA_FEATURES))
        app.receive(self.b, self.key, setup_once.Setup._message("ack", "media_receive", 2, decision="withdrawn"))
        notice.assert_called_once()
        self.assertFalse(app.queue.pending(setup_once.MEDIA_FEATURES))

    def test_failed_setting_save_is_retried_without_a_success_notice_or_grant(self):
        post, notice = Mock(return_value=True), Mock()
        apply = Mock(side_effect=[False, True])
        app = setup_once.DesktopSetup(setup_once.journal(self.root / "retry"),
            SimpleNamespace(peers=lambda: self.known[self.a]), self.a,
            lambda *_: (True, post), str, apply, lambda *_: False, self.fail, lambda: None,
            lambda: None, notice=notice)
        message = setup_once.Setup._message("set", "clipboard_receive", 1, value=True)
        app.receive(self.b, self.key, message)
        self.assertFalse(app.queue.granted(self.b, "clipboard_receive"))
        self.assertEqual(post.call_args.args[0]["data"]["decision"], "ask")
        app.receive(self.b, self.key, message)
        self.assertTrue(app.queue.granted(self.b, "clipboard_receive"))
        self.assertEqual(post.call_args.args[0]["data"]["decision"], "allowed")
        notice.assert_not_called()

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

    def test_restored_prompt_needs_a_current_offer_on_a_supported_link(self):
        book = SimpleNamespace(peers=lambda: self.known[self.b])
        route = Mock(return_value=(True, Mock()))
        applied, show = Mock(return_value=True), Mock(return_value=True)

        def restart():
            return setup_once.DesktopSetup(setup_once.journal(self.root / "recipient"), book,
                self.b, route, str, applied, lambda *_: False, show, lambda: None, lambda: None)

        message = setup_once.Setup._message("set", "screen_view", 2, value=True)
        app = restart()
        app.receive(self.a, self.key, message)
        answer = show.call_args.args[-1]
        route.return_value = (False, None)
        answer(True)
        applied.assert_not_called()
        self.assertFalse(book.setup_consent_active)

        app = restart()
        route.return_value = (True, None)  # installed 1.6.1
        app.poll()
        app.receive(self.a, self.key, message)
        self.assertFalse(app.setup_screen(self.a))
        self.assertFalse(app.can_set_up_screen(self.a))
        route.return_value = (True, Mock())
        app.poll()
        app.receive(self.a, self.key, setup_once.Setup._message("set", "screen_view", 1, value=True))
        app.receive(self.a, b"x" * 16, message)
        self.assertEqual(show.call_count, 1)
        app.receive(self.a, self.key, message)
        self.assertEqual(show.call_count, 2)
        show.call_args.args[-1](False)
        restart().receive(self.a, self.key, message)
        self.assertEqual(show.call_count, 2)
        applied.assert_not_called()

    def test_active_input_defers_screen_consent_and_invalidates_late_approval(self):
        book = SimpleNamespace(peers=lambda: self.known[self.b])
        applied, show, responder = Mock(), Mock(return_value=True), Mock()
        responder.screen_consent_available.return_value = False
        app = setup_once.DesktopSetup(setup_once.journal(self.root / "failed-release"), book,
            self.b, lambda _: (True, Mock()), str, applied, lambda *_: False,
            show, lambda: None, lambda: responder)
        app.receive(self.a, self.key, setup_once.Setup._message("set", "screen_view", 1, value=True))
        self.assertFalse(book.setup_consent_active)
        show.assert_not_called()
        applied.assert_not_called()
        responder.screen_consent_available.return_value = True
        app.poll()
        self.assertTrue(book.setup_consent_active)
        book.setup_consent_active = False  # Input resumed before the answer.
        show.call_args.args[-1](True)
        applied.assert_not_called()
        app.receive(self.a, self.key, setup_once.Setup._message("set", "screen_view", 1, value=True))
        show.call_args.args[-1](True)
        applied.assert_called_once_with(self.a, "screen_view", True)

    def test_saved_screen_setup_requires_current_capability_and_pairing(self):
        capture = Mock()
        capture.main_display_binding.return_value = "display-1"
        store = pip.approval_store(self.root / "viewer")
        service = pip.Service(capture, approvals=store)
        self.addCleanup(service.close)
        self.assertTrue(service.setup_display(self.a, self.key))
        caps = {pip.CAPABILITY, setup_once.CAPABILITY}
        for key, offered, enabled, expected in (
                (self.key, caps, True, "display-1"), (b"x" * 16, caps, True, None),
                (self.key, {pip.CAPABILITY}, True, None), (self.key, caps, False, None)):
            link = object()
            service.attach(link, self.a, "Desk", offered, lambda _: True, pairing=key)
            with patch.object(feature_flags, "PAIRED_SETUP_ENABLED", enabled):
                self.assertEqual(service._remembered(service._peers[link]), expected)
            service.detach(link)

    def test_screen_revoke_stops_capture_and_invalidates_queued_approval(self):
        capture = Mock()
        capture.main_display_binding.return_value = "main"
        store = pip.approval_store(self.root / "viewer")
        service = pip.Service(capture, approvals=store)
        self.addCleanup(service.close)
        caps = {pip.CAPABILITY, setup_once.CAPABILITY}
        service.attach("link", self.a, "Desk", caps, lambda _: True, pairing=self.key)
        for i, active in enumerate((True, False)):
            self.assertTrue(service.setup_display(self.a, self.key))
            request = dict(type=pip.MESSAGE, action="request", request=str(i) * 32)
            self.assertTrue(service.handle("link", request))
            _, approve, remembered = capture.request_for_pair.call_args.args
            self.assertEqual(remembered, "main")
            if active:
                approve(True)
            self.assertTrue(service.setup_display(self.a, self.key, revoke=True))
            approve(True, "old")
            self.assertFalse(service.needs_tick())
            self.assertFalse(service.consent_pending.is_set())
            self.assertIsNone(service._remembered(service._peers["link"]))
            # A cancelled prompt normally throttles the next request.
            service.detach("link")
            service.attach("link", self.a, "Desk", caps, lambda _: True, pairing=self.key)
        self.assertEqual(capture.stop.call_count, 2)

    def test_failed_consent_save_cannot_leave_a_hidden_screen_grant(self):
        sender, receiver = self.ends[self.a], self.ends[self.b]
        sender.change("screen_view", True)
        self.deliver()
        with patch.object(receiver._store, "save", side_effect=OSError), self.assertLogs(setup_once.LOGGER):
            self.assertFalse(receiver.answer(self.a, "screen_view", True))
        self.assertFalse(self.applied)
        self.assertFalse(receiver.granted(self.a, "screen_view"))
        with patch.object(receiver, "_apply", return_value=False):
            self.assertFalse(receiver.answer(self.a, "screen_view", True))
        self.assertEqual(self.make_end(self.b).prompts(), ((self.a, "screen_view"),))
        self.assertEqual(sender.decision(self.b, "screen_view"), "ask")

    def test_offline_revoke_survives_restart_and_overrides_late_approval(self):
        sender, receiver = self.ends[self.a], self.ends[self.b]
        for feature in setup_once.FEATURES:
            sender.change(feature, True)
            self.deliver()
            self.assertTrue(receiver.answer(self.a, feature, True))
            self.deliver()
            self.assertEqual(sender.decision(self.b, feature), "allowed")
        self.connected = False
        self.assertTrue(receiver.revoke(self.a, "screen_view"))
        for feature in setup_once.MEDIA_FEATURES:
            self.assertTrue(receiver.revoke(self.a, feature))
        receiver.change("control_send", False, peer=self.a)
        receiver.change("clipboard_receive", False)
        self.assertTrue(receiver.granted(self.a, "control_send"))
        self.assertTrue(receiver.granted(self.a, "clipboard_receive"))
        for feature in ("keyboard_layout", "shared_pointer", "files_receive", "file_staging"):
            receiver.change(feature, False)
        receiver = self.ends[self.b] = self.make_end(self.b)
        self.assertTrue(receiver.needs_poll())
        self.connected = True
        receiver.tick()
        self.deliver()
        self.assertFalse(receiver.needs_poll())
        for feature in setup_once.FEATURES:
            expected = "allowed" if feature in ("control_send", "clipboard_receive") else "declined"
            sender.receive(self.b, self.key, setup_once.Setup._message("ack", feature, 1, decision="allowed"))
            self.assertEqual(sender.decision(self.b, feature), expected)
            receiver.receive(self.a, self.key, setup_once.Setup._message("set", feature, 1, value=True))
            self.assertEqual(receiver.granted(self.a, feature), expected == "allowed")
        self.assertFalse(receiver.prompts())
        self.assertEqual(sum(v is True for *_, v in self.applied), len(setup_once.FEATURES))
        self.assertEqual({f for _, _, f, v in self.applied if not v},
                         {"control_send", "clipboard_receive", "keyboard_layout", "shared_pointer",
                          "files_receive", "file_staging"})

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


    def test_161_peer_with_media_setup_only_reports_update_needed_for_control_features(self):
        book = SimpleNamespace(peers=lambda: self.known[self.a])
        media_post = Mock(return_value=True)

        def route(peer, cap=setup_once.CAPABILITY):
            if cap == setup_once.MEDIA_CAPABILITY:
                return True, media_post
            return True, None

        setup = setup_once.DesktopSetup(setup_once.journal(self.root / "peer161"), book, self.a,
                                        route, lambda _: "Desk", Mock(), lambda *_: False,
                                        Mock(), lambda: None, lambda: None)
        self.assertFalse(setup.can_set_up_screen(self.b))
        self.assertFalse(setup.setup_screen(self.b))
        self.assertTrue(setup.change("shared_pointer", True, peer=self.b))
        self.assertEqual(setup.status(setup_once.CONTROL_FEATURES),
                         "Update Beamer on Desk to finish setup")
        media_post.assert_not_called()
        setup.media_targets({self.b})
        self.assertEqual([call.args[0]["data"]["feature"] for call in media_post.call_args_list],
                         ["media_receive"])

    def test_can_set_up_screen_uses_supplied_peer_snapshot(self):
        peers_mock = Mock(side_effect=AssertionError("peers() must not read a second snapshot"))
        book = SimpleNamespace(peers=peers_mock)
        setup = setup_once.DesktopSetup(setup_once.journal(self.root / "snapshot-reuse"), book, self.a,
                                        lambda _peer, _cap=setup_once.CAPABILITY: (False, None),
                                        lambda _: "Desk", Mock(), lambda *_: False,
                                        Mock(), lambda: None, lambda: None)
        self.assertTrue(setup.can_set_up_screen(self.b, peers=self.known[self.a]))
        peers_mock.assert_not_called()

    def _route_for(self, ident):
        def route(peer, _cap=setup_once.CAPABILITY):
            if not self.connected:
                return False, None
            return True, lambda msg: (self.delivered.append((ident, peer, msg)), True)[1]
        return route

    def test_disconnected_startup_tick_does_not_throttle_media_setup_on_connect(self):
        from core import key_routes
        self.connected = False
        book_a = SimpleNamespace(peers=lambda: self.known[self.a], setup_once_received=None)
        book_b = SimpleNamespace(peers=lambda: self.known[self.b], setup_once_received=None)
        sender = setup_once.DesktopSetup(
            setup_once.journal(self.root / "mac_startup"), book_a, self.a,
            self._route_for(self.a),
            str, lambda *_: True, lambda *_: False, lambda *_: False, lambda: None, lambda: None)
        target = setup_once.DesktopSetup(
            setup_once.journal(self.root / "win_startup"), book_b, self.b,
            self._route_for(self.b),
            str, lambda *_: True, lambda *_: False, lambda *_: False, lambda: None, lambda: None)

        # Persist target while offline, then cold-restart from disk and run migrate + poll offline.
        routes = {name: self.b for name in key_routes.MEDIA_KEYS}
        sender.migrate(None, "send", "send", routes)
        sender.poll()
        self.assertEqual(len(self.delivered), 0)

        restarted = setup_once.DesktopSetup(
            setup_once.journal(self.root / "mac_startup"), book_a, self.a,
            self._route_for(self.a),
            str, lambda *_: True, lambda *_: False, lambda *_: False, lambda: None, lambda: None)
        restarted.queue._clock = lambda: self.now
        restarted.migrate(None, "send", "send", routes)
        restarted.poll()
        self.assertEqual(len(self.delivered), 0)

        # Link connects immediately (now is still 0, well inside RETRY_SECONDS): must bind at once.
        self.connected = True
        restarted.peer_connected(self.b)
        while self.delivered:
            source, dest, message = self.delivered.popleft()
            (target if dest == self.b else restarted).receive(source, self.key, message)
        self.assertTrue(target.media_allowed(self.a, self.key))
        self.assertEqual(restarted.queue.decision(self.b, "media_receive"), "allowed")

    def test_ensure_media_grant_reapplies_same_revision_without_overriding_declined(self):
        book_a = SimpleNamespace(peers=lambda: self.known[self.a], setup_once_received=None)
        book_b = SimpleNamespace(peers=lambda: self.known[self.b], setup_once_received=None)
        sender = setup_once.DesktopSetup(
            setup_once.journal(self.root / "mac_grant"), book_a, self.a,
            self._route_for(self.a),
            str, lambda *_: True, lambda *_: False, lambda *_: False, lambda: None, lambda: None)
        target = setup_once.DesktopSetup(
            setup_once.journal(self.root / "win_grant"), book_b, self.b,
            self._route_for(self.b),
            str, lambda *_: True, lambda *_: False, lambda *_: False, lambda: None, lambda: None)

        sender.media_targets({self.b})
        while self.delivered:
            source, dest, message = self.delivered.popleft()
            (target if dest == self.b else sender).receive(source, self.key, message)
        self.assertEqual(sender.queue.decision(self.b, "media_receive"), "allowed")

        # Target loses its setup-once journal on reinstall/restore; ensure_media_grant re-applies rev 1.
        fresh_target = setup_once.DesktopSetup(
            setup_once.journal(self.root / "win_grant_fresh"), book_b, self.b,
            self._route_for(self.b),
            str, lambda *_: True, lambda *_: False, lambda *_: False, lambda: None, lambda: None)
        self.assertFalse(fresh_target.media_allowed(self.a, self.key))
        self.assertTrue(sender.ensure_media_grant(self.b))
        while self.delivered:
            source, dest, message = self.delivered.popleft()
            (fresh_target if dest == self.b else sender).receive(source, self.key, message)
        self.assertTrue(fresh_target.media_allowed(self.a, self.key))
        self.assertEqual(sender.queue._state[self.b]["out"]["media_receive"]["revision"], 1)

        # When target revokes media keys, ensure_media_grant respects declined and never re-enables.
        fresh_target.revoke_media(self.a)
        while self.delivered:
            source, dest, message = self.delivered.popleft()
            (fresh_target if dest == self.b else sender).receive(source, self.key, message)
        self.assertEqual(sender.queue.decision(self.b, "media_receive"), "declined")
        self.assertFalse(sender.ensure_media_grant(self.b))
        self.assertFalse(fresh_target.media_allowed(self.a, self.key))


@made_up_time.each_test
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

    @patch.object(feature_flags, "PAIRED_SETUP_ENABLED", False)
    def test_media_only_link_cannot_configure_other_features(self):
        caps = (*CAPS, setup_once.MEDIA_CAPABILITY)
        machine, link, server_seen, client_seen = self.connect(caps, caps)
        for feature in ("control_receive", "screen_view", "files_receive", "mic_send"):
            message = setup_once.Setup._message("set", feature, 1, value=True)
            self.assertFalse(link.post(message))
            self.assertFalse(machine.responder.send(B, message))
        message = setup_once.Setup._message("set", "media_receive", 1, value=True)
        self.assertTrue(link.post(message))
        self.assertTrue(machine.responder.send(B, message))
        self.assertTrue(wait_for(lambda: server_seen and client_seen))
        self.assertEqual([m[2] for m in server_seen], [message])
        self.assertEqual([m[2] for m in client_seen], [message])

    def test_old_peer_cannot_send_or_receive(self):
        self.check_legacy_link(CAPS, (*CAPS, setup_once.CAPABILITY))

    def test_old_responder_cannot_send_or_receive(self):
        self.check_legacy_link((*CAPS, setup_once.CAPABILITY), CAPS)

    def test_161_peer_without_setup_once_keeps_media_setup_and_blocks_paired_setup(self):
        full = (*CAPS, setup_once.CAPABILITY, setup_once.MEDIA_CAPABILITY)
        peer_161 = (*CAPS, setup_once.MEDIA_CAPABILITY)
        for client_caps, server_caps in ((full, peer_161), (peer_161, full)):
            with self.subTest(client_has_setup=setup_once.CAPABILITY in client_caps):
                machine, link, server_seen, client_seen = self.connect(client_caps, server_caps)
                self.assertTrue(link.live())
                self.assertFalse(setup_once.outgoing_link(link, setup_once.CAPABILITY))
                self.assertTrue(setup_once.outgoing_link(link, setup_once.MEDIA_CAPABILITY))
                for feature in ("files_receive", "shared_pointer", "screen_view"):
                    blocked = setup_once.Setup._message("set", feature, 1, value=True)
                    self.assertFalse(link.post(blocked))
                    self.assertFalse(machine.responder.send(B, blocked))
                media_msg = setup_once.Setup._message("set", "media_receive", 1, value=True)
                self.assertTrue(link.post(media_msg))
                self.assertTrue(machine.responder.send(B, media_msg))
                self.assertTrue(wait_for(lambda: server_seen and client_seen))
                self.assertEqual([m[2] for m in server_seen], [media_msg])
                self.assertEqual([m[2] for m in client_seen], [media_msg])

    def check_legacy_link(self, client_caps, server_caps):
        machine, link, server_seen, client_seen = self.connect(client_caps, server_caps)
        self.assertTrue(link.live())
        self.assertFalse(setup_once.outgoing_link(link))
        message = setup_once.Setup._message("set", "files_receive", 1, value=True)
        self.assertFalse(link.post(message))
        self.assertFalse(machine.responder.send(B, message))
        self.assertTrue(link._enqueue(message, seq=False))
        link.flush()
        self.assertFalse(server_seen)
        self.assertFalse(client_seen)
