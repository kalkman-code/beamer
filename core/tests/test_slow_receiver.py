
import itertools
import threading
import time
import unittest

from core import link as link_module, protocol, receiver, return_edge
from core.tests import made_up_time
from core.tests.responder_harness import B, Rect
from core.tests.test_link import Side
from tools import pointer_delay_sim as simulated

SCREEN = Rect(0, 0, 1920, 1080)


@made_up_time.each_test
class SlowReceiverDelayTests(unittest.TestCase):
    def test_thirty_moves_a_second_keeps_the_pointer_within_a_tenth_of_a_second(self):
        for place, hz in itertools.product(simulated.PLACES, simulated.RATES):
            with self.subTest(place=place, hz=hz):
                row = simulated.measure(hz=hz, cost_ms=30, place=place, seconds=2)
                self.assertLessEqual(row["worst_ms"], 100, row)
                self.assertLessEqual(row["catch_up_ms"], 100, row)

    def test_a_healthy_link_gains_no_delay(self):
        for place, hz in itertools.product(simulated.PLACES, (125, 500, 1000)):
            with self.subTest(place=place, hz=hz):
                row = simulated.measure(hz=hz, cost_ms=1, place=place, seconds=2)
                self.assertLessEqual(row["worst_ms"], 5, row)
                self.assertEqual(row["frames"], hz * 2 + (place == "drag"))

    def test_an_older_receiver_with_local_actions_recovers(self):
        with simulated.Simulation(cost=0.030, place="actions") as sim:
            sim.link._peer_joins_moves = False
            sim.responder._note_move_seconds = lambda _elapsed: None
            sent, late = [], []

            def move(index):
                sent.append(sim.now)
                sim.send(protocol.mousemove_msg(4, 1 if index % 2 else -1))
                if index > 2500:
                    late.append(len(sent) - sum(dx for _at, dx, _dy in sim.applied) / 4)
            for index in range(4000):
                sim.at(101 + index / 1000, lambda index=index: move(index))
            sim.settle()
            self.assertEqual(sum(dx for _at, dx, _dy in sim.applied), 16000)
            self.assertLess(max(late), 150)


@made_up_time.each_test
class JoinedMovesKeepTheirMeaningTests(unittest.TestCase):
    def play(self, steps, *, cost, cursor=(960, 540), edge=None, resistance=60, place="open", hz=1000):
        zones = [(B, return_edge.ReturnEdge(edge, resistance_px=resistance, clock=lambda: 0))] if edge else []
        with simulated.Simulation(cost=cost, monitors=(SCREEN,), cursor=cursor, zones=zones, place=place) as sim:
            for index, step in enumerate(steps):
                message = protocol.mousemove_msg(*step) if isinstance(step, tuple) else step
                sim.at(101 + index / hz, lambda message=message: sim.send(message))
            sim.settle()
            switches = [m["data"] for m in sim.inbound.outbox if m.get("type") == protocol.MSG_SWITCH]
            return sim.calls, sim.desktop.cursor, switches, zones[0][1]._travel if zones else None

    def test_clicks_and_keys_keep_their_place_and_no_travel_is_lost(self):
        def button(kind):
            return {"type": kind, "data": {"button": "left"}}
        steps = ([(1, 0)] * 90 + [button(protocol.MSG_MOUSEDOWN)] + [(1, 1), (1, -1), (-1, 2)] * 40
                 + [protocol.key_msg("keydown", "a")] + [(0, 1)] * 70 + [protocol.key_msg("keyup", "a")]
                 + [button(protocol.MSG_MOUSEUP)] + [(-1, 0)] * 50)
        for place in ("open", "actions"):
            with self.subTest(place=place):
                calls = self.play(steps, cost=0.030, place=place)[0]
                grouped = []
                for moves, group in itertools.groupby(calls, key=lambda call: call[0] == "mouse_move"):
                    values = list(group)
                    grouped += ([(sum(v[1] for v in values), sum(v[2] for v in values))] if moves
                                else [v[1:] for v in values])
                self.assertEqual(grouped, [(90, 0), ("left", True), (40, 80), ("a", True), (0, 70),
                                           ("a", False), ("left", False), (-50, 0)])

    def test_a_push_through_an_edge_lands_where_single_moves_would(self):
        for start, step in (((1700, 500), (4, 1)), ((1700, 0), (5, 0)), ((1919, 300), (2, 1)), ((1800, 40), (3, -1))):
            with self.subTest(start=start, step=step):
                quick = self.play([step] * 140, cost=0, cursor=start, edge="right")
                slow = self.play([step] * 140, cost=0.030, cursor=start, edge="right")
                self.assertEqual(len(quick[2]), 1)
                self.assertEqual(len(slow[2]), 1)
                self.assertAlmostEqual(slow[2][0]["offset"], quick[2][0]["offset"], delta=0.03)

    def test_a_push_short_of_the_resistance_keeps_its_pressure_and_does_not_cross(self):
        steps = [(4, 0)] * 60
        quick = self.play(steps, cost=0, cursor=(1800, 500), edge="right", resistance=200)
        slow = self.play(steps, cost=0.030, cursor=(1800, 500), edge="right", resistance=200)
        self.assertEqual((quick[2], slow[2]), ([], []))
        self.assertEqual(slow[1], quick[1])
        self.assertAlmostEqual(slow[3], quick[3], delta=4)

    def test_turning_back_from_a_wall_keeps_the_distance_travelled_away(self):
        for start, steps in (((20, 500), [(-4, 0)] * 60 + [(4, 0)] * 60),
                             ((500, 0), [(0, -5)] * 45 + [(0, 5)] * 45)):
            with self.subTest(start=start):
                quick = self.play(steps, cost=0, cursor=start, hz=500)
                slow = self.play(steps, cost=0.030, cursor=start, hz=500)
                self.assertLessEqual(max(abs(a - b) for a, b in zip(slow[1], quick[1])), receiver.WALL_LOSS_PX)


@made_up_time.each_test
class SpacedSenderTests(unittest.TestCase):
    def setUp(self):
        side = Side()
        self.link = side.link()
        self.link.peer_id = side.peer()["id"]
        self.link._live = True
        self.link._caps = frozenset({"motion_path"})
        self.written = written = []

        class Session:
            def seal(self, message):
                written.append(message)
                return b"\x00" * 8

        class Socket:
            def send(self, frame):
                return len(frame)

            def shutdown(self, _how):
                pass

            def close(self):
                pass

        self.link._sock = Socket()
        self.worker = threading.Thread(target=self.link._write, args=(self.link._sock, Session()))

    def start(self):
        self.addCleanup(self.worker.join, 5)
        self.addCleanup(self.link._close)
        self.worker.start()

    def wait_written(self, count):
        deadline = time.monotonic() + 5
        while len(self.written) < count and time.monotonic() < deadline:
            time.sleep(0.001)
        return len(self.written)

    def late(self):
        now = time.monotonic()
        self.link._samples.append((now, 0.005))
        self.link._written_seq = self.link._seq = 9
        self.link._sent_at.extend((seq, now - 1) for seq in range(1, 10))
        self.link._move_sent_at = now

    def test_a_spaced_move_goes_without_another_message_to_wake_it(self):
        self.late()
        self.start()
        self.assertTrue(self.link.send_input(protocol.mousemove_msg(1, 1)))
        self.assertEqual(self.wait_written(1), 1)

    def test_a_click_never_waits_for_a_spaced_move(self):
        self.late()
        self.link._move_sent_at = time.monotonic() + 60
        self.assertTrue(self.link.send_input(protocol.mousemove_msg(1, 1)))
        self.start()
        time.sleep(0.05)
        self.assertEqual(self.written, [])
        self.assertTrue(self.link.send_input({"type": protocol.MSG_MOUSEDOWN, "data": {"button": "left"}}))
        self.assertEqual(self.wait_written(2), 2)
        self.assertEqual([m["type"] for m in self.written], [protocol.MSG_MOUSEMOVE, protocol.MSG_MOUSEDOWN])

    def test_only_an_older_receiver_is_sent_the_total_instead_of_the_path(self):
        for joins in (False, True):
            with self.subTest(joins=joins):
                self.link._peer_joins_moves = joins
                self.link._outbox.clear()
                self.link._move_spacing = link_module.MOVE_SPACING_SECONDS
                for step in ((3, 1), (-1, 2), (4, -1)):
                    self.assertTrue(self.link.send_input(protocol.mousemove_msg(*step)))
                message = self.link._take_input_locked()
                self.assertEqual((message["data"]["dx"], message["data"]["dy"]), (6, 2))
                self.assertEqual(message["data"]["samples"], [[3, 1], [-1, 2], [4, -1]] if joins else [[6, 2]])
                self.assertIsNotNone(protocol.read_input(message))

    def test_diagonal_moves_join_for_a_peer_without_paths_once_input_is_waiting(self):
        self.link._caps = frozenset()
        self.link._sent_at.extend((seq, 0.0) for seq in range(1, link_module.JOIN_ANY_AFTER + 1))
        for index in range(1000):
            self.assertTrue(self.link.send_input(protocol.mousemove_msg(1, 1 if index % 2 else -1)))
        self.assertEqual([m["data"] for m in self.link._outbox], [{"dx": 1000, "dy": 0, "seq": 1000}])


class JoinedMovesAtAnArmedEdgeTests(unittest.TestCase):
    def play(self, paths, *, cursor, resistance, joined, grace=False):
        with simulated.Simulation(monitors=(SCREEN,), cursor=cursor) as sim:
            model = return_edge.ReturnEdge("left", resistance_px=resistance, clock=lambda: sim.now)
            if grace:
                model.start_grace()
            sim.responder._armed, sim.responder._zones_live = [(B, model)], True
            seq = itertools.count(1)
            for path in paths:
                for samples in [path] if joined else [[step] for step in path]:
                    message = protocol.mousemove_msg(sum(dx for dx, _dy in samples), sum(dy for _dx, dy in samples), next(seq))
                    message["data"]["samples"] = [list(step) for step in samples]
                    sim.responder._dispatch(sim.inbound, message)
            crossed = [m for m in sim.inbound.outbox if m.get("type") == protocol.MSG_SWITCH]
            return len(crossed), model._arrival_inward, model._travel

    def test_a_joined_move_does_not_end_the_arrival_hold_early(self):
        paths = [[(2, 0), (0, 1), (0, 1), (0, 1), (0, 1)], [(-3, 0)], [(-40, 0)]]
        for joined in (False, True):
            with self.subTest(joined=joined):
                crossed, inward, _travel = self.play(paths, cursor=(0, 500), resistance=0, joined=joined, grace=True)
                self.assertEqual((crossed, inward), (0, 2))

    def test_a_joined_move_away_takes_its_distance_off_the_push_once(self):
        paths = [[(-30, 0)] * 3, [(10, 0), (0, 1), (0, 1), (0, 1), (0, 1)]]
        single, joined = (self.play(paths, cursor=(0, 500), resistance=200, joined=joined) for joined in (False, True))
        self.assertEqual(single, (0, 0.0, 80.0))
        self.assertEqual(joined, single)


if __name__ == "__main__":
    unittest.main()
