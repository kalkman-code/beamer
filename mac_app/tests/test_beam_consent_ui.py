"""Check consent with native imports and fake panels, without windows or input."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import beam_consent_ui as native


class MacConsentTests(unittest.TestCase):
    def test_approval_requires_fresh_receiver_physical_input(self):
        choices = []
        runtime = SimpleNamespace(local_approval=Mock(return_value=False))
        buttons = native._Buttons.alloc().init()
        buttons.prompt = SimpleNamespace(runtime=runtime, serial=7, choose=choices.append)
        buttons.approve_(None)
        self.assertEqual(choices, [])
        runtime.local_approval.return_value = True
        buttons.approve_(None)
        self.assertEqual(choices, [True])
        runtime.local_approval.assert_called_with(7)

    def test_dismiss_ack_is_queued_only_after_panel_closed_and_previous_focus_requested(self):
        prompt = native.Prompt()
        calls = []
        prompt.panel = SimpleNamespace(close=lambda: calls.append('closed'))
        prompt.previous = SimpleNamespace(activateWithOptions_=lambda _: calls.append('focus'))
        completed = lambda: calls.append('ack')
        with patch.object(native.AppHelper, 'callAfter', side_effect=lambda callback, *args: calls.append(callback)):
            prompt._dismiss(completed)
        self.assertEqual(calls[:2], ['closed', 'focus'])
        self.assertIs(calls[2], completed)
        self.assertIsNone(prompt.panel)
        completed()
        self.assertEqual(calls[-1], 'ack')

    def test_worker_presentation_only_queues_the_native_ui(self):
        prompt = native.Prompt()
        with patch.object(native.AppHelper, 'callAfter') as queued:
            prompt.present({'source_id': 'source'}, lambda _: None)
        self.assertEqual(queued.call_count, 1)
        self.assertEqual(queued.call_args.args[0], prompt._present)
