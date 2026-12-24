"""Exercise receiver ordering and native position accounting without desktop APIs."""

import unittest
import socket
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import protocol, receiver, setup_once
from core.cursor_motion import FRAME, Motion
from core.tests import made_up_time
from core.tests.responder_harness import B, HERE, CAPS, TOKENS, FakeDesktop, Initiator, Machine, entry, wait_for


@made_up_time.each_test
class ReceiverMotionTests(unittest.TestCase):
    def setUp(self):
        self.machine = Machine([entry(B, 'Driver')], desktop=FakeDesktop())
        self.server = self.machine.responder
        self.server.cursor_concealment = lambda: True
        self.position_at_buttons = []
        original = self.machine.injector.inject_mouse_move

        def move(dx, dy):
            original(dx, dy)
            x, y = self.machine.desktop.cursor
            # Deliberately nonlinear native acceleration: inverse relative motion
            # cannot restore a predicted point reliably on this backend.
            gain = 2 if abs(dx)+abs(dy) > 6 else 1
            self.machine.desktop.cursor = x+dx*gain, y+dy*gain

        def button(name, down):
            self.position_at_buttons.append(self.machine.desktop.cursor)

        self.machine.injector.inject_mouse_move = move
        self.machine.injector.inject_mouse_button = button
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        session = SimpleNamespace(revoke_media=lambda: None)
        self.link = receiver._Link(left, session, B, protocol.key_id(TOKENS[B]), '127.0.0.1', 'Driver', CAPS,
                                   HERE, CAPS, True, platform='windows')
        self.addCleanup(self.link.close)
        self.addCleanup(self.machine.stop)
        self.server._links[B] = self.link
        self.server._on_focus(self.link, protocol.focus_v6(1, HERE))
        self.assertIs(self.server._owner, self.link)

    def train(self):
        self.start = self.machine.desktop.cursor
        for index in range(8):
            with patch('core.receiver.time.monotonic', return_value=index/240):
                self.server._on_input(self.link, protocol.mousemove_msg(4, 0, seq=index+1))
        return 7/240

    def tick(self, now):
        with patch('core.receiver.time.monotonic', return_value=now):
            self.server._cursor_tick(self.link)

    def test_accelerated_move_then_click_uses_true_native_position(self):
        now = self.train()
        self.tick(now+.025)
        self.assertGreater(self.machine.desktop.cursor[0], self.start[0]+32)
        with patch('core.receiver.time.monotonic', return_value=now+.026):
            self.server._on_input(self.link, protocol.mousemove_msg(10, 0, seq=20))
            self.server._on_input(self.link, {'type': protocol.MSG_MOUSEDOWN,
                'data': {'button': 'left', 'seq': 21}})
        self.assertEqual(self.position_at_buttons, [(self.start[0]+52, self.start[1])])
        self.assertEqual(self.link.cursor_motion.offset, (0, 0))

    def test_media_setup_and_screen_consent_do_not_break_an_active_drag(self):
        peer = protocol.id_text(B)
        show = Mock()
        setup = setup_once.DesktopSetup(Mock(load=lambda: {}), self.machine.book,
            protocol.id_text(HERE), lambda *_: (True, Mock()), str, lambda *_: True,
            lambda *_: False, show, lambda: None, lambda: self.server)
        self.server._on_input(self.link, {'type': protocol.MSG_MOUSEDOWN,
            'data': {'button': 'left', 'seq': 1}})
        point = self.machine.desktop.cursor
        setup.receive(peer, self.link.key_id, setup_once.Setup._message("set", "media_receive", 1, value=True))
        self.assertTrue(setup.media_allowed(peer, self.link.key_id))
        show.assert_not_called()
        self.assertFalse(self.server.screen_consent_available())
        self.assertIs(self.server._owner, self.link)
        self.assertTrue(self.link.held)
        self.machine.book.setup_consent_active = True
        self.server._on_input(self.link, protocol.mousemove_msg(10, 2, seq=2))
        self.assertEqual(self.machine.desktop.cursor, (point[0]+20, point[1]+4))
        self.assertFalse(self.machine.book.setup_consent_active)
        self.server._on_input(self.link, {'type': protocol.MSG_MOUSEUP,
            'data': {'button': 'left', 'seq': 3}})
        self.assertFalse(self.link.held)
        self.assertEqual(self.position_at_buttons, [point, self.machine.desktop.cursor])

    def test_drag_motion_is_immediate_and_never_predicted(self):
        now = self.train()
        self.tick(now+.025)
        self.server._on_input(self.link, {'type': protocol.MSG_MOUSEDOWN,
            'data': {'button': 'left', 'seq': 20}})
        point = self.machine.desktop.cursor
        self.server._on_input(self.link, protocol.mousemove_msg(10, 2, seq=21))
        self.tick(now+.1)
        self.assertEqual(self.machine.desktop.cursor, (point[0]+20, point[1]+4))
        self.assertIsNone(self.link.cursor_motion.next_at)
    def test_disabled_setting_and_edge_keep_legacy_path(self):
        now = self.train()
        self.server.cursor_concealment = lambda: False
        self.tick(now+.025)
        self.assertEqual(self.machine.desktop.cursor, (self.start[0]+32, self.start[1]))
        self.assertIsNone(self.link.cursor_motion.next_at)
        self.server.cursor_concealment = lambda: True
        self.machine.desktop.cursor = (4, 4)
        for index in range(8):
            with patch('core.receiver.time.monotonic', return_value=1+index/240):
                self.server._on_input(self.link, protocol.mousemove_msg(1, 0, seq=30+index))
        self.assertIsNone(self.link.cursor_motion.next_at)

    def test_mismatched_snap_retries_once_and_preserves_click_and_motion(self):
        now = self.train()
        self.tick(now+.025)
        actual = self.machine.desktop.cursor
        self.assertGreater(actual[0], self.start[0]+32)
        with patch.object(self.machine.desktop, 'set_cursor_position') as place, \
                self.assertLogs('core.receiver', level='WARNING') as logged:
            self.server._on_input(self.link, {'type': protocol.MSG_MOUSEDOWN,
                'data': {'button': 'left', 'seq': 20}})
            self.server._on_input(self.link, protocol.mousemove_msg(4, 0, seq=21))
        self.assertEqual(place.call_count, 2)
        self.assertEqual(len(logged.records), 1)
        self.assertEqual(logged.records[0].levelname, 'WARNING')
        self.assertEqual(self.position_at_buttons, [actual])
        self.assertEqual(self.machine.desktop.cursor, (actual[0]+4, actual[1]))
        self.assertTrue(self.link.cursor_disabled)
        self.assertIsNone(self.link.cursor_unsettled_truth)
        self.assertEqual(self.link.cursor_motion.offset, (0, 0))

    def test_owner_end_restores_truth_and_cancels_timer(self):
        now = self.train()
        self.tick(now+.025)
        with self.server._lock:
            self.server._release_locked(self.link)
        self.assertEqual(self.machine.desktop.cursor, (self.start[0]+32, self.start[1]))
        self.assertIsNone(self.link.cursor_motion.next_at)

    def test_missed_prediction_retries_at_delivered_truth(self):
        desktop = self.machine.desktop
        start = desktop.cursor
        original = desktop.set_cursor_position
        placements = []

        def miss_once(x, y):
            placements.append((x, y))
            if len(placements) == 2:
                original(x, y)

        with patch.object(desktop, 'set_cursor_position', side_effect=miss_once), \
                patch.object(self.link.cursor_motion, 'receive', return_value=(12, 0)), \
                self.assertLogs('core.receiver', level='WARNING') as logged:
            self.server._on_input(self.link, protocol.mousemove_msg(4, 0, seq=1))
        truth = (start[0]+4, start[1])
        self.assertEqual(len(placements), 2)
        self.assertNotEqual(placements[0], truth)
        self.assertEqual(placements[1], truth)
        self.assertEqual(desktop.cursor, truth)
        self.assertEqual([record.levelname for record in logged.records], ['WARNING'])

    def test_unsupported_async_backend_does_not_predict(self):
        self.machine.desktop.cursor_concealment_supported = False
        now = self.train()
        self.tick(now+.025)
        self.assertEqual(self.machine.desktop.cursor, (self.start[0]+32, self.start[1]))
        self.assertIsNone(self.link.cursor_motion.next_at)

    def test_throwing_prediction_warp_keeps_later_click_at_readback(self):
        now = self.train()
        with patch.object(self.machine.desktop, 'set_cursor_position', side_effect=RuntimeError('refused')):
            with self.assertLogs('core.receiver', level='WARNING'):
                self.tick(now+.025)
        actual = self.machine.desktop.cursor
        self.server._on_input(self.link, {'type': protocol.MSG_MOUSEDOWN,
            'data': {'button': 'left', 'seq': 20}})
        self.assertEqual(self.position_at_buttons, [actual])
        self.assertTrue(self.link.cursor_disabled)

    def test_keyboard_only_owner_cannot_keep_predicting(self):
        now = self.train()
        self.tick(now+.025)
        self.server._input_mode = 'keyboard'
        self.tick(now+.03)
        self.assertEqual(self.machine.desktop.cursor, (self.start[0]+32, self.start[1]))
        self.assertIsNone(self.link.cursor_motion.next_at)
        self.assertFalse(self.server._cursor_safe_locked(self.link))

    def test_native_query_cost_over_8ms_rejects_concealment_for_this_link(self):
        original = self.machine.desktop.monitors

        def slow():
            time.sleep(.009)
            return original()

        with patch.object(self.machine.desktop, 'monitors', side_effect=slow):
            # One slow query settles this move but keeps the link: a descheduled thread is not a slow method.
            self.server._on_input(self.link, protocol.mousemove_msg(4, 0, seq=1))
            self.assertFalse(self.link.cursor_disabled)
            self.assertEqual(self.link.cursor_motion.offset, (0, 0))
            with self.assertLogs('core.receiver', level='WARNING'):
                for seq in (2, 3):
                    self.server._on_input(self.link, protocol.mousemove_msg(4, 0, seq=seq))
        self.assertTrue(self.link.cursor_disabled)
        self.assertIsNone(self.link.cursor_motion.next_at)

    def test_a_fast_operation_between_slow_ones_keeps_concealment(self):
        for slow in (True, True, False, True, True):
            self.server._cursor_budget_locked(self.link, .012 if slow else .001)
        self.assertFalse(self.link.cursor_disabled)

    def test_slow_native_prediction_placement_disables_and_restores_truth(self):
        now = self.train()
        original = self.machine.desktop.set_cursor_position

        def slow(x, y):
            time.sleep(.009)
            original(x, y)

        self.link.cursor_slow = receiver.CURSOR_SLOW_LIMIT - 1
        with patch.object(self.machine.desktop, 'set_cursor_position', side_effect=slow):
            with self.assertLogs('core.receiver', level='WARNING'):
                self.tick(now+.025)
        self.assertTrue(self.link.cursor_disabled)
        self.assertIsNone(self.link.cursor_motion.next_at)
        self.assertEqual(self.machine.desktop.cursor, (self.start[0]+32, self.start[1]))

    def test_prediction_timer_survives_successful_placement_and_settles(self):
        now = self.train()
        self.assertGreater(self.machine.desktop.cursor[0], self.start[0]+32)
        self.tick(now+.009)
        self.assertIsNotNone(self.link.cursor_motion.next_at)
        # The lead holds while a report is overdue, then glides back to delivered truth.
        self.tick(now+.09)
        self.tick(now+.11)
        self.assertEqual(self.machine.desktop.cursor, (self.start[0]+32, self.start[1]))
        self.assertIsNone(self.link.cursor_motion.next_at)


    def test_failed_owner_cleanup_cannot_warp_the_next_visit(self):
        now = self.train()
        self.tick(now+.025)
        with patch.object(self.machine.desktop, 'set_cursor_position', side_effect=RuntimeError('refused')):
            with self.assertLogs('core.receiver', level='WARNING'):
                self.server._release_locked(self.link)
        self.assertIsNone(self.link.cursor_unsettled_truth)
        self.assertEqual(self.link.cursor_motion.offset, (0, 0))
        before = self.machine.desktop.cursor
        self.server._owner = None
        self.server._on_input(self.link, protocol.mousemove_msg(4, 0, seq=40))
        self.assertEqual(self.machine.desktop.cursor, before)


@made_up_time.each_test
class EncryptedSchedulingTests(unittest.TestCase):
    def test_gap_timer_runs_and_click_is_at_delivered_truth(self):
        machine = Machine([entry(B, 'Driver')])
        machine.responder.cursor_concealment = lambda: True
        start = machine.desktop.cursor
        points = []
        offsets_at_click = []
        stroke_moves = 12
        moves_delivered = 0
        predicted_in_gap = threading.Event()
        delivered = threading.Semaphore(0)
        tick = machine.responder._cursor_tick
        dispatch = machine.responder._dispatch
        receive = Motion.receive

        def receive_at_fixture_cadence(motion, dx, dy, now):
            # Hold delivered samples half a frame apart in the model while keeping its next
            # deadline on the real clock. Socket dispatch and the idle wake remain asynchronous.
            if motion.last_at is not None:
                shift = now - motion.last_at - FRAME / 2
                motion.history = [(at + shift, point) for at, point in motion.history]
                motion.last_at += shift
            return receive(motion, dx, dy, now)

        def observe_gap(link):
            tick(link)
            if moves_delivered == stroke_moves and link.cursor_motion.offset != (0, 0):
                predicted_in_gap.set()
                # Let the reader queue the real click before another idle tick can settle it.
                with link.cond:
                    link.cond.wait_for(lambda: any(message.get('type') == protocol.MSG_MOUSEDOWN
                                                   for message, *_ in link.inbox), timeout=2)

        def observe_dispatch(link, message):
            if message.get('type') == protocol.MSG_MOUSEDOWN:
                offsets_at_click.append(link.cursor_motion.offset)
            dispatch(link, message)

        def move(dx, dy):
            nonlocal moves_delivered
            x, y = machine.desktop.cursor
            machine.desktop.cursor = x+dx, y+dy
            moves_delivered += 1
            delivered.release()

        machine.injector.inject_mouse_move = move
        machine.injector.inject_mouse_button = lambda *_args, **_kwargs: points.append(machine.desktop.cursor)
        machine.responder._cursor_tick = observe_gap
        machine.responder._dispatch = observe_dispatch
        self.enterContext(patch.object(Motion, 'receive', receive_at_fixture_cadence))
        machine.start()
        self.addCleanup(machine.stop)
        driver = Initiator(machine)
        self.addCleanup(driver.close)
        driver.handshake()
        route = driver.take()
        self.assertEqual(driver.answer(route)[0], protocol.MSG_ACCEPT)
        for _ in range(stroke_moves):
            driver.move(4, 0)
            self.assertTrue(delivered.acquire(timeout=1))
        self.assertTrue(predicted_in_gap.wait(1), "the receiver did not predict between delivered reports")
        driver.input({'type': protocol.MSG_MOUSEDOWN, 'data': {'button': 'left'}})
        self.assertTrue(wait_for(lambda: bool(points)))
        self.assertEqual(len(offsets_at_click), 1)
        self.assertNotEqual(offsets_at_click[0], (0, 0))
        self.assertEqual(points, [(start[0]+4*stroke_moves, start[1])])


if __name__ == '__main__':
    unittest.main()
