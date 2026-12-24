"""Exercise the GUI-free Windows policy; no native application or test module imports."""

import threading
import unittest

from core.beam_gestures import CaptureContext, GateEvent
from core.beam_source import DEFAULTS, preferences
from core.tests import waiting
from win_app.beam_capture import BeamCaptureController


class SourceFeedbackTests(unittest.TestCase):
    def test_new_install_is_off_and_an_enabled_source_round_trips_unchanged(self):
        self.assertFalse(preferences()["enabled"])
        existing = dict(DEFAULTS, enabled=True, trigger_kind="key", trigger_id=105)
        self.assertEqual(preferences(existing), existing)

    def test_feedback_is_ordered_off_hook_and_does_not_become_an_action_result(self):
        context = CaptureContext('source', 'target', 1, 1, (0, 0))
        results, feedback, threads = [], [], []
        completed = threading.Event()
        main_thread = threading.get_ident()

        def received(result):
            feedback.append(result)
            threads.append(threading.get_ident())
            if result.event == GateEvent.CANCELLED:
                completed.set()

        capture = BeamCaptureController('button:back', context=lambda: context,
            on_result=results.append, on_feedback=received, enabled=True)
        try:
            self.assertTrue(capture.button_event('back', True))
            capture.key_event('escape', True)
            self.assertTrue(capture.button_event('back', False))
            self.assertTrue(waiting.happened(completed))
            self.assertEqual([GateEvent.ARMED, GateEvent.CANCELLED], [r.event for r in feedback])
            self.assertEqual(context, feedback[0].context)
            self.assertTrue(all(value != main_thread for value in threads))
            self.assertEqual([], results)
        finally:
            capture.close()

    def test_disabled_capture_never_emits_armed_feedback(self):
        feedback = []
        capture = BeamCaptureController('key:f13', context=lambda: None, on_feedback=feedback.append)
        try:
            self.assertFalse(capture.key_event('f13', True))
            self.assertEqual([], feedback)
        finally:
            capture.close()
