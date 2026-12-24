"""False-default Beam capture owns no worker until explicit activation."""

import threading
import unittest
from unittest import mock

from core.beam_gestures import BeamCaptureGate, CaptureContext, GateEvent, REARM_QUIET_SECONDS
from core.tests import waiting
from win_app.beam_capture import BeamCaptureController


class BeamCaptureLifecycleTests(unittest.TestCase):
    def controller(self, **changes):
        return BeamCaptureController(
            'button:back', context=lambda: CaptureContext('source', 'target', 1, 1, (0, 0)),
            **changes)

    def test_disabled_construction_events_and_close_start_no_service(self):
        with mock.patch.object(threading.Thread, 'start', side_effect=AssertionError('service started')):
            controller = self.controller()
            self.assertFalse(controller.button_event('back', True))
            self.assertFalse(controller.button_event('back', False))
            self.assertIsNone(controller._worker)
            controller.close()
            controller.close()
            self.assertFalse(controller.enabled)

    def test_enable_disable_enable_reuses_worker_and_dispatches_off_caller(self):
        completed = threading.Event()
        callback_threads = []

        def feedback(result):
            callback_threads.append(threading.current_thread())
            completed.set()

        controller = self.controller(on_feedback=feedback)
        try:
            controller.enabled = True
            worker = controller._worker
            self.assertTrue(worker.is_alive())
            self.assertTrue(controller.button_event('back', True))
            self.assertTrue(waiting.happened(completed))
            self.assertEqual(callback_threads[0], worker)
            self.assertIsNot(callback_threads[0], threading.current_thread())
            controller.enabled = False
            self.assertFalse(controller.active)
            self.assertTrue(controller.button_event('back', False))
            controller.enabled = True
            self.assertIs(controller._worker, worker)
            self.assertTrue(controller.enabled)
            self.assertTrue(controller.gate.needs_rearm)
        finally:
            controller.close()
        self.assertFalse(worker.is_alive())
        self.assertFalse(controller.enabled)
        controller.close()

    def test_worker_start_failure_leaves_capture_disabled(self):
        controller = self.controller()
        try:
            with mock.patch.object(threading.Thread, 'start', side_effect=RuntimeError('no worker')):
                with self.assertRaisesRegex(RuntimeError, 'no worker'):
                    controller.enabled = True
            self.assertFalse(controller.enabled)
            self.assertIsNone(controller._worker)
        finally:
            controller.close()

    def test_rejected_trigger_release_clears_gate_hold_for_next_press(self):
        now = [0.0]
        held = ['key:shift']
        context = CaptureContext('source', 'target', 1, 1, (0, 0))
        gate = BeamCaptureGate(clock=lambda: now[0])
        controller = BeamCaptureController(
            'button:back', context=lambda: context, held_inputs=lambda: held,
            enabled=True, gate=gate,
        )
        try:
            self.assertFalse(controller.button_event('back', True))
            self.assertFalse(controller.blocking)

            held.clear()
            now[0] = 0.01
            self.assertFalse(controller.button_event('back', False))
            now[0] = 0.02
            self.assertTrue(controller.button_event('back', True))
            self.assertTrue(controller.active)
        finally:
            controller.close()

    def test_rejected_rearm_press_release_does_not_hold_gate_from_neutral_rearm(self):
        now = [0.0]
        context = CaptureContext('source', 'target', 1, 1, (0, 0))
        gate = BeamCaptureGate(clock=lambda: now[0])
        controller = BeamCaptureController(
            'button:back', context=lambda: context, enabled=True, gate=gate,
        )
        try:
            self.assertTrue(controller.button_event('back', True))
            now[0] = 0.01
            self.assertTrue(controller.button_event('back', False))
            self.assertTrue(gate.needs_rearm)

            now[0] = 0.02
            self.assertFalse(controller.button_event('back', True))
            now[0] = 0.03
            self.assertFalse(controller.button_event('back', False))

            now[0] = 0.04
            self.assertEqual(gate.neutral((100, 100), away_from_edge=True), GateEvent.IGNORED)
            now[0] = 0.04 + REARM_QUIET_SECONDS + 0.01
            self.assertEqual(gate.neutral((100, 100), away_from_edge=True), GateEvent.READY)
            self.assertTrue(controller.button_event('back', True))
            self.assertTrue(controller.active)
        finally:
            controller.close()

    def test_route_change_release_consumes_pair_and_clears_gate_hold(self):
        now = [0.0]
        contexts = [CaptureContext('source', 'first-target', 1, 1, (0, 0))]
        gate = BeamCaptureGate(clock=lambda: now[0])
        controller = BeamCaptureController(
            'button:back', context=lambda: contexts[0], enabled=True, gate=gate,
        )
        try:
            self.assertTrue(controller.button_event('back', True))
            contexts[0] = CaptureContext('source', 'second-target', 2, 1, (0, 0))
            now[0] = 0.01
            self.assertTrue(controller.button_event('back', False))
            self.assertFalse(controller.active)
            self.assertTrue(gate.needs_rearm)

            now[0] = 0.02
            self.assertEqual(gate.neutral((100, 100), away_from_edge=True), GateEvent.IGNORED)
            now[0] = 0.02 + REARM_QUIET_SECONDS + 0.01
            self.assertEqual(gate.neutral((100, 100), away_from_edge=True), GateEvent.READY)
            self.assertTrue(controller.button_event('back', True))
            self.assertTrue(controller.active)
        finally:
            controller.close()


if __name__ == '__main__':
    unittest.main()
