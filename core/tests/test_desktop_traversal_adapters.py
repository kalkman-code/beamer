"""Traversal adapter contracts without loading native GUI frameworks."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

# The Qt app imports its sibling modules by bare name, as it does when run from win_app.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "win_app"))

from core import return_edge, virtual_desktops
from core.tests.test_virtual_desktops_mac import source
from core.tests import test_vdesk2_qt as qt_fixtures
from win_app.virtual_desktop_actions import Backend


class TraversalAdapters(unittest.TestCase):
    def test_x11_edge_waits_for_observation_before_landing(self):
        backend, _app, desktop = qt_fixtures.BackendTests()._backend()
        complete = Mock()
        backend.runtime.request_active = lambda request_id: request_id == 7
        backend.runtime.complete = complete
        desktop.workspace_observed = Mock(return_value=False)
        decision = virtual_desktops.Decision("switch", dict(action="next", shape="edge"), request_id=7)
        self.assertEqual(backend.switch(decision), "queued")
        backend.poll()
        complete.assert_not_called()
        desktop.workspace_observed.return_value = True
        backend.poll()
        complete.assert_called_once_with(7, "observed")
        backend.poll()
        complete.assert_called_once()

    def test_qt_landing_feedback_is_a_crossing_not_an_edge_hold(self):
        emit = Mock()
        backend = NS(hold_position=(0, 50), app=NS(bridge=NS(own_screens_pressure=NS(emit=emit))))
        row = dict(action="next", shape="edge", display="screen", edge="left")
        Backend.feedback(backend, virtual_desktops.Decision("accepted", row, position=(90, 50)))
        self.assertIsNone(backend.hold_position)
        self.assertTrue(emit.call_args.args[2])
        self.assertEqual(emit.call_args.args[4], (90, 50))

    def test_mac_landing_feedback_uses_opposite_arrival_edge(self):
        feedback = source("local_actions_mac.py", {"feedback"},
                          {"return_edge": return_edge}, owner="Backend")["feedback"]
        callback = Mock()
        backend = NS(controller=NS(on_local_screens=callback, cfg=NS(crossing={})),
                     displays=lambda: {"screen": return_edge.Rect(0, 0, 100, 100)},
                     pointer=lambda: (0, 50))
        row = dict(action="next", shape="edge", display="screen", edge="left")
        feedback(backend, virtual_desktops.Decision("accepted", row, position=(90, 50)))
        self.assertEqual(callback.call_args.args[:2], (return_edge.CROSS, "right"))
        self.assertEqual(callback.call_args.args[3], (90, 50))
