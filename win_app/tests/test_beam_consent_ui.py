"""Check consent with fake Qt dialogs and without native windows or input."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import beam_consent_ui as native


class QtConsentTests(unittest.TestCase):
    def prompt(self):
        self.queue = []
        app = SimpleNamespace(bridge=SimpleNamespace(beam_call=SimpleNamespace(emit=self.queue.append)))
        return native.Prompt(app, SimpleNamespace(WAYLAND=True))

    def test_approval_callback_requires_fresh_receiver_physical_input(self):
        prompt = self.prompt()
        prompt.runtime = SimpleNamespace(physical_serial=lambda: 7, local_approval=Mock(return_value=False))
        choices = []
        buttons = MagicMock()
        record = {'source_id': 'source', 'action': {'version': 1, 'name': 'Example',
            'steps': [{'kind': 'beamer', 'action': 'show_action_list'}]},
            'bindings': {}, 'content_hash': 'a' * 64, 'revision': 1}
        with patch.object(native, 'QDialog'), patch.object(native, 'QVBoxLayout'), \
             patch.object(native, 'QPlainTextEdit'), patch.object(native, 'QLabel'), \
             patch.object(native, 'time_dialog'), \
             patch.object(native, 'QDialogButtonBox', return_value=buttons):
            prompt._present(record, choices.append)
        approve = buttons.accepted.connect.call_args.args[0]
        approve()
        self.assertEqual(choices, [])
        prompt.runtime.local_approval.return_value = True
        approve()
        self.assertEqual(choices, [True])
        buttons.button.return_value.setDefault.assert_called_with(True)

    def test_dismiss_ack_follows_dialog_close_and_is_queued(self):
        prompt = self.prompt()
        calls = []
        prompt.dialog = SimpleNamespace(close=lambda: calls.append('closed'),
                                        deleteLater=lambda: calls.append('deleted'))
        complete = lambda: calls.append('ack')
        with patch.object(native.QTimer, 'singleShot', side_effect=lambda _delay, callback: calls.append(callback)):
            prompt._dismiss(complete)
        self.assertEqual(calls[:2], ['closed', 'deleted'])
        self.assertIs(calls[2], complete)
        complete()
        self.assertEqual(calls[-1], 'ack')

    def test_worker_presentation_only_queues_the_native_ui(self):
        prompt = self.prompt()
        prompt.present({}, lambda _: None)
        self.assertEqual(len(self.queue), 1)
        self.assertIsNone(prompt.dialog)
