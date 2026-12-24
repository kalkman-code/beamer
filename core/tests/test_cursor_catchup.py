"""Newly delivered motion must not wait behind a prediction recovery animation."""

import socket
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import cursor_motion, protocol, receiver
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, HERE, TOKENS, Initiator, Machine, entry, wait_for


@made_up_time.each_test
class CatchupTests(unittest.TestCase):
    def trained(self, **options):
        motion = cursor_motion.Motion(**options)
        for index in range(8):
            motion.receive(4, 0, index / 240)
        return motion, 7 / 240

    def test_long_hole_applies_all_newly_delivered_travel_immediately(self):
        motion, at = self.trained()
        motion.tick(at + .04)
        lead = motion.offset[0]
        self.assertEqual(motion.receive(100, 0, at + .1), (100 - lead, 0))
        self.assertEqual(motion.offset, (0, 0))
        self.assertIsNone(motion.next_at)

    def test_new_motion_cancels_a_stop_settlement_without_losing_travel(self):
        motion, at = self.trained()
        motion.tick(at + .04)
        motion.tick(at + .15)
        self.assertIsNotNone(motion.glide)
        motion.receive(4, 2, at + .151)
        self.assertEqual(motion.offset, (0, 0))
        self.assertIsNone(motion.glide)

    def test_prediction_disabled_never_adds_delay_or_an_idle_wakeup(self):
        motion, at = self.trained(prediction=False)
        self.assertEqual(motion.receive(100, 0, at + .1), (100, 0))
        self.assertEqual(motion.tick(at + .14), (0, 0))
        self.assertIsNone(motion.next_at)


@made_up_time.each_test
class ReceiverCatchupTests(unittest.TestCase):
    def setUp(self):
        self.machine = Machine([entry(B, 'Driver')])
        self.addCleanup(self.machine.stop)
        self.server = self.machine.responder
        self.server.cursor_concealment = lambda: True
        self.start = self.machine.desktop.cursor
        self.buttons = []

        def move(dx, dy):
            x, y = self.machine.desktop.cursor
            self.machine.desktop.cursor = x + dx, y + dy

        self.machine.injector.inject_mouse_move = move
        self.machine.injector.inject_mouse_button = lambda *_args, **_kw: self.buttons.append(self.machine.desktop.cursor)
        left, right = socket.socketpair()
        self.addCleanup(right.close)
        self.link = receiver._Link(left, SimpleNamespace(revoke_media=lambda: None), B,
                                  protocol.key_id(TOKENS[B]), '127.0.0.1', 'Driver', CAPS,
                                  HERE, CAPS, True, platform='windows')
        self.addCleanup(self.link.close)
        self.server._links[B] = self.link
        self.server._on_focus(self.link, protocol.focus_v6(1, HERE))
        self.assertIs(self.server._owner, self.link)
        for index in range(8):
            with patch('core.receiver.time.monotonic', return_value=index / 240):
                self.server._on_input(self.link, protocol.mousemove_msg(4, 0, seq=index + 1))

    def test_recovered_burst_reaches_newest_position_before_dispatch_returns(self):
        at = 7 / 240
        with patch('core.receiver.time.monotonic', return_value=at + .04):
            self.server._cursor_tick(self.link)
        message = protocol.mousemove_msg(100, 0, seq=33)
        message['data']['samples'] = [[4, 0]] * 25
        with patch('core.receiver.time.monotonic', return_value=at + .1):
            self.server._on_input(self.link, message)
        self.assertEqual(self.machine.desktop.cursor, (self.start[0] + 132, self.start[1]))
        self.assertEqual(self.link.cursor_motion.offset, (0, 0))
        self.assertEqual(self.link.dealt, 33)
        self.assertIsNone(self.link.cursor_motion.next_at)
        self.server._on_input(self.link, {'type': protocol.MSG_MOUSEDOWN,
                                        'data': {'button': 'left', 'seq': 34}})
        self.assertEqual(self.buttons, [(self.start[0] + 132, self.start[1])])


@made_up_time.each_test
class EncryptedCatchupTests(unittest.TestCase):
    def test_known_position_is_current_when_encrypted_recovery_dispatch_finishes(self):
        machine = Machine([entry(B, 'Driver')])
        machine.responder.cursor_concealment = lambda: True
        start = machine.desktop.cursor
        observed = []

        def move(dx, dy):
            x, y = machine.desktop.cursor
            machine.desktop.cursor = x + dx, y + dy

        machine.injector.inject_mouse_move = move
        dispatch = machine.responder._dispatch

        def measured(inbound, message):
            dispatch(inbound, message)
            if message.get('data', {}).get('dx') == 100:
                observed.append(machine.desktop.cursor)

        machine.responder._dispatch = measured
        machine.start()
        self.addCleanup(machine.stop)
        driver = Initiator(machine)
        self.addCleanup(driver.close)
        driver.handshake()
        route = driver.take()
        self.assertEqual(driver.answer(route)[0], protocol.MSG_ACCEPT)
        for _ in range(8):
            driver.move(4, 0)
            time.sleep(1 / 240)
        self.assertTrue(wait_for(lambda: machine.responder._links[B].dealt == 8))
        time.sleep(.08)
        message = protocol.mousemove_msg(100, 0)
        message['data']['samples'] = [[4, 0]] * 25
        last = driver.input(message)
        self.assertIsNotNone(driver.acked(last))
        self.assertEqual(observed, [(start[0] + 132, start[1])])


if __name__ == '__main__':
    unittest.main()
