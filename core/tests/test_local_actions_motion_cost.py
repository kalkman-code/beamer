"""An enabled local-actions runtime observes the desktop on every mouse move, in the Mac
event tap and the Windows hook, which stall all system input while they run. On the Mac, CGPreflightPostEventAccess alone is about 3 ms a call, against a 1 ms move at 1000 Hz."""

import time
import unittest

from core import local_actions, return_edge
from core.tests import made_up_time
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


class CountingBackend:
    def __init__(self):
        self.states = 0

    def displays(self):
        return {"screen": return_edge.Rect(0, 0, 100, 100)}

    def pointer(self):
        return (50, 50)

    def state(self):
        self.states += 1
        return dict(effects=False, resistance_px=0, topology=1)

    def place(self, position):
        pass

    def switch(self, decision):
        return "accepted"

    def feedback(self, decision):
        pass

    def save(self, config):
        pass


class SlowStateBackend(CountingBackend):
    """state() costs what CGPreflightPostEventAccess does on the Mac (about 3 ms)."""

    def state(self):
        time.sleep(0.003)
        return super().state()


@made_up_time.each_test
class MotionCost(unittest.TestCase):
    def test_per_move_cost_stays_under_budget_at_1000_hz(self):
        backend = SlowStateBackend()
        actions = [dict(id="a", display="screen", shape="edge", edge="left", action="wrap", enabled=True)]
        runtime = local_actions.Runtime(backend, dict(actions=actions))
        runtime.motion(1, 0)
        moves, spent = 500, 0.0
        for _ in range(moves):
            time.sleep(0.001)
            started = time.perf_counter()
            runtime.motion(1, 0)
            spent += time.perf_counter() - started
        per_move_ms = spent * 1000 / moves
        self.assertLess(per_move_ms, 0.5, "%.3f ms a move" % per_move_ms)

    def test_the_timer_tick_refreshes_what_moves_reuse(self):
        backend = CountingBackend()
        actions = [dict(id="a", display="screen", shape="edge", edge="left", action="wrap", enabled=True)]
        runtime = local_actions.Runtime(backend, dict(actions=actions), clock=lambda: 0.0)
        runtime.motion(1, 0)
        runtime.tick()
        self.assertEqual(backend.states, 2)

    def test_a_changed_topology_is_observed_at_once(self):
        backend = CountingBackend()
        actions = [dict(id="a", display="screen", shape="edge", edge="left", action="wrap", enabled=True)]
        runtime = local_actions.Runtime(backend, dict(actions=actions), clock=lambda: 0.0)
        runtime.motion(1, 0)
        before = backend.states
        backend.displays = lambda: {"screen": return_edge.Rect(0, 0, 200, 100)}
        runtime.motion(1, 0)
        self.assertGreater(backend.states, before)

    def test_a_burst_of_moves_does_not_observe_the_desktop_each_time(self):
        backend = CountingBackend()
        actions = [dict(id="a", display="screen", shape="edge", edge="left", action="wrap", enabled=True)]
        runtime = local_actions.Runtime(backend, dict(actions=actions), clock=lambda: 0.0)
        for _ in range(1000):
            runtime.motion(1, 0)
        self.assertLessEqual(backend.states, 2)


if __name__ == "__main__":
    unittest.main()
