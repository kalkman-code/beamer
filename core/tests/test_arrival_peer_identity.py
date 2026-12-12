"""An arrival keeps its authenticated source when ownership changes before feedback."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import receiver, return_edge
from core.owner import Moved
from win_app.sender import LinkSender


class ArrivalPeerIdentityTests(unittest.TestCase):
    def responder(self):
        source = SimpleNamespace(peer_id=b'a'*16, name='Source')
        other = SimpleNamespace(peer_id=b'b'*16, name='Replacement')
        responder = receiver.LinkResponder.__new__(receiver.LinkResponder)
        responder._lock = threading.RLock()
        responder._owner, responder._visit = source, 1
        responder._lease_modes = {}
        responder._headless_input_binding = None
        responder._armed = []
        responder._arriving_visit = 1
        responder._check_available = lambda: True
        responder._begin_unlock = Mock()
        responder._desktop = SimpleNamespace(monitors=lambda: [return_edge.Rect(0, 0, 1920, 1080)],
            set_cursor_position=Mock(), cursor_position=lambda: (12, 34))
        legacy, authenticated = Mock(), Mock()
        responder._callbacks = {'arrival': legacy, 'arrival_peer': authenticated}
        return responder, source, other, legacy, authenticated

    def test_receiver_discards_feedback_when_a_new_owner_replaces_the_placed_visit(self):
        for edge in ('left', None):
            with self.subTest(edge=edge):
                responder, source, other, legacy, authenticated = self.responder()
                def replace_owner(*_args):
                    responder._owner, responder._visit = other, 2
                with patch.object(receiver.LOGGER, 'info', side_effect=replace_owner):
                    responder._land(source, dict(edge=edge, offset=.5), 1)
                legacy.assert_not_called()
                authenticated.assert_not_called()
                self.assertIs(responder._owner, other)

    def test_queued_receiver_feedback_expires_for_a_later_visit_even_from_the_same_peer(self):
        responder, source, _other, legacy, authenticated = self.responder()
        responder._land(source, dict(edge='left', offset=.5), 1)
        self.assertEqual(authenticated.call_args.args[:4], (source.peer_id, 'left', 0, 540))
        current = authenticated.call_args.args[4]
        self.assertTrue(current())
        responder._visit = 2
        self.assertFalse(current())
        legacy.assert_not_called()

    def test_callback_type_error_never_retries_or_duplicates_legacy_feedback(self):
        responder, source, _other, legacy, authenticated = self.responder()
        authenticated.side_effect = TypeError('inside the callback')
        with self.assertLogs(receiver.LOGGER, level='ERROR'):
            responder._land(source, dict(edge='left', offset=.5), 1)
        legacy.assert_not_called()
        self.assertEqual(authenticated.call_count, 1)
        self.assertEqual(authenticated.call_args.args[:4], (source.peer_id, 'left', 0, 540))

    def test_legacy_callback_runs_once_when_no_peer_aware_callback_is_configured(self):
        responder, source, _other, legacy, _authenticated = self.responder()
        responder._callbacks['arrival_peer'] = None
        responder._land(source, dict(edge='left', offset=.5), 1)
        legacy.assert_called_once_with('left', 0, 540)

    def sender(self, peer_callback):
        sender = LinkSender.__new__(LinkSender)
        sender._pending_windows_key = None
        sender._lock = threading.RLock()
        sender._ignore_gate = Mock()
        sender._arm_locked = Mock()
        sender._models = []
        sender._desktop = SimpleNamespace(set_cursor_position=Mock(), cursor_position=lambda: (12, 34))
        sender._cached_monitors = lambda: [return_edge.Rect(0, 0, 1920, 1080)]
        sender._last_on = 'original-peer'
        sender._owner = SimpleNamespace(on=None, route=7)
        sender._report_redirecting = Mock(side_effect=lambda _value: setattr(sender, '_last_on', 'replacement-peer'))
        sender._arrival_callback = Mock()
        sender._arrival_peer_callback = peer_callback
        return sender

    def test_home_arrival_uses_the_moved_source_even_if_last_on_changes_before_landing(self):
        for edge in ('left', None):
            with self.subTest(edge=edge):
                authenticated = Mock()
                sender = self.sender(authenticated)
                sender._moved(Moved(to=None, left=b'a'*16, why='asked', edge=edge, offset=.5, route=7))
                expected = (edge, 0, 540) if edge else (None, 12, 34)
                self.assertEqual(authenticated.call_count, 1)
                self.assertEqual(authenticated.call_args.args[:4], (b'a'*16, *expected))
                self.assertTrue(authenticated.call_args.args[4]())
                sender._arrival_callback.assert_not_called()
                self.assertEqual(sender._last_on, 'replacement-peer')

    def test_home_arrival_preserves_the_legacy_callback_without_duplicate_feedback(self):
        sender = self.sender(None)
        sender._moved(Moved(to=None, left=b'a'*16, why='asked', edge='left', offset=.5))
        sender._arrival_callback.assert_called_once_with('left', 0, 540)

    def test_queued_home_feedback_expires_after_a_new_away_or_home_visit(self):
        authenticated = Mock()
        sender = self.sender(authenticated)
        sender._moved(Moved(to=None, left=b'a'*16, why='asked', edge='left', offset=.5, route=7))
        current = authenticated.call_args.args[4]
        sender._owner.on, sender._owner.route = b'b'*16, 8
        self.assertFalse(current())
        sender._owner.on, sender._owner.route = None, 9
        self.assertFalse(current())

    def test_home_feedback_is_discarded_if_the_decision_was_already_superseded(self):
        authenticated = Mock()
        sender = self.sender(authenticated)
        sender._owner.route = 9
        sender._moved(Moved(to=None, left=b'a'*16, why='asked', edge='left', offset=.5, route=7))
        authenticated.assert_not_called()
        sender._arrival_callback.assert_not_called()
