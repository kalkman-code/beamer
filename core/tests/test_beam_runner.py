"""Typed Beam flow execution contract with record-only adapters."""

import threading
import time
import unittest
from unittest import mock

from core.beam_runner import FlowRunner, RecordingAdapter, RunAbort, StepFailure
from core.tests import made_up_time


def action(*steps):
    return {'version': 1, 'name': 'Runner test', 'steps': list(steps)}


def branch(condition, then, otherwise=()):
    return {'kind': 'if', 'condition': condition, 'then': list(then), 'else': list(otherwise)}


@made_up_time.each_test
class BeamRunnerTests(unittest.TestCase):
    def test_operational_failure_is_visible_to_the_immediately_following_result_branch(self):
        adapter = RecordingAdapter(fail_on=('open_app',))
        runner = FlowRunner(adapter)

        result = runner.run(action(
            {'kind': 'open_app', 'binding': 'editor'},
            branch({'kind': 'last_result', 'is': 'failure'},
                   [{'kind': 'beamer', 'action': 'show_action_list'}],
                   [{'kind': 'beamer', 'action': 'return_home'}]),
        ))

        self.assertEqual(result.status, 'success')
        self.assertEqual([event[0] for event in adapter.events], ['open_app', 'beamer'])
        self.assertEqual(adapter.events[-1][1]['action'], 'show_action_list')

    def test_unhandled_operational_failure_stops_before_later_side_effects(self):
        adapter = RecordingAdapter(fail_on=('open_app',))
        runner = FlowRunner(adapter)

        result = runner.run(action(
            {'kind': 'open_app', 'binding': 'editor'},
            {'kind': 'beamer', 'action': 'show_action_list'},
        ))

        self.assertEqual(result.status, 'failure')
        self.assertEqual([event[0] for event in adapter.events], ['open_app'])

    def test_security_denial_cannot_be_converted_to_a_failure_branch(self):
        adapter = RecordingAdapter(abort_on=('open_app',))
        runner = FlowRunner(adapter)

        result = runner.run(action(
            {'kind': 'open_app', 'binding': 'editor'},
            branch({'kind': 'last_result', 'is': 'failure'},
                   [{'kind': 'beamer', 'action': 'show_action_list'}]),
        ))

        self.assertEqual(result.status, 'permission_denied')
        self.assertEqual([event[0] for event in adapter.events], ['open_app'])

    def test_result_of_an_empty_handling_branch_remains_the_failed_operation_result(self):
        adapter = RecordingAdapter(fail_on=('open_app',))
        runner = FlowRunner(adapter)

        result = runner.run(action(
            {'kind': 'open_app', 'binding': 'editor'},
            branch({'kind': 'last_result', 'is': 'failure'}, []),
            branch({'kind': 'last_result', 'is': 'failure'},
                   [{'kind': 'beamer', 'action': 'show_action_list'}],
                   [{'kind': 'beamer', 'action': 'return_home'}]),
        ))

        self.assertEqual(result.status, 'success')
        self.assertEqual([event[1].get('action') for event in adapter.events], [None, 'show_action_list'])

    def test_outer_result_branch_cannot_handle_an_unhandled_failure_inside_a_nested_branch(self):
        adapter = RecordingAdapter(fail_on=('open_app',))
        runner = FlowRunner(adapter)

        result = runner.run(action(
            branch({'kind': 'machine', 'is': 'workstation'},
                   [{'kind': 'open_app', 'binding': 'editor'}]),
            branch({'kind': 'last_result', 'is': 'failure'},
                   [{'kind': 'beamer', 'action': 'show_action_list'}]),
        ))

        self.assertEqual(result.status, 'failure')
        self.assertEqual([event[0] for event in adapter.events], ['open_app'])

    def test_unknown_condition_stops_as_unsupported_context(self):
        adapter = RecordingAdapter(unknown_conditions=True)
        runner = FlowRunner(adapter)

        result = runner.run(action(branch(
            {'kind': 'frontmost_app', 'is': 'editor'},
            [{'kind': 'beamer', 'action': 'show_action_list'}],
        )))

        self.assertEqual(result.status, 'unsupported_context')
        self.assertEqual(adapter.events, [])

    def test_stale_context_is_revalidated_before_each_side_effect_and_cannot_be_handled(self):
        class StaleAdapter(RecordingAdapter):
            def revalidate(self, step):
                super().revalidate(step)
                if step['kind'] == 'open_app':
                    raise RunAbort('stale_action')

        adapter = StaleAdapter()
        runner = FlowRunner(adapter)

        result = runner.run(action(
            {'kind': 'open_app', 'binding': 'editor'},
            branch({'kind': 'last_result', 'is': 'failure'},
                   [{'kind': 'beamer', 'action': 'show_action_list'}]),
        ))

        self.assertEqual(result.status, 'stale_action')
        self.assertEqual(adapter.revalidated, [{'kind': 'open_app', 'binding': 'editor'}])
        self.assertEqual(adapter.events, [])

    def test_total_deadline_stops_after_adapter_returns(self):
        clock = [0.0]

        class SlowAdapter(RecordingAdapter):
            def execute(self, step, cancel_event):
                super().execute(step, cancel_event)
                clock[0] = 31.0

        adapter = SlowAdapter()
        result = FlowRunner(adapter, clock=lambda: clock[0]).run(action(
            {'kind': 'beamer', 'action': 'show_action_list'},
            {'kind': 'beamer', 'action': 'return_home'},
        ))

        self.assertEqual(result.status, 'failure')
        self.assertEqual(result.reason, 'deadline')
        self.assertEqual([event[0] for event in adapter.events], ['beamer'])

    def test_timer_firing_before_clock_deadline_reports_deadline(self):
        class ImmediateTimer:
            def __init__(self, interval, function):
                self.function = function

            def start(self):
                self.function()

            def cancel(self):
                pass

        with mock.patch('core.beam_runner.threading.Timer', ImmediateTimer):
            result = FlowRunner(RecordingAdapter(), clock=lambda: 0.0).run(action(
                {'kind': 'beamer', 'action': 'show_action_list'},
            ))

        self.assertEqual(result.status, 'failure')
        self.assertEqual(result.reason, 'deadline')

    def test_user_cancel_before_clock_deadline_remains_cancelled(self):
        class InertTimer:
            def __init__(self, interval, function):
                pass

            def start(self):
                pass

            def cancel(self):
                pass

        class CancellingAdapter(RecordingAdapter):
            def execute(self, step, cancel_event):
                cancel_event.set()
                super().execute(step, cancel_event)

        with mock.patch('core.beam_runner.threading.Timer', InertTimer):
            result = FlowRunner(CancellingAdapter(), clock=lambda: 0.0).run(action(
                {'kind': 'beamer', 'action': 'show_action_list'},
            ))

        self.assertEqual(result.status, 'cancelled')
        self.assertEqual(result.reason, 'cancelled')

    def test_cancel_after_clock_deadline_reports_deadline_if_timer_is_delayed(self):
        clock = [0.0]

        class InertTimer:
            def __init__(self, interval, function):
                pass

            def start(self):
                pass

            def cancel(self):
                pass

        class LateCancellingAdapter(RecordingAdapter):
            def execute(self, step, cancel_event):
                cancel_event.set()
                clock[0] = 31.0
                super().execute(step, cancel_event)

        with mock.patch('core.beam_runner.threading.Timer', InertTimer):
            result = FlowRunner(LateCancellingAdapter(), clock=lambda: clock[0]).run(action(
                {'kind': 'beamer', 'action': 'show_action_list'},
            ))

        self.assertEqual(result.status, 'failure')
        self.assertEqual(result.reason, 'deadline')

    def test_deadline_event_wakes_a_blocked_adapter(self):
        entered = threading.Event()
        woke = threading.Event()

        class BlockingAdapter(RecordingAdapter):
            def execute(self, step, cancel_event):
                entered.set()
                if cancel_event.wait(1):
                    woke.set()
                raise RunAbort('cancelled')

        adapter = BlockingAdapter()
        with mock.patch('core.beam_runner.RUN_DEADLINE_SECONDS', 0.03):
            started = time.monotonic()
            result = FlowRunner(adapter).run(action(
                {'kind': 'beamer', 'action': 'show_action_list'},
            ))
            elapsed = time.monotonic() - started

        self.assertTrue(entered.is_set())
        self.assertTrue(woke.is_set())
        self.assertLess(elapsed, 0.5)
        self.assertEqual(result.status, 'failure')
        self.assertEqual(result.reason, 'deadline')

    def test_completed_delay_is_success_not_an_operational_timeout(self):
        adapter = RecordingAdapter()

        result = FlowRunner(adapter).run(action({'kind': 'wait', 'milliseconds': 0}))

        self.assertEqual(result.status, 'success')
        self.assertEqual(result.last_result, True)

    def test_untyped_adapter_exception_stops_as_indeterminate_and_releases_inputs(self):
        class BrokenAdapter(RecordingAdapter):
            def execute(self, step, cancel_event):
                self.events.append((step['kind'], dict(step)))
                self.owned_held.add('cmd')
                raise RuntimeError('completion cannot be established')

        adapter = BrokenAdapter()
        result = FlowRunner(adapter).run(action(
            {'kind': 'chord', 'key': 'z', 'modifiers': ['cmd']},
            {'kind': 'beamer', 'action': 'show_action_list'},
        ))

        self.assertEqual(result.status, 'indeterminate')
        self.assertEqual(result.reason, 'adapter_error')
        self.assertEqual(adapter.owned_held, set())
        self.assertEqual([event[0] for event in adapter.events], ['chord'])

    def test_condition_wait_timeout_is_an_operational_result_the_next_branch_can_handle(self):
        adapter = RecordingAdapter(wait_results={('frontmost_app', 'editor', None): False})
        runner = FlowRunner(adapter)

        result = runner.run(action(
            {'kind': 'wait', 'until': {'kind': 'frontmost_app', 'is': 'editor'}, 'timeout_ms': 1000},
            branch({'kind': 'last_result', 'is': 'failure'},
                   [{'kind': 'beamer', 'action': 'show_action_list'}]),
        ))

        self.assertEqual(result.status, 'success')
        self.assertEqual([event[0] for event in adapter.events], ['beamer'])

    def test_invalid_budget_is_rejected_before_any_adapter_effect(self):
        adapter = RecordingAdapter()
        runner = FlowRunner(adapter)
        oversized_node_list = action(*([{'kind': 'beamer', 'action': 'show_action_list'}] * 33))
        oversized_wait_total = action(*([{'kind': 'wait', 'milliseconds': 5000}] * 3))
        oversized_text = action({'kind': 'text', 'text': 'x' * 4097})

        for value in (oversized_node_list, oversized_wait_total, oversized_text):
            with self.subTest(steps=len(value['steps'])), self.assertRaises(ValueError):
                runner.run(value)

        self.assertEqual(adapter.events, [])

    def test_cancellation_releases_only_run_owned_inputs_and_stops_later_steps(self):
        entered = threading.Event()
        cancel = threading.Event()

        class WaitingAdapter(RecordingAdapter):
            def execute(self, step, cancel_event):
                if step['kind'] == 'chord':
                    self.events.append(('chord', step.copy()))
                    self.physical_held.add('shift')
                    self.owned_held.add('cmd')
                    entered.set()
                    cancel_event.wait(2)
                    return
                super().execute(step, cancel_event)

        adapter = WaitingAdapter()
        runner = FlowRunner(adapter)
        outcome = []
        worker = threading.Thread(target=lambda: outcome.append(runner.run(action(
            {'kind': 'chord', 'key': 'z', 'modifiers': ['cmd']},
            {'kind': 'beamer', 'action': 'show_action_list'},
        ), cancel_event=cancel)))
        worker.start()
        self.assertTrue(entered.wait(1))
        cancel.set()
        worker.join(1)

        self.assertFalse(worker.is_alive())
        self.assertEqual(outcome[0].status, 'cancelled')
        self.assertEqual(adapter.owned_held, set())
        self.assertEqual(adapter.physical_held, {'shift'})
        self.assertEqual([event[0] for event in adapter.events], ['chord'])

    def test_runner_rejects_a_second_simultaneous_run_as_busy(self):
        entered = threading.Event()
        release = threading.Event()

        class BlockingAdapter(RecordingAdapter):
            def execute(self, step, cancel_event):
                entered.set()
                release.wait(2)
                super().execute(step, cancel_event)

        adapter = BlockingAdapter()
        runner = FlowRunner(adapter)
        first = []
        worker = threading.Thread(target=lambda: first.append(runner.run(action(
            {'kind': 'beamer', 'action': 'show_action_list'},
        ))))
        worker.start()
        self.assertTrue(entered.wait(1))

        second = runner.run(action({'kind': 'beamer', 'action': 'return_home'}))
        release.set()
        worker.join(1)

        self.assertEqual(second.status, 'busy')
        self.assertEqual(first[0].status, 'success')
        self.assertEqual([event[1]['action'] for event in adapter.events], ['show_action_list'])

    def test_stop_all_cancels_the_active_run(self):
        entered = threading.Event()

        class WaitingAdapter(RecordingAdapter):
            def execute(self, step, cancel_event):
                entered.set()
                cancel_event.wait(2)
                super().execute(step, cancel_event)

        adapter = WaitingAdapter()
        runner = FlowRunner(adapter)
        outcome = []
        worker = threading.Thread(target=lambda: outcome.append(runner.run(action(
            {'kind': 'beamer', 'action': 'show_action_list'},
        ))))
        worker.start()
        self.assertTrue(entered.wait(1))

        self.assertTrue(runner.stop_all())
        worker.join(1)

        self.assertFalse(worker.is_alive())
        self.assertEqual(outcome[0].status, 'cancelled')
        self.assertEqual(adapter.events, [])

    def test_cancelled_delay_returns_promptly_and_releases_adapter_inputs(self):
        adapter = RecordingAdapter()
        runner = FlowRunner(adapter)
        cancel = threading.Event()
        outcome = []
        worker = threading.Thread(target=lambda: outcome.append(runner.run(action(
            {'kind': 'wait', 'milliseconds': 5000},
        ), cancel_event=cancel)))
        worker.start()
        time.sleep(0.03)
        cancel.set()
        worker.join(0.5)

        self.assertFalse(worker.is_alive())
        self.assertEqual(outcome[0].status, 'cancelled')
        self.assertEqual(adapter.releases, 1)

    def test_adapter_abort_statuses_are_limited_to_wire_run_results(self):
        for status in ('cancelled', 'unsupported_context', 'permission_denied', 'stale_action', 'indeterminate'):
            with self.subTest(status=status):
                self.assertEqual(RunAbort(status).status, status)
        with self.assertRaises(ValueError):
            RunAbort('success')


if __name__ == '__main__':
    unittest.main()
