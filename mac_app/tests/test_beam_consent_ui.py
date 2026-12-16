"""Check consent with native imports and fake panels, without windows or input."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import beam_consent_ui as native
import setup_once_ui


class MacConsentTests(unittest.TestCase):
    def test_countdown_closes_at_twenty_seconds_and_filter_only_guards_the_prompt(self):
        appkit = MagicMock()
        timer = appkit.NSTimer.timerWithTimeInterval_repeats_block_.return_value
        label = appkit.NSTextField.labelWithString_.return_value
        alert = Mock()
        alert.accessoryView.return_value = None
        button = Mock()
        alert.buttons.return_value = [button]
        appkit.NSAlertFirstButtonReturn = 1000
        decline = 1001
        answers = []
        with patch.object(setup_once_ui, 'AppKit', appkit), \
             patch.object(setup_once_ui, 'monotonic', return_value=100) as clock:
            dismiss = setup_once_ui.show_alert(alert, decline, answers.append, physical_event=lambda _: False)
            tick = appkit.NSTimer.timerWithTimeInterval_repeats_block_.call_args.args[-1]
            event_filter = appkit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_.call_args.args[-1]
            self.assertEqual(label.setStringValue_.call_args.args, ('Expires in 0:20',))
            unrelated = SimpleNamespace(window=lambda: object())
            self.assertIs(event_filter(unrelated), unrelated)
            self.assertIsNone(event_filter(SimpleNamespace(window=alert.window)))
            clock.return_value = 119.2
            tick(timer)
            self.assertEqual(label.setStringValue_.call_args.args, ('Expires in 0:01',))
            self.assertEqual(answers, [])
            clock.return_value = 120
            tick(timer)
            dismiss()

        alert.window().orderFrontRegardless.assert_called_once()
        alert.window().makeKeyAndOrderFront_.assert_not_called()
        alert.window().orderOut_.assert_called_once()
        appkit.NSEvent.removeMonitor_.assert_called_once()
        self.assertEqual(answers, [decline])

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

    def test_dismiss_ack_is_queued_only_after_panel_closed_without_stealing_focus(self):
        prompt = native.Prompt()
        calls = []
        prompt.panel = SimpleNamespace(close=lambda: calls.append('closed'))
        prompt.previous = SimpleNamespace(activateWithOptions_=lambda _: calls.append('focus'))
        completed = lambda: calls.append('ack')
        with patch.object(native.AppHelper, 'callAfter', side_effect=lambda callback, *args: calls.append(callback)):
            prompt._dismiss(completed)
        self.assertEqual(calls[0], 'closed')
        self.assertIs(calls[1], completed)
        self.assertIsNone(prompt.panel)
        completed()
        self.assertEqual(calls[-1], 'ack')

    def test_worker_presentation_only_queues_the_native_ui(self):
        prompt = native.Prompt()
        with patch.object(native.AppHelper, 'callAfter') as queued:
            prompt.present({'source_id': 'source'}, lambda _: None)
        self.assertEqual(queued.call_count, 1)
        self.assertEqual(queued.call_args.args[0], prompt._present)
