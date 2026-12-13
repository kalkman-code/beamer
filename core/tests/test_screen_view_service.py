import unittest
import threading
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from typing import Optional

from core.tests.responder_harness import reset_receiver_cursor
from core import idle_quiet, receiver, screen_view_contract
from core import screen_ink
from core import video_contract
from core.tests.test_audio_security import pair as paired_links
from core.screen_view_service import ScreenViewService, request_message
from core.video_congestion import VideoSender


class _Video:
    def stop(self):
        pass


class _DatagramSocket:
    def bind(self, _address):
        pass

    def setblocking(self, _enabled):
        pass

    def getsockname(self):
        return "127.0.0.1", 12345

    def sendto(self, _payload, _address):
        return 0

    def close(self):
        pass


class _Decoder:
    def __init__(self):
        self.closed = False

    def decode(self, *_args):
        pass

    def close(self):
        self.closed = True


class _Session:
    def __init__(self, local, peer):
        self._media_peer = (local, peer)
        self._media_revoked = False

    def video_session(self, *_args, **_kwargs):
        return _Video()


class _Source:
    def __init__(self):
        self.stopped = []
        self.keyframes = 0

    def available(self):
        return True

    def observe_safety(self):
        return True

    def request_approval(self, *_args):
        pass

    def stop(self, reason):
        self.stopped.append(reason)

    def request_keyframe(self):
        self.keyframes += 1
        return True


class _HashableLink(SimpleNamespace):
    __hash__ = object.__hash__


class _AcceptedChannel:
    def __init__(self, binding):
        self.binding = binding
        self.states = []
        self._lock = threading.RLock()

    def revoke(self):
        with self._lock:
            pass

    def observe(self, state):
        with self._lock:
            self.states.append(state)

    def check_pending(self):
        pass


class _AcceptedVideo:
    def __init__(self, channel):
        self.channel = channel

    def finish(self, *_args, **_kwargs):
        return self.channel

    def stop(self):
        pass


class ScreenViewServiceTests(unittest.TestCase):
    def setUp(self):
        self.local = b"l" * 16
        self.peer = b"p" * 16
        self.messages = []
        self.decoders = []
        def make_decoder(_profile):
            decoder = _Decoder()
            self.decoders.append(decoder)
            return decoder
        self.decoder = make_decoder
        self.service = ScreenViewService(decoder=self.decoder, start_worker=False,
                                         socket_factory=lambda *_args: _DatagramSocket())
        self.caps = ("video-v1", screen_view_contract.CAPABILITY)
        self.assertTrue(self.service.attach(
            self.peer, _Session(self.local, self.peer), "127.0.0.1",
            self.caps, self.caps, self._post,
        ))

    def _post(self, message):
        self.messages.append(message)
        return True

    def tearDown(self):
        self.service.close()

    def test_request_pending_and_cancel_are_single_transition(self):
        request = self.service.request(self.peer)
        self.assertIsNotNone(request)
        self.assertEqual(self.messages[0]["type"], "screen_view_request")
        pending = {
            "type": "screen_view_result", "version": 1, "request": request,
            "status": "pending", "reason": "approval-required",
        }
        self.assertTrue(self.service.result(self.peer, pending))
        self.assertFalse(self.service.result(self.peer, pending))
        self.assertTrue(self.service.cancel(self.peer))
        self.assertEqual(self.messages[-1], {
            "type": "screen_view_cancel", "version": 1, "request": request,
        })
        self.assertFalse(self.service.cancel(self.peer))

    def test_inactive_detach_does_not_stop_another_video_controller(self):
        video = mock.Mock()
        self.service.peers[self.peer.hex()].video = video
        self.assertTrue(self.service.detach(self.peer))
        video.stop.assert_not_called()

    def test_issued_controls_are_bound_to_session_and_current_generation(self):
        self.service.source = _Source()
        item = self.service.peers[self.peer.hex()]
        self.assertTrue(self.service.handle(self.peer, request_message('a' * 32, 'small')))
        pending = self.messages[-1]
        self.assertTrue(self.service.may_send(self.peer, pending, session=item.session))
        self.assertFalse(self.service.may_send(self.peer, pending, session=object()))
        self.assertTrue(self.service.cancel(self.peer))
        self.assertFalse(self.service.may_send(self.peer, pending, session=item.session))
        self.assertTrue(self.service.may_send(self.peer, self.messages[-1], session=item.session))

    def test_local_video_ownership_rejects_request_before_consent(self):
        source = _Source()
        source.request_approval = mock.Mock()
        self.service.source = source
        self.service.peers[self.peer.hex()].available = lambda: False
        self.assertTrue(self.service.handle(self.peer, request_message('a' * 32, 'small')))
        self.assertEqual(self.messages[-1]['status'], 'busy')
        source.request_approval.assert_not_called()
        self.assertFalse(self.service.input_suppressed.is_set())

    def test_viewer_limit_and_source_negotiation_cannot_be_overwritten(self):
        peers = [self.peer]
        for number in (2, 3, 4):
            peer = bytes([number]) * 16
            peers.append(peer)
            self.assertTrue(self.service.attach(
                peer, _Session(self.local, peer), "127.0.0.1", self.caps, self.caps,
                lambda _message: True,
            ))
        self.assertTrue(all(self.service.request(peer) for peer in peers[:3]))
        self.assertIsNone(self.service.request(peers[3]))
        item = self.service.peers[peers[3].hex()]
        request = "7" * 32
        item.request = request
        item.request_direction = "source"
        item.media_pending = True
        self.service._source_peer = peers[3].hex()
        self.service._source_request = request
        self.assertIsNone(self.service.request(peers[3]))
        self.assertEqual(item.request, request)
        self.assertEqual(item.request_direction, "source")
        self.assertTrue(item.media_pending)

    def test_source_stop_revokes_and_stops_before_network_notifications(self):
        events = []

        class _Channel:
            binding = {"stream": "b" * 32, "source": self.local.hex(),
                       "destination": self.peer.hex(), "grant": "c" * 32, "epoch": 1}

            def revoke(self):
                events.append("revoke")

        class _StopSource(_Source):
            def stop(self, reason):
                events.append("source-stop")
                super().stop(reason)

        source = _StopSource()
        self.service.source = source
        item = self.service.peers[self.peer.hex()]
        item.channel = _Channel()
        item.request = "a" * 32
        item.request_direction = "source"
        item.request_pending = False
        item.media_pending = True
        self.service._source_peer = self.peer.hex()
        self.service._source_request = item.request
        item.post = lambda message: (events.append(message["type"]) or True)
        self.service._stop_source("local-stop", notify=True)
        self.assertEqual(events[:3], ["revoke", "source-stop", "video_state"])
        self.assertIsNone(self.service._source_peer)
        self.assertIsNotNone(self.service.request(self.peer))

    def test_viewer_cancel_revokes_before_network_notification(self):
        events = []
        item = self.service.peers[self.peer.hex()]
        request = self.service.request(self.peer)
        item.channel = SimpleNamespace(revoke=lambda: events.append("revoke"))
        item.post = lambda message: (events.append(message["type"]) or True)
        self.assertTrue(self.service.cancel(self.peer, request_id=request))
        self.assertEqual(events, ["revoke", "screen_view_cancel"])

    def test_first_safety_timeout_cancels_unattached_viewer_channel(self):
        item = self.service.peers[self.peer.hex()]
        request = self.service.request(self.peer)
        item.request_direction = "viewer"
        item.media_pending = True
        item.channel = SimpleNamespace(
            check_pending=mock.Mock(side_effect=ValueError("safety expired")),
            revoke=lambda: None,
        )
        self.service.tick()
        self.assertFalse(item.media_pending)
        self.assertEqual(item.last_state, "stopped")
        self.assertEqual(item.request, "")
        self.assertEqual(self.messages[-1]["type"], "screen_view_cancel")

    def test_terminal_result_closes_pending_request_once(self):
        request = self.service.request(self.peer)
        pending = {"type": "screen_view_result", "version": 1, "request": request,
                   "status": "pending", "reason": "approval-required"}
        terminal = {"type": "screen_view_result", "version": 1, "request": request,
                    "status": "declined", "reason": "declined"}
        self.assertTrue(self.service.result(self.peer, pending))
        self.assertFalse(self.service.result(self.peer, pending))
        self.assertTrue(self.service.result(self.peer, terminal))
        self.assertFalse(self.service.result(self.peer, terminal))
        self.assertEqual(self.service.peers[self.peer.hex()].last_state, "declined")

    def test_rejects_unbound_and_unnegotiated_links(self):
        session = _Session(self.local, self.peer)
        session._media_revoked = True
        self.assertFalse(self.service.attach(
            b"q" * 16, session, "127.0.0.1", self.caps, self.caps, lambda _message: True,
        ))
        self.assertFalse(self.service.attach(
            b"q" * 16, _Session(self.local, b"q" * 16), "127.0.0.1",
            ("video-v1",), ("video-v1",), lambda _message: True,
        ))

    def test_presentation_and_status_fences_require_current_live_authority(self):
        item = self.service.peers[self.peer.hex()]
        request = "f" * 32
        item.request = request
        item.request_direction = "viewer"
        item.generation = 4
        item.channel = SimpleNamespace(check_live=lambda: True, revoke=lambda: None)
        item.receiver = object()
        self.assertTrue(self.service.is_current(self.peer, request, 4))
        self.assertTrue(self.service.is_current_state(self.peer, request, 4))
        item.session._media_revoked = True
        self.assertFalse(self.service.is_current(self.peer, request, 4))
        item.session._media_revoked = False
        item.channel.check_live = mock.Mock(side_effect=ValueError("expired"))
        self.assertFalse(self.service.is_current(self.peer, request, 4))
        item.request = ""
        item.terminal = request
        self.assertTrue(self.service.is_current_state(self.peer, request, 4))
        item.generation += 1
        self.assertFalse(self.service.is_current_state(self.peer, request, 4))

    def test_inbound_request_fails_closed_without_source(self):
        message = request_message("a" * 32, "expanded")
        self.assertTrue(self.service.handle(self.peer, message))
        self.assertEqual(self.messages[-1]["type"], "screen_view_result")
        self.assertEqual(self.messages[-1]["status"], "unavailable")
        self.assertEqual(self.messages[-1]["request"], "a" * 32)

    def test_source_role_rejects_reverse_result_and_offer(self):
        request = "a" * 32
        item = self.service.peers[self.peer.hex()]
        item.request = request
        item.request_direction = "source"
        item.request_pending = True
        self.service._source_peer = self.peer.hex()
        self.service._source_request = request
        terminal = {"type": "screen_view_result", "version": 1, "request": request,
                    "status": "stopped", "reason": "stopped"}
        self.assertFalse(self.service.handle(self.peer, terminal))
        offer = {"type": "video_offer", "version": 1,
                 "source": self.peer.hex(), "destination": self.local.hex(),
                 "stream": "b" * 32, "grant": "c" * 32, "epoch": 1,
                 "display": "1", "config": "d" * 32, "profile": "expanded",
                 "codec": video_contract.CODEC, "port": 12345}
        self.assertFalse(self.service.handle(self.peer, offer))

    def test_source_acceptance_ends_request_deadline_and_local_stop_revokes(self):
        source = _Source()
        self.service.source = source
        item = self.service.peers[self.peer.hex()]
        request = "a" * 32
        item.request = request
        item.request_direction = "source"
        item.request_pending = True
        item.request_deadline = 10
        item.media_pending = True
        item.offer_sent = True
        item.safety_observed_at = self.service.clock()
        item.video = _AcceptedVideo(_AcceptedChannel({
            "stream": "b" * 32, "source": self.local.hex(), "destination": self.peer.hex(),
            "grant": "c" * 32, "epoch": 1,
        }))
        self.service._source_peer = self.peer.hex()
        self.service._source_request = request
        accepted = {"type": "video_accept", "version": 1,
                    "source": self.local.hex(), "destination": self.peer.hex(),
                    "stream": "b" * 32, "grant": "c" * 32, "epoch": 1,
                    "display": "1", "config": "d" * 32, "profile": "expanded",
                    "codec": video_contract.CODEC, "port": 12345}
        with mock.patch("core.screen_view_service.VideoSender", return_value=object()):
            self.assertTrue(self.service._incoming_accept(self.peer.hex(), item, accepted))
        self.assertFalse(item.request_pending)
        self.assertEqual(item.request_deadline, 0)
        self.service._declined(self.peer.hex(), request, self.service._source_generation, "declined")
        self.assertEqual(source.stopped, [])
        self.assertTrue(self.service.cancel(self.peer, "local-stop"))
        self.assertEqual(source.stopped, ["local-stop"])

    def test_source_acceptance_does_not_report_live_before_safety_observation(self):
        self.service.source = _Source()
        item = self.service.peers[self.peer.hex()]
        item.request = "a" * 32
        item.request_direction = "source"
        item.request_pending = True
        item.media_pending = True
        item.offer_sent = True
        item.video = _AcceptedVideo(_AcceptedChannel({
            "stream": "b" * 32, "source": self.local.hex(), "destination": self.peer.hex(),
            "grant": "c" * 32, "epoch": 1,
        }))
        self.service._source_peer = self.peer.hex()
        self.service._source_request = item.request
        states = []
        self.service.on_state = lambda _ident, status, reason, **_extra: states.append((status, reason))
        accepted = {"type": "video_accept", "version": 1,
                    "source": self.local.hex(), "destination": self.peer.hex(),
                    "stream": "b" * 32, "grant": "c" * 32, "epoch": 1,
                    "display": "1", "config": "d" * 32, "profile": "expanded",
                    "codec": video_contract.CODEC, "port": 12345}
        with mock.patch("core.screen_view_service.VideoSender", return_value=object()):
            self.assertTrue(self.service._incoming_accept(self.peer.hex(), item, accepted))
            self.assertEqual(states, [("preparing", "safety-pending")])
            self.service._publish_due_safety_states()
        self.assertEqual(states, [("preparing", "safety-pending"), ("live", "live")])

    def test_viewer_attaches_receiver_only_after_authenticated_live_state(self):
        item = self.service.peers[self.peer.hex()]
        request = "8" * 32
        item.request = request
        item.request_direction = "viewer"
        item.request_pending = True
        item.pending_result_seen = True
        offer = {"type": "video_offer", "version": 1,
                 "source": self.peer.hex(), "destination": self.local.hex(),
                 "stream": "b" * 32, "grant": "c" * 32, "epoch": 1,
                 "display": "1", "config": "d" * 32, "profile": "expanded",
                 "codec": video_contract.CODEC, "port": 12345}
        binding = {key: value for key, value in offer.items() if key != "type"}
        binding["type"] = "video_accept"
        channel = SimpleNamespace(
            binding=binding, observe=lambda _state: None, revoke=lambda: None,
            check_pending=lambda: None,
        )
        item.video.accept = lambda *_args, **_kwargs: (channel, binding)
        with mock.patch("core.screen_view_service.VideoReceiver") as make_receiver:
            self.assertTrue(self.service._incoming_offer(self.peer.hex(), item, offer))
            self.service.tick()
            make_receiver.assert_not_called()
            state = {"type": "video_state", "version": 1,
                     "source": self.peer.hex(), "destination": self.local.hex(),
                     "stream": "b" * 32, "grant": "c" * 32, "epoch": 1,
                     "serial": 1, "state": "live", "safe": True, "reason": "live"}
            self.assertTrue(self.service._incoming_state(self.peer.hex(), item, state))
            make_receiver.assert_called_once()

    def test_packet_loss_keyframe_request_reaches_native_source(self):
        source = _Source()
        service = self.service
        service.source = source
        item = service.peers[self.peer.hex()]
        request = "9" * 32
        item.request = request
        item.request_direction = "source"
        service._source_peer = self.peer.hex()
        service._source_request = request
        self.assertTrue(service._request_source_keyframe(
            self.peer.hex(), item, request, item.generation,
        ))
        self.assertEqual(source.keyframes, 1)

    def test_safety_state_uses_quarter_second_cadence_from_zero_clock(self):
        now = [0.0]
        self.service.clock = lambda: now[0]
        self.service.source = _Source()
        item = self.service.peers[self.peer.hex()]
        item.channel = SimpleNamespace(
            binding={"stream": "b" * 32, "source": self.peer.hex(),
                     "destination": self.local.hex(), "grant": "c" * 32, "epoch": 1},
            observe=lambda _state: None,
            revoke=lambda: None,
        )
        item.request, item.request_direction, item.sender = "4" * 32, "source", object()
        self.service._source_peer = self.peer.hex()
        self.service._source_request = item.request
        self.service._source_generation = 3
        self.service.tick()
        self.service.tick()
        self.assertEqual(len(self.messages), 1)
        now[0] = 0.249
        self.service.tick()
        self.assertEqual(len(self.messages), 1)
        now[0] = 0.25
        self.service.tick()
        self.assertEqual(len(self.messages), 2)

    def test_optional_source_safety_observer_drives_heartbeats_without_frames(self):
        now = [0.0]
        self.service.clock = lambda: now[0]
        source = _Source()
        self.service.source = source
        item = self.service.peers[self.peer.hex()]
        request = "6" * 32
        item.request = request
        item.request_direction = "source"
        item.request_pending = True
        item.request_deadline = 10
        self.service._source_peer = self.peer.hex()
        self.service._source_request = request
        self.service._source_generation = 3
        channel = SimpleNamespace(
            binding={"stream": "b" * 32, "source": self.local.hex(),
                     "destination": self.peer.hex(), "grant": "c" * 32, "epoch": 1},
            observe=lambda _state: None,
            revoke=lambda: None,
        )
        item.channel = channel
        item.sender = object()
        item.safety_observed_at = -float("inf")
        item.post = self._post
        safe = self.service._source_safe
        safe(self.peer.hex(), request, 3, 1)
        self.assertEqual(self.messages, [])
        self.service.tick()
        self.assertEqual(len(self.messages), 1)
        now[0] = 0.249
        safe(self.peer.hex(), request, 3, 2)
        self.service.tick()
        self.assertEqual(len(self.messages), 1)
        now[0] = 0.25
        safe(self.peer.hex(), request, 3, 3)
        self.service.tick()
        self.assertEqual(len(self.messages), 2)

    def test_approved_source_receives_optional_safe_callback(self):
        class _ObservedSource(_Source):
            def start(self, _approval, _on_frame, _on_unsafe, *, on_safe=None):
                self.safe_callback = on_safe
                on_safe(1)

        source = _ObservedSource()
        self.service.source = source
        item = self.service.peers[self.peer.hex()]
        request = "5" * 32
        item.request = request
        item.request_direction = "source"
        item.request_pending = True
        item.request_deadline = self.service.clock() + 10
        item.request_profile = "expanded"
        self.service._source_peer = self.peer.hex()
        self.service._source_request = request
        self.service._source_generation = 7
        item.video.offer = lambda *_args, **_kwargs: {"type": "video_offer"}
        fake_socket = SimpleNamespace(getsockname=lambda: ("0.0.0.0", 12345), close=lambda: None)
        with mock.patch.object(self.service, "_udp_socket", return_value=fake_socket):
            self.service._approved(
                self.peer.hex(), request, 7,
                SimpleNamespace(profile="expanded", display_id=1),
            )
        self.service.tick()
        self.assertTrue(callable(source.safe_callback))
        self.assertTrue(item.media_pending)
        self.assertFalse(item.offer_sent)
        self.assertGreater(item.safety_observed_at, -float("inf"))

    def test_incoming_source_request_rejects_a_capture_cycle(self):
        self.assertIsNotNone(self.service.request(self.peer))
        self.service.source = _Source()
        other = b"q" * 16
        self.assertTrue(self.service.attach(other, _Session(self.local, other),
            "127.0.0.1", self.caps, self.caps, self._post))
        self.assertTrue(self.service.handle(other, request_message("4" * 32, "expanded")))
        self.assertEqual(self.messages[-1]["status"], "busy")
        self.assertIsNone(self.service._source_peer)

    def test_windows_local_denial_finishes_the_service_request(self):
        from win_app.screen_view_source import SourceController
        decisions = []
        helper = SimpleNamespace(
            begin_local_decision=lambda generation: 1,
            bind_local_decision=lambda *args: False,
            consume_local_decision=lambda *args: False,
            cancel_local_decision=lambda *args: None)
        controller = SourceController(helper,
            lambda _name, _profile, _display, _scope, decide: decisions.append(decide),
            lambda *_args: None, qualified=True)
        controller.observe_safety = lambda: True
        self.service.source = controller
        self.assertTrue(self.service.handle(self.peer, request_message("9" * 32, "expanded")))
        decisions[0](False)
        self.assertEqual(self.messages[-1]["status"], "declined")
        self.assertIsNone(self.service._source_peer)

    def test_outbound_link_dispatch_respects_current_group_payload_policy(self):
        from core.link import OutboundLink
        link = object.__new__(OutboundLink)
        link._quiet = idle_quiet.Quiet(False)
        link._next_response_probe = 0.0
        link.peer_id = receiver.protocol.id_text(self.peer)
        link._book = SimpleNamespace(group_payload_allowed=lambda *_args: False)
        handled = []
        link._screen_stream_service = SimpleNamespace(handle=lambda *_a, **_kw: handled.append(True))
        link._deal(request_message("8" * 32, "expanded"), 0)
        self.assertEqual(handled, [])

    def test_outbound_link_routes_wrapped_screen_ink_to_the_stream_service(self):
        from core.link import OutboundLink
        link = object.__new__(OutboundLink)
        link._quiet = idle_quiet.Quiet(False)
        link._next_response_probe = 0.0
        link.peer_id = receiver.protocol.id_text(self.peer)
        link.peer_platform = "android"
        link._session = object()
        link._book = SimpleNamespace(group_payload_allowed=lambda *_args: True)
        link._screen_stream_allowed = lambda: True
        handled = []
        link._screen_stream_service = SimpleNamespace(
            handle=lambda peer, message, **kwargs: handled.append((peer, message, kwargs)))
        message = {"type": "screen_ink", "data": {
            "version": 1, "request": "f" * 32, "width": 100, "height": 50,
            "colour": "#FFD60A", "line_width": 60, "strokes": [[[10, 20]]],
        }}
        link._deal(message, 0)
        self.assertEqual(len(handled), 1)
        self.assertEqual(handled[0][0], self.peer)
        self.assertEqual(handled[0][1], message)
        self.assertIs(handled[0][2]["session"], link._session)

    def test_prompt_rate_limit_survives_other_peer_and_reconnect(self):
        self.service.source = _Source()
        self.assertTrue(self.service.handle(self.peer, request_message("1" * 32, "expanded")))
        self.service.cancel(self.peer)
        other = b"q" * 16
        self.assertTrue(self.service.attach(other, _Session(self.local, other),
            "127.0.0.1", self.caps, self.caps, self._post))
        self.assertTrue(self.service.handle(other, request_message("2" * 32, "expanded")))
        self.service.cancel(other)
        self.service.detach(self.peer)
        self.assertTrue(self.service.attach(self.peer, _Session(self.local, self.peer),
            "127.0.0.1", self.caps, self.caps, self._post))
        self.assertTrue(self.service.handle(self.peer, request_message("3" * 32, "expanded")))
        self.assertEqual(self.messages[-1]["status"], "busy")

    def test_new_epoch_always_observes_its_first_safety_state(self):
        self.service.clock = lambda: 10.0
        self.service.source = _Source()
        item = self.service.peers[self.peer.hex()]
        item.request = "a" * 32
        item.request_direction = "source"
        item.media_pending = item.offer_sent = True
        item.safety_observed_at = item.safety_state_at = 10.0
        self.service._source_peer = self.peer.hex()
        self.service._source_request = item.request
        accepted = dict(type="video_accept", version=1, source=self.local.hex(),
            destination=self.peer.hex(), stream="b" * 32, grant="c" * 32,
            epoch=2, display="1", config="d" * 32, profile="expanded",
            codec=video_contract.CODEC, port=12345)
        item.video = _AcceptedVideo(_AcceptedChannel(accepted))
        item.latest_frame = (1, 1, b"frame", True)
        sender = mock.Mock()
        with mock.patch("core.screen_view_service.VideoSender", return_value=sender):
            self.assertTrue(self.service._incoming_accept(self.peer.hex(), item, accepted))
            sender.queue.assert_not_called()
            self.service.tick()
        sender.queue.assert_called_once_with(1, 1, b"frame", keyframe=True)
        self.assertEqual([m["epoch"] for m in self.messages if m["type"] == "video_state"], [2])

    def test_first_real_sender_is_created_after_initial_safe_heartbeat(self):
        now = [10.0]
        self.service.clock = lambda: now[0]
        left, right = paired_links()
        left.bind_media_peer(self.local, self.peer)
        right.bind_media_peer(self.peer, self.local)
        video = left.video_session(self.caps, self.caps, clock=self.service.clock)
        offer = video.offer("synthetic-display", "expanded", 12345, approved=True, safe=True)
        accepted = dict(offer, type="video_accept", port=12346)
        source = _Source()
        self.service.source = source
        item = self.service.peers[self.peer.hex()]
        item.request = "a" * 32
        item.request_direction = "source"
        item.request_pending = item.media_pending = item.offer_sent = True
        item.video = video
        self.service._source_peer = self.peer.hex()
        self.service._source_request = item.request
        self.service._source_generation = 3
        self.assertTrue(self.service.handle(self.peer, accepted))
        self.assertIsNone(item.sender)
        self.service.tick()
        self.assertIsInstance(item.sender, VideoSender)
        self.assertIsNotNone(item.channel._safe_at)

    def test_decoder_context_is_owned_and_closed_by_its_view(self):
        item = self.service.peers[self.peer.hex()]
        item.decoder = _Decoder()
        decoder = item.decoder
        request = self.service.request(self.peer)
        self.assertIsNotNone(request)
        self.assertTrue(self.service.cancel(self.peer))
        self.service.tick()
        self.assertTrue(decoder.closed)
        self.assertIsNone(item.decoder)

    def test_concurrent_views_and_renewal_have_independent_decoder_contexts(self):
        other = b"q" * 16
        self.assertTrue(self.service.attach(other, _Session(self.local, other),
            "127.0.0.1", self.caps, self.caps, self._post))
        for peer in (self.peer, other):
            request = self.service.request(peer)
            item = self.service.peers[peer.hex()]
            self.service.result(peer, dict(type="screen_view_result", version=1,
                request=request, status="pending", reason="approval-required"))
            item.video.accept = lambda offer, **_kwargs: (
                _AcceptedChannel(offer), dict(offer, type="video_accept"))
            offer = dict(type="video_offer", version=1, source=peer.hex(),
                destination=self.local.hex(), stream="b" * 32, grant="c" * 32,
                epoch=1, display="1", config="d" * 32, profile="expanded",
                codec=video_contract.CODEC, port=12345)
            self.assertTrue(self.service.handle(peer, offer))
            self.service.tick()
        first, second = self.decoders
        self.assertIsNot(first, second)
        offer["epoch"] = 2
        self.assertTrue(self.service.handle(other, offer))
        self.service.tick()
        self.assertTrue(second.closed)
        self.assertFalse(first.closed)
        self.assertIs(self.service.peers[other.hex()].decoder, self.decoders[2])
        self.service.cancel(self.peer)
        self.service.tick()
        self.assertTrue(first.closed)
        self.assertFalse(self.decoders[2].closed)

    def test_encoded_mailbox_loss_requires_idr_before_later_p_frames(self):
        owner = (self.peer.hex(), "7" * 32, 1)
        self.service._callback_owner = owner
        self.service._source_event("frame", *owner, b"IDR", True, 1)
        self.service._source_event("frame", *owner, b"P1", False, 2)
        self.assertEqual(self.service._source_events["frame"][1][0], b"IDR")
        self.assertIn("frame-loss", self.service._source_events)
        self.service._source_events.clear()
        self.service._source_event("frame", *owner, b"P2", False, 3)
        self.assertNotIn("frame", self.service._source_events)
        self.service._source_event("frame", *owner, b"IDR2", True, 4)
        self.assertEqual(self.service._source_events["frame"][1][0], b"IDR2")

    def test_native_callbacks_do_not_wait_on_controller_or_network(self):
        item = self.service.peers[self.peer.hex()]
        request = "7" * 32
        self.service._callback_owner = (self.peer.hex(), request, 1)
        revoked = threading.Event()
        item.channel = SimpleNamespace(revoke=revoked.set)
        with self.service.lock:
            callback = threading.Thread(target=self.service._source_event,
                args=("unsafe", self.peer.hex(), request, 1, "local-stop"))
            callback.start()
            callback.join(timeout=1)
            self.assertFalse(callback.is_alive())
            self.assertTrue(revoked.is_set())
            self.assertEqual(self.messages, [])

    def test_timer_cannot_reassert_safety_without_a_new_observation(self):
        now = [0.0]
        self.service.clock = lambda: now[0]
        observations = iter((True, True, False))
        self.service.source = SimpleNamespace(observe_safety=lambda: next(observations))
        item = self.service.peers[self.peer.hex()]
        item.request, item.request_direction, item.sender = "8" * 32, "source", object()
        self.service._source_peer = self.peer.hex()
        self.service._source_request = item.request
        self.service._source_generation = 3
        item.channel = _AcceptedChannel(dict(stream="b" * 32,
            source=self.local.hex(), destination=self.peer.hex(), grant="c" * 32, epoch=1))
        item.safety_observed_at = 0.0
        item.safety_state_at = -float("inf")
        self.service.tick()
        self.assertEqual(len(self.messages), 1)
        now[0] = 0.25
        self.service.tick()
        self.assertEqual(len(self.messages), 2)
        now[0] = 0.5
        self.service.tick()
        self.assertIsNone(item.sender)

    def test_main_stop_completes_while_fresh_safety_poll_is_waiting(self):
        now = [10.0]
        self.service.clock = lambda: now[0]
        stop_finished = threading.Event()
        observations = []
        stop_waits = []
        source = _Source()
        self.service.source = source
        item = self.service.peers[self.peer.hex()]
        request = "a" * 32
        item.request = request
        item.request_direction = "source"
        item.request_pending = item.media_pending = item.offer_sent = True
        self.service._source_peer = self.peer.hex()
        self.service._source_request = request
        self.service._source_generation = 3
        channel = _AcceptedChannel({
            "stream": "b" * 32, "source": self.local.hex(),
            "destination": self.peer.hex(), "grant": "c" * 32, "epoch": 1,
        })
        item.video = _AcceptedVideo(channel)
        accepted = dict(type="video_accept", version=1, source=self.local.hex(),
            destination=self.peer.hex(), stream="b" * 32, grant="c" * 32,
            epoch=1, display="1", config="d" * 32, profile="expanded",
            codec=video_contract.CODEC, port=12345)

        def observe_safety():
            observations.append((self.service.lock._is_owned(), channel._lock._is_owned()))
            if len(observations) == 1:
                stopper = threading.Thread(target=lambda: (
                    self.service.cancel(self.peer), stop_finished.set()))
                stopper.start()
                stop_waits.append(stop_finished.wait(0.25))
                stopper.join(timeout=1)
            return True

        source.observe_safety = observe_safety
        with mock.patch("core.screen_view_service.VideoSender", return_value=mock.Mock()):
            self.assertTrue(self.service.handle(self.peer, accepted))
        self.assertEqual(observations, [])
        now[0] += 0.25
        worker = threading.Thread(target=self.service.tick)
        worker.start()
        worker.join(timeout=1)
        self.assertFalse(worker.is_alive())
        self.assertTrue(stop_finished.is_set())
        self.assertEqual(stop_waits, [True])
        self.assertEqual(observations, [(False, False)])
        self.assertFalse(any(state.get("state") == "live" for state in channel.states))

    def test_each_sender_step_gets_a_fresh_poll_outside_all_media_locks(self):
        item = self.service.peers[self.peer.hex()]
        item.request, item.request_direction, item.generation = "9" * 32, "source", 4
        self.service._source_peer = self.peer.hex()
        self.service._source_request = item.request
        self.service._source_generation = 7
        channel = _AcceptedChannel({"stream": "b" * 32, "source": self.local.hex(),
            "destination": self.peer.hex(), "grant": "c" * 32, "epoch": 1})
        item.channel = channel
        steps = iter((True, False))

        class _Sender:
            @property
            def pending_bytes(_self):
                return 1

            def step(_self, _sock):
                with channel._lock:
                    return next(steps)

        sender = _Sender()
        item.sender = sender
        observations = []
        self.service.source = SimpleNamespace(observe_safety=lambda: (
            observations.append((self.service.lock._is_owned(), channel._lock._is_owned())) or True))
        self.assertTrue(self.service._step_source_sender(
            self.peer.hex(), item, object(), sender, item.request, item.generation))
        self.assertFalse(self.service._step_source_sender(
            self.peer.hex(), item, object(), sender, item.request, item.generation))
        self.assertEqual(observations, [(False, False), (False, False)])

    def test_unsafe_callback_during_acceptance_cannot_publish_a_live_channel(self):
        self.service.source = _Source()
        item = self.service.peers[self.peer.hex()]
        item.request = "a" * 32
        item.request_direction = "source"
        item.offer_sent = item.media_pending = True
        item.safety_observed_at = self.service.clock()
        owner = (self.peer.hex(), item.request, 3)
        self.service._source_peer, self.service._source_request = owner[:2]
        self.service._source_generation = 3
        self.service._callback_owner = owner
        accepted = dict(type="video_accept", version=1, source=self.local.hex(),
            destination=self.peer.hex(), stream="b" * 32, grant="c" * 32,
            epoch=1, display="1", config="d" * 32, profile="expanded",
            codec=video_contract.CODEC, port=12345)
        def finish(*_args, **_kwargs):
            self.service._source_event("unsafe", *owner, "local-stop")
            return _AcceptedChannel(accepted)
        item.video.finish = finish
        self.assertFalse(self.service._incoming_accept(self.peer.hex(), item, accepted))
        self.assertIsNone(item.channel)
        self.assertFalse(any(m.get("state") == "live" for m in self.messages))

    def test_expired_view_request_sends_one_cancel_and_clears(self):
        request = self.service.request(self.peer)
        item = self.service.peers[self.peer.hex()]
        item.request_deadline = 0
        self.service.tick()
        self.assertFalse(item.request_pending)
        self.assertEqual(item.last_state, "stopped")
        self.assertEqual([m["type"] for m in self.messages].count("screen_view_cancel"), 1)
        self.assertFalse(self.service.cancel(self.peer))

    def test_native_capabilities_are_not_advertised_when_adapters_are_absent(self):
        service = ScreenViewService(start_worker=False)
        try:
            advertised = service.capabilities(("clipboard", "video-v1", screen_view_contract.CAPABILITY))
            self.assertEqual(advertised, ["clipboard"])
            self.assertNotIn(screen_ink.CAPABILITY, advertised)
        finally:
            service.close()

    def test_source_requires_a_fresh_safety_observer(self):
        source = _Source()
        source.observe_safety = None
        service = ScreenViewService(source=source, start_worker=False)
        try:
            self.assertFalse(service.can_source())
        finally:
            service.close()

    def test_screen_view_capability_pair_fits_atomically(self):
        source = _Source()
        source.observe_safety = lambda: True
        service = ScreenViewService(source=source, decoder=self.decoder, start_worker=False)
        try:
            base = tuple(f"legacy_{index}" for index in range(14)) + ("ping_rtt",)
            advertised = service.capabilities(base)
            self.assertEqual(advertised, list(base) + [video_contract.CAPABILITY,
                                                       screen_view_contract.CAPABILITY,
                                                       screen_ink.CAPABILITY])
            negotiated = receiver.protocol.caps_for_peer(advertised, "windows")
            self.assertEqual(negotiated[-2:], [video_contract.CAPABILITY,
                                               screen_view_contract.CAPABILITY])
            self.assertNotIn("ping_rtt", negotiated)
            pair = service.capabilities(base[:-1])
            self.assertEqual(pair[-3:], [video_contract.CAPABILITY,
                                         screen_view_contract.CAPABILITY,
                                         screen_ink.CAPABILITY])
            self.assertLessEqual(len(receiver.protocol.caps_for_peer(pair, "android")), 16)
        finally:
            service.close()

    def test_screen_ink_capability_requires_a_source(self):
        source = _Source()
        service = ScreenViewService(source=source, start_worker=False)
        try:
            advertised = service.capabilities(("clipboard",))
            self.assertEqual(advertised[-3:], ["video-v1", "screen-view-v1", screen_ink.CAPABILITY])
        finally:
            service.close()

    def test_screen_ink_is_bound_to_live_peer_request_session_and_rate_limit(self):
        now = [10.0]
        self.service.clock = lambda: now[0]
        caps = self.caps + (screen_ink.CAPABILITY,)
        item = self.service.peers[self.peer.hex()]
        item.caps = frozenset(caps)
        item.name = "Pocket"
        item.source_display = "display-7"
        request = "a" * 32
        self.service._source_peer = self.peer.hex()
        self.service._source_request = request
        item.request = request
        item.request_direction = "source"
        item.request_pending = True
        delivered = []
        self.service.set_ink_callback(delivered.append)
        message = {"type": "screen_ink", "data": {
            "version": 1, "request": request, "width": 1920, "height": 1080,
            "colour": "#FFD60A", "line_width": 60, "strokes": [[[100, 200]]],
        }}
        self.service.set_ink_callback(delivered.append)
        # Still awaiting approval here, then media negotiation: no drawing is admitted.
        self.assertFalse(self.service.handle(self.peer, message, session=item.session))
        item.request_pending = False
        item.media_pending = True
        self.assertFalse(self.service.handle(self.peer, message, session=item.session))
        item.media_pending = False
        self.assertFalse(self.service.handle(self.peer, message, session=item.session))
        item.channel = SimpleNamespace(revoke=lambda: None)
        self.assertEqual(delivered, [])
        self.assertTrue(self.service.handle(self.peer, message, session=item.session))
        self.assertEqual(delivered, [dict(peer="Pocket", display="display-7", width=1920,
                                          height=1080, strokes=(((100, 200),),))])
        self.assertFalse(self.service.handle(self.peer, message, session=item.session))
        now[0] = 12.0
        self.assertTrue(self.service.handle(self.peer, message, session=item.session))

        wrong_request = {"type": "screen_ink", "data": dict(message["data"], request="b" * 32)}
        self.assertFalse(self.service.handle(self.peer, wrong_request, session=item.session))
        other = b"q" * 16
        self.assertTrue(self.service.attach(other, _Session(self.local, other), "127.0.0.1",
                                             caps, caps, self._post, name="Other"))
        self.assertFalse(self.service.handle(other, message, session=self.service.peers[other.hex()].session))
        self.assertFalse(self.service.handle(self.peer, message, session=object()))
        item.session._media_revoked = True
        self.assertFalse(self.service.handle(self.peer, message, session=item.session))
        item.session._media_revoked = False
        item.caps = frozenset(self.caps)
        self.assertFalse(self.service.handle(self.peer, message, session=item.session))
        item.caps = frozenset(caps)
        self.service._source_peer = None
        self.assertFalse(self.service.handle(self.peer, message, session=item.session))

    def test_cancel_during_input_cleanup_does_not_open_stale_source_prompt(self):
        source = _Source()
        prompts = []
        source.request_approval = lambda *args: prompts.append(args)
        service = ScreenViewService(source=source, start_worker=False)
        request_id = "e" * 32
        service.set_input_suppression_callback(
            lambda _suppressed: service.cancel(self.peer, "cancelled-during-cleanup",
                                               request_id=request_id))
        try:
            self.assertTrue(service.attach(
                self.peer, _Session(self.local, self.peer), "127.0.0.1",
                self.caps, self.caps, self._post,
            ))
            self.assertTrue(service.handle(
                self.peer, request_message(request_id, "expanded")))
            self.assertEqual(prompts, [])
            self.assertFalse(service.input_suppressed.is_set())
        finally:
            service.close()

    def test_pending_source_consent_exposes_input_suppression(self):
        source = _Source()
        source.observe_safety = lambda: True
        service = ScreenViewService(source=source, start_worker=False)
        try:
            self.assertTrue(service.attach(
                self.peer, _Session(self.local, self.peer), "127.0.0.1",
                self.caps, self.caps, self._post,
            ))
            message = request_message("a" * 32, "expanded")
            self.assertTrue(service.handle(self.peer, message))
            self.assertTrue(service.input_suppressed.is_set())
        finally:
            service.close()

    def test_pending_consent_callback_runs_outside_service_lock(self):
        source = _Source()
        service = ScreenViewService(source=source, start_worker=False)
        callbacks = []
        service.set_input_suppression_callback(
            lambda suppressed: callbacks.append((suppressed, service.lock._is_owned())))
        try:
            self.assertTrue(service.attach(
                self.peer, _Session(self.local, self.peer), "127.0.0.1",
                self.caps, self.caps, self._post,
            ))
            self.assertTrue(service.handle(
                self.peer, request_message("b" * 32, "expanded")))
            self.assertEqual(callbacks, [(True, False)])
        finally:
            service.close()

    def test_failed_injection_cleanup_cancels_source_prompt(self):
        source = _Source()
        started = []
        source.request_approval = lambda *_args: started.append(True)
        service = ScreenViewService(source=source, start_worker=False)
        service.set_input_suppression_callback(
            lambda _suppressed: (_ for _ in ()).throw(RuntimeError("release failed")))
        try:
            self.assertTrue(service.attach(
                self.peer, _Session(self.local, self.peer), "127.0.0.1",
                self.caps, self.caps, self._post,
            ))
            self.assertTrue(service.handle(
                self.peer, request_message("c" * 32, "expanded")))
            self.assertFalse(started)
            self.assertFalse(service.input_suppressed.is_set())
            self.assertEqual(self.messages[-1]["status"], "unavailable")
        finally:
            service.close()

    def test_shared_injection_boundary_drops_input_during_pending_consent(self):
        service = SimpleNamespace(input_suppressed=threading.Event())
        book = SimpleNamespace(setup_consent_active=False)
        responder = object.__new__(receiver.LinkResponder)
        responder._book = book
        responder._screen_view_service = service
        calls = []
        responder._check_available = lambda: True
        responder._lock = threading.RLock()
        responder._injector = SimpleNamespace(inject_key=lambda *args, **kwargs: calls.append(args))
        responder._links = {}
        responder._pending_releases = {}
        link = SimpleNamespace(pointer_gesture=[])
        for prompt in ("screen", "setup"):
            with self.subTest(prompt=prompt):
                book.setup_consent_active = prompt == "setup"
                if prompt == "screen":
                    service.input_suppressed.set()
                else:
                    service.input_suppressed.clear()
                responder._inject_locked(link, dict(
                    type=receiver.protocol.MSG_KEYDOWN, key="a", us="a"))
                responder._on_key_route(link, receiver.key_routes.key_message("f1", True))
                self.assertEqual(calls, [])

    def test_pending_consent_releases_held_input_and_routed_keys(self):
        service = SimpleNamespace(input_suppressed=threading.Event())
        service.input_suppressed.set()
        responder = object.__new__(receiver.LinkResponder)
        responder._screen_view_service = service
        responder._lock = threading.RLock()
        responder._pending_releases = {}
        responder._lease_modes = {}
        responder._independent_mode = False
        responder._gamepad = None
        responder._gamepad_failed = set()
        responder._injector = SimpleNamespace(
            inject_key=lambda name, down, **_kw: calls.append((name, down)),
            inject_mouse_button=lambda name, down: calls.append((name, down)),
            release_all=lambda: None,
        )
        calls = []
        link = reset_receiver_cursor(_HashableLink(
            pointer_gesture=[{"type": receiver.protocol.MSG_KEYDOWN}],
            key_route_held={"f1"},
            swallowed_keys=set(),
            held={("key", "a"): "a"}, category_held={"keyboard": {}, "mouse": {}},
            peer_id=b"p" * 16, name="peer", closed=threading.Event(),
        ))
        responder._links = {link.peer_id: link}
        responder._screen_consent(True)
        self.assertEqual(calls, [("f1", False), ("a", False)])
        self.assertFalse(link.held)
        self.assertFalse(link.key_route_held)
        self.assertFalse(link.pointer_gesture)

    def test_pending_consent_rejects_swallowed_injection_release_failures(self):
        service = SimpleNamespace(input_suppressed=threading.Event())
        service.input_suppressed.set()
        responder = object.__new__(receiver.LinkResponder)
        responder._screen_view_service = service
        responder._lock = threading.RLock()
        responder._pending_releases = {}
        responder._lease_modes = {}
        responder._independent_mode = False
        responder._gamepad = None
        responder._gamepad_failed = set()
        error = OSError("injector unavailable")
        def fail(*_args, **_kwargs):
            raise error
        responder._injector = SimpleNamespace(
            inject_key=fail, inject_mouse_button=fail, release_all=fail)
        link = reset_receiver_cursor(_HashableLink(
            pointer_gesture=[{"type": receiver.protocol.MSG_KEYDOWN}],
            key_route_held={"f1"}, held={("key", "a"): "a"},
            swallowed_keys=set(),
            category_held={"keyboard": {}, "mouse": {}},
            peer_id=b"p" * 16, name="peer", closed=threading.Event(),
        ))
        responder._links = {link.peer_id: link}
        with self.assertLogs(receiver.LOGGER, level="ERROR") as logged:
            with self.assertRaises(RuntimeError):
                responder._screen_consent(True)
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [("core.receiver", "ERROR", "Could not release selected key %r for %s", ("f1", "peer"), OSError, error)] * 2
                         + [("core.receiver", "ERROR", "Could not release %r for %s", ("a", "peer"), OSError, error)] * 2)
        self.assertTrue(link.key_route_held)
        self.assertTrue(responder._pending_releases)

    def test_admitted_responder_dispatches_requests_to_shared_service(self):
        source = _Source()
        service = ScreenViewService(source=source, start_worker=False)
        link_messages = []
        link = reset_receiver_cursor(SimpleNamespace(
            peer_id=self.peer, session=_Session(self.local, self.peer),
            caps=frozenset(self.caps), own_caps=frozenset(self.caps),
            closed=threading.Event(), post=lambda message: (link_messages.append(message) or True),
        ))
        self.assertTrue(service.attach(
            self.peer, link.session, "127.0.0.1", self.caps, self.caps, link.post,
        ))
        self.assertFalse(service.handle(
            self.peer, request_message("d" * 32, "expanded"),
            session=_Session(self.local, self.peer),
        ))
        responder = object.__new__(receiver.LinkResponder)
        responder._screen_stream_service = service
        responder._lock = threading.RLock()
        responder._links = {self.peer: link}
        responder._book = SimpleNamespace(group_payload_allowed=lambda *_args: True)
        responder._check_available = lambda: True
        responder.server_endpoint = None
        responder._screen_stream_allowed = lambda current: current is link
        responder._dispatch(link, request_message("e" * 32, "expanded"))
        self.assertEqual([message["status"] for message in link_messages], ["pending"])
        self.assertEqual(service.peers[self.peer.hex()].request_direction, "source")
        service.close()

    def test_admitted_responder_dispatches_wrapped_screen_ink_to_shared_service(self):
        caps = self.caps + (screen_ink.CAPABILITY,)
        service = ScreenViewService(source=_Source(), start_worker=False)
        session = _Session(self.local, self.peer)
        link = reset_receiver_cursor(SimpleNamespace(
            peer_id=self.peer, session=session, platform="android",
            caps=frozenset(caps), own_caps=frozenset(caps),
            closed=threading.Event(), post=lambda _message: True,
        ))
        self.assertTrue(service.attach(self.peer, session, "127.0.0.1", caps, caps, link.post,
                                       name="Pocket"))
        item = service.peers[self.peer.hex()]
        item.source_display = "display-1"
        item.request, item.request_direction = "e" * 32, "source"
        item.channel = SimpleNamespace(revoke=lambda: None)
        service._source_peer = self.peer.hex()
        service._source_request = "e" * 32
        drawings = []
        service.set_ink_callback(drawings.append)
        responder = object.__new__(receiver.LinkResponder)
        responder._screen_stream_service = service
        responder._lock = threading.RLock()
        responder._links = {self.peer: link}
        responder._book = SimpleNamespace(group_payload_allowed=lambda *_args: True)
        responder._check_available = lambda: True
        responder.server_endpoint = None
        responder._screen_stream_allowed = lambda current: current is link
        message = {"type": "screen_ink", "data": {
            "version": 1, "request": "e" * 32, "width": 100, "height": 50,
            "colour": "#FFD60A", "line_width": 60, "strokes": [[[10, 20]]],
        }}
        responder._dispatch(link, message)
        self.assertEqual(drawings[0]["peer"], "Pocket")
        self.assertEqual(drawings[0]["display"], "display-1")
        self.assertEqual(drawings[0]["strokes"], (((10, 20),),))
        service.close()


if __name__ == "__main__":
    unittest.main()
