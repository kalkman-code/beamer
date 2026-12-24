import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core.beam_consent import JournalledRunner, ReceiverConfirmation
from core.beam_execution import BeamExecutionJournal, ExecutionStoreError
from core.beam_runner import RecordingAdapter, RunAbort
from core.tests import made_up_time
from core.tests.test_beam_execution import OWNER, PEER, RUN, metadata


def action(*steps):
    return {'version': 1, 'name': 'Consent test', 'steps': list(steps)}


@made_up_time.each_test
class ConsentTests(unittest.TestCase):
    def setUp(self):
        self.cancel = threading.Event()
        self.addCleanup(self.cancel.set)
        self.shown = threading.Event()
        self.dismissed = threading.Event()
        self.finished = threading.Event()
        self.choices = []
        self.close_callbacks = []
        self.results = []
        self.current = True

    def start(self, *, auto_close=True, timeout=1):
        def present(summary, choose):
            self.choices.append(choose)
            self.shown.set()
        def dismiss(closed):
            self.close_callbacks.append(closed)
            self.dismissed.set()
            if auto_close: closed()
        self.confirmation = ReceiverConfirmation(present, dismiss, timeout=timeout)
        def work():
            self.results.append(self.confirmation.wait({}, self.cancel, lambda: self.current))
            self.finished.set()
        thread = threading.Thread(target=work)
        thread.start()
        self.addCleanup(lambda: thread.join(1.1))
        self.assertTrue(self.shown.wait(.5))

    def test_local_denial_does_not_approve_the_run(self):
        confirmation = ReceiverConfirmation(lambda summary, choose: choose(False),
                                            lambda closed: closed())
        self.assertEqual(confirmation.wait({}, threading.Event(), lambda: True), 'permission_denied')

    def test_pending_approval_and_async_dismissal_keep_the_input_fence(self):
        self.start(auto_close=False)
        self.assertTrue(self.confirmation.pending)
        self.assertEqual(self.results, [])
        self.assertTrue(self.choices[0](True))
        self.assertTrue(self.dismissed.wait(.5))
        self.assertTrue(self.confirmation.pending)
        self.assertEqual(self.results, [])
        self.close_callbacks[0]()
        self.assertTrue(self.finished.wait(.5))
        self.assertEqual(self.results, ['success'])
        self.assertFalse(self.confirmation.pending)
        self.assertFalse(self.choices[0](True))

    def test_revalidation_after_actual_dismissal_rejects_changed_context(self):
        self.start(auto_close=False)
        self.choices[0](True)
        self.assertTrue(self.dismissed.wait(.5))
        self.current = False
        self.close_callbacks[0]()
        self.assertTrue(self.finished.wait(.5))
        self.assertEqual(self.results, ['unsupported_context'])

    def test_timeout_refuses_a_late_local_approval(self):
        self.start(timeout=.03)
        self.assertTrue(self.finished.wait(.5))
        self.assertEqual(self.results, ['permission_denied'])
        self.assertFalse(self.choices[0](True))

    def test_external_cancel_wakes_confirmation_without_a_retry(self):
        self.start()
        self.cancel.set()
        self.assertTrue(self.finished.wait(.5))
        self.assertEqual(self.results, ['cancelled'])
        self.assertFalse(self.choices[0](True))

    def test_escape_or_stop_cancels_the_private_waiter(self):
        self.start()
        self.assertTrue(self.confirmation.cancel())
        self.assertTrue(self.finished.wait(.5))
        self.assertEqual(self.results, ['cancelled'])

    def test_missing_dismiss_ack_keeps_fence_after_timeout(self):
        self.start(auto_close=False, timeout=.03)
        self.choices[0](True)
        self.assertTrue(self.finished.wait(.5))
        self.assertEqual(self.results, ['cancelled'])
        self.assertTrue(self.confirmation.pending)
        self.close_callbacks[0]()
        self.assertFalse(self.confirmation.pending)

    def test_timeout_declines_while_async_prompt_dismissal_is_still_pending(self):
        self.start(auto_close=False, timeout=.03)
        self.assertTrue(self.finished.wait(.5))
        self.assertEqual(self.results, ['permission_denied'])
        self.assertTrue(self.confirmation.pending)
        self.close_callbacks[0]()
        self.assertFalse(self.confirmation.pending)

    def test_a_second_request_cannot_replace_the_pending_local_prompt(self):
        self.start()
        self.assertEqual(self.confirmation.wait({}, self.cancel, lambda: True), 'busy')
        self.assertEqual(len(self.choices), 1)
        self.choices[0](False)
        self.assertTrue(self.finished.wait(.5))

    def test_untrusted_truthy_choice_is_not_local_approval(self):
        confirmation = ReceiverConfirmation(lambda summary, choose: choose({'approved': True}),
                                            lambda closed: closed())
        self.assertEqual(confirmation.wait({}, self.cancel, lambda: True), 'permission_denied')


@made_up_time.each_test
class JournalledRunnerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'execution.sqlite'
        self.journal = BeamExecutionJournal(self.path, OWNER)
        self.addCleanup(self.journal.close)
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'reserved')

    def run_flow(self, body, adapter=None, cancel_event=None):
        adapter = adapter or RecordingAdapter()
        result = JournalledRunner(adapter, self.journal, PEER, RUN).run(body, cancel_event=cancel_event)
        return result, adapter

    def test_native_effect_has_a_durable_step_reservation_before_dispatch(self):
        adapter = RecordingAdapter()
        original = adapter.execute
        observations = []
        def effect(step, cancel):
            rows = self.journal.audit_snapshot()
            observations.append(rows[0]['steps'])
            original(step, cancel)
        adapter.execute = effect
        result = JournalledRunner(adapter, self.journal, PEER, RUN).run(action({'kind': 'key', 'key': 'b'}))
        self.assertEqual(result.status, 'success')
        self.assertEqual(observations, [[{'index': 0, 'kind': 'key', 'status': 'indeterminate'}]])
        self.assertEqual(adapter.events, [('key', {'kind': 'key', 'key': 'b'})])

    def test_replay_returns_the_saved_result_without_another_effect(self):
        body = action({'kind': 'key', 'key': 'b'})
        result, adapter = self.run_flow(body)
        self.assertEqual(result.status, 'success')
        second, replay_adapter = self.run_flow(body)
        self.assertEqual(second.status, 'success')
        self.assertEqual(replay_adapter.events, [])
        self.assertEqual(len(adapter.events), 1)

    def test_real_last_result_branch_keeps_operational_failure_handleable(self):
        body = action({'kind': 'open_app', 'binding': 'editor'},
            {'kind': 'if', 'condition': {'kind': 'last_result', 'is': 'failure'},
             'then': [{'kind': 'beamer', 'action': 'show_action_list'}], 'else': []})
        result, adapter = self.run_flow(body, RecordingAdapter(fail_on=('open_app',)))
        self.assertEqual(result.status, 'success')
        self.assertEqual([event[0] for event in adapter.events], ['open_app', 'beamer'])
        self.assertEqual([row['status'] for row in self.journal.audit_snapshot()[0]['steps']],
                         ['failure', 'success', 'success'])

    def test_fatal_result_never_reaches_an_otherwise_branch(self):
        body = action({'kind': 'open_app', 'binding': 'editor'},
            {'kind': 'if', 'condition': {'kind': 'last_result', 'is': 'failure'},
             'then': [{'kind': 'key', 'key': 'b'}], 'else': []})
        result, adapter = self.run_flow(body, RecordingAdapter(abort_on=('open_app',)))
        self.assertEqual(result.status, 'permission_denied')
        self.assertEqual([event[0] for event in adapter.events], ['open_app'])
        self.assertEqual(self.journal.reserve_step(PEER, RUN, 2, 'key'), 'permission_denied')

    def test_false_branch_uses_its_stable_full_tree_index(self):
        body = action({'kind': 'if', 'condition': {'kind': 'machine', 'is': 'work'},
                       'then': [{'kind': 'key', 'key': 'a'}],
                       'else': [{'kind': 'key', 'key': 'b'}]})
        result, adapter = self.run_flow(body, RecordingAdapter(conditions={('machine', 'work', None): False}))
        self.assertEqual(result.status, 'success')
        self.assertEqual(adapter.events, [('key', {'kind': 'key', 'key': 'b'})])
        self.assertEqual([row['index'] for row in self.journal.audit_snapshot()[0]['steps']], [0, 2])

    def test_waits_are_audited_without_making_native_calls(self):
        result, adapter = self.run_flow(action({'kind': 'wait', 'milliseconds': 0},
            {'kind': 'beamer', 'action': 'show_action_list'}))
        self.assertEqual(result.status, 'success')
        self.assertEqual([row['kind'] for row in self.journal.audit_snapshot()[0]['steps']], ['wait', 'beamer'])
        self.assertEqual([event[0] for event in adapter.events], ['beamer'])

    def test_active_wait_deadline_remains_failure_and_cannot_choose_a_result_branch(self):
        with mock.patch('core.beam_runner.RUN_DEADLINE_SECONDS', .03):
            result, adapter = self.run_flow(action({'kind': 'wait', 'milliseconds': 100},
                {'kind': 'if', 'condition': {'kind': 'last_result', 'is': 'failure'},
                 'then': [{'kind': 'key', 'key': 'b'}], 'else': []}))
        self.assertEqual(result.status, 'failure')
        self.assertEqual(result.reason, 'deadline')
        self.assertEqual(adapter.events, [])

    def test_unknown_native_outcome_is_terminal_indeterminate(self):
        adapter = RecordingAdapter()
        def effect(step, cancel):
            adapter.events.append(('dispatch', step['kind']))
            raise OSError('private path must not reach the result')
        adapter.execute = effect
        result, _ = self.run_flow(action({'kind': 'key', 'key': 'b'},
                                        {'kind': 'key', 'key': 'c'}), adapter)
        self.assertEqual(result.status, 'indeterminate')
        self.assertEqual(adapter.events, [('dispatch', 'key')])
        self.assertNotIn('private', repr(result))

    def test_cancellation_after_dispatch_is_conservatively_indeterminate(self):
        adapter = RecordingAdapter()
        def effect(step, cancel):
            adapter.events.append(('dispatch', step['kind']))
            cancel.set()
            raise RunAbort('cancelled')
        adapter.execute = effect
        result, _ = self.run_flow(action({'kind': 'key', 'key': 'b'},
                                        {'kind': 'key', 'key': 'c'}), adapter)
        self.assertEqual(result.status, 'indeterminate')
        self.assertEqual(adapter.events, [('dispatch', 'key')])

    def test_crash_after_dispatch_cannot_be_resumed_on_reopen(self):
        adapter = RecordingAdapter()
        original = adapter.execute
        def effect(step, cancel):
            original(step, cancel)
            self.journal.close()
        adapter.execute = effect
        result, _ = self.run_flow(action({'kind': 'key', 'key': 'b'}), adapter)
        self.assertEqual(result.status, 'indeterminate')
        self.journal = BeamExecutionJournal(self.path, OWNER)
        self.addCleanup(self.journal.close)
        self.assertEqual(self.journal.reserve_run(PEER, RUN, metadata()), 'indeterminate')
        self.assertEqual(len(adapter.events), 1)

    def test_failed_reservation_never_reaches_native_dispatch(self):
        adapter = RecordingAdapter()
        with mock.patch.object(self.journal, '_commit', side_effect=OSError('private path')):
            result, _ = self.run_flow(action({'kind': 'key', 'key': 'b'}), adapter)
        self.assertEqual(result.status, 'indeterminate')
        self.assertEqual(adapter.events, [])

    def test_failed_terminal_receipt_is_not_reported_as_success(self):
        with mock.patch.object(self.journal, 'finish_run', side_effect=ExecutionStoreError('unavailable')):
            result, adapter = self.run_flow(action({'kind': 'key', 'key': 'b'}))
        self.assertEqual(result.status, 'indeterminate')
        self.assertEqual(len(adapter.events), 1)
