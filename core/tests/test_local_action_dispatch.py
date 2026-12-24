"""Local gestures consume received movement without releasing the input owner."""

import unittest
from unittest.mock import Mock

from core import protocol, receiver
from core.tests import made_up_time
from core.tests.responder_harness import B, Machine, entry


@made_up_time.each_test
class LocalActionDispatch(unittest.TestCase):
    def setUp(self):
        self.machine = Machine([entry(B, "Peer")])
        self.server = self.machine.responder
        self.link = Mock(peer_id=B, name="Peer", held={}, own_caps=[], pointer_gesture=[], crossing_hold=False)
        self.link.incoming_moves_at = None
        self.link.incoming_move_last_at = 0
        self.link.cursor_motion = receiver.cursor_motion.Motion()
        self.link.cursor_point = None
        self.link.cursor_unsettled_truth = None
        self.link.cursor_disabled = False
        self.link.cursor_safe = False
        self.link.cursor_overhead = 0.0
        self.link.cursor_slow = 0
        self.server._owner = self.link
        self.server._takes = lambda link, read: True
        self.server._check_available = lambda: True
        self.server._record_incoming_move = lambda link, read: None
        self.zones = Mock(return_value=False)
        self.server._zones_locked = self.zones
        self.read = dict(type=protocol.MSG_MOUSEMOVE, dx=20, dy=0, seq=1)
        self.message = protocol.mousemove_msg(20, 0, seq=1)

    def test_consumed_action_keeps_owner_and_acknowledges_input(self):
        self.server.local_motion = Mock(return_value=(True, True))
        self.server._on_input(self.link, self.message)
        self.server.local_motion.assert_called_once_with(20, 0, {})
        self.assertEqual(self.machine.injected(), [])
        self.zones.assert_not_called()
        self.assertIs(self.server._owner, self.link)
        self.link.dealt_with.assert_called_once_with(1)

    def test_arrival_guard_suppresses_machine_edges_but_allows_motion(self):
        self.server.local_motion = Mock(return_value=(False, True))
        self.server._on_input(self.link, self.message)
        self.zones.assert_not_called()
        self.assertEqual(self.machine.injected(), [("move", 20, 0)])

    def test_inactive_feature_keeps_machine_dispatch(self):
        self.server.local_motion = Mock(return_value=(False, False))
        self.server._on_input(self.link, self.message)
        self.zones.assert_called_once()
        self.assertEqual(self.machine.injected(), [("move", 20, 0)])

    def test_nonowner_cannot_trigger_local_action(self):
        self.server._takes = lambda link, read: False
        self.server.local_motion = Mock(return_value=(True, True))
        self.server._on_input(self.link, self.message)
        self.server.local_motion.assert_not_called()

    def test_receiving_pointer_speed_is_applied_once(self):
        self.server.input_scale = receiver.InputScale(pointer=2)
        self.server.local_motion = Mock(return_value=(False, False))
        self.server._on_input(self.link, self.message)
        self.server.local_motion.assert_called_once_with(40, 0, {})
        self.assertEqual(self.machine.injected(), [("move", 40, 0)])

    def test_default_off_preserves_machine_pressure_and_scaling_carry(self):
        self.server.input_scale = receiver.InputScale(pointer=.5)
        self.server.local_motion = Mock(return_value=(False, False))
        self.server.local_motion_enabled = lambda: False
        self.zones.return_value = True
        self.server._on_input(self.link, protocol.mousemove_msg(1, 0, seq=1))
        self.server.local_motion.assert_not_called()
        self.assertEqual(self.zones.call_args.args[1]["dx"], 1)
        self.assertEqual(self.server.input_scale._carry, [0, 0])

    def test_queued_path_still_reaches_local_actions_sample_by_sample(self):
        self.server.local_motion = Mock(return_value=(True, True))
        self.server.input_scale = receiver.InputScale(pointer=2)
        message = self.message
        for seq in range(2, 7):
            message = protocol.coalesce_mousemove(message, protocol.mousemove_msg(1, 0, seq))
        self.server._on_input(self.link, message)
        self.assertEqual(self.server.local_motion.call_count, 6)
        self.assertEqual([call.args[:2] for call in self.server.local_motion.call_args_list],
                         [(40, 0)] + [(2, 0)] * 5)
        self.assertEqual(self.machine.injected(), [])
        self.zones.assert_not_called()
        self.link.dealt_with.assert_called_once_with(6)


if __name__ == "__main__":
    unittest.main()
