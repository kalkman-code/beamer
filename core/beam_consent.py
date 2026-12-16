"""Receiver-local approval and durable runner integration; no platform imports.

The native UI receives a private decision closure, never a source-visible token.
It must call the dismissal acknowledgement only after the prompt is actually gone.
``pending`` remains true until that acknowledgement, including a failed dismissal.
The receiver uses it to fence ordinary remote input and authority-bearing dialogs.
The runtime still owns the single worker, cancellation event and route checks.
"""

import copy
import threading
import time
from dataclasses import replace
from functools import wraps

from .beam_execution import ExecutionStoreError
from .i18n import CONSENT_SECONDS
from .beam_runner import FlowRunner, RunAbort, RunResult, StepFailure, _DeadlineExceeded


def receiver_local_review(method):
    @wraps(method)
    def review(view, *args, **kwargs):
        runtime = getattr(view, 'runtime', None)
        if runtime is None:
            return False
        reviewing = False
        try:
            with runtime.authority_review():
                reviewing = True
                view._authority_serial = runtime.physical_serial()
                return method(view, *args, **kwargs)
        except RunAbort as abort:
            # Refused before the review began: say why rather than leave a click doing nothing
            # (beam-linux, 09-12-2026). A view without the hook keeps the old quiet refusal.
            notice = getattr(view, 'review_unavailable', None)
            if not reviewing and callable(notice):
                notice(abort)
            return False
    return review


def audit_report(rows):
    if not rows:
        return 'No recent Beam runs.'
    lines = []
    for row in rows:
        lines.append(f"{row['local_timestamp']} ({row['timezone']}) · {row['status']}")
        lines.append(f"Source: {row['source_id']} · Action: {row['action_id']} · Revision: {row['revision']}")
        lines.append('SHA-256: ' + row['content_hash'])
        lines.extend(f"\t{step['index'] + 1}. {step['kind']} · {step['status']}" for step in row['steps'])
        lines.append('')
    return '\n'.join(lines)


class ReceiverConfirmation:
    def __init__(self, present, dismiss, *, timeout=CONSENT_SECONDS, clock=time.monotonic):
        if not 0 < timeout <= 30:
            raise ValueError('Invalid Beam confirmation timeout')
        self._present = present
        self._dismiss = dismiss
        self._timeout = timeout
        self._clock = clock
        self._lock = threading.RLock()
        self._active = None

    @property
    def pending(self):
        with self._lock:
            return self._active is not None

    @property
    def deadline(self):
        with self._lock:
            return self._active['deadline'] if self._active is not None else None

    def cancel(self):
        with self._lock:
            if self._active is None:
                return False
            self._active['choice'] = 'cancelled'
            self._active['chosen'].set()
            return True

    def wait(self, summary, cancel_event, current):
        if cancel_event.is_set(): return 'cancelled'
        if current() is not True: return 'unsupported_context'
        with self._lock:
            if self._active is not None: return 'busy'
            deadline = self._clock() + self._timeout
            state = {'choice': None, 'chosen': threading.Event(), 'closed': threading.Event(),
                     'deadline': deadline}
            self._active = state

        def choose(approved):
            with self._lock:
                if self._active is not state or state['choice'] is not None:
                    return False
                state['choice'] = ('success' if approved is True else 'permission_denied')
                if cancel_event.is_set():
                    state['choice'] = 'cancelled'
                elif self._clock() >= deadline:
                    state['choice'] = 'permission_denied'
                state['chosen'].set()
                return True

        def cancelled():
            if cancel_event.wait(self._timeout):
                with self._lock:
                    if self._active is state:
                        state['choice'] = 'cancelled'
                        state['chosen'].set()

        threading.Thread(target=cancelled, name='Beam-consent-cancel', daemon=True).start()
        try:
            self._present(copy.deepcopy(summary), choose)
        except Exception:
            with self._lock:
                state['choice'] = 'unsupported_context'
                state['chosen'].set()
        if not state['chosen'].wait(max(0, deadline - self._clock())):
            with self._lock:
                if state['choice'] is None:
                    state['choice'] = 'cancelled' if cancel_event.is_set() else 'permission_denied'

        def closed():
            with self._lock:
                if self._active is state:
                    self._active = None
                state['closed'].set()

        try:
            self._dismiss(closed)
        except Exception:
            return 'unsupported_context'
        if state['choice'] != 'success':
            return state['choice']
        if not state['closed'].wait(max(0, deadline - self._clock())):
            with self._lock:
                state['choice'] = 'cancelled'
            return 'cancelled'
        if cancel_event.is_set(): return 'cancelled'
        if state['choice'] == 'success' and current() is not True:
            return 'unsupported_context'
        return state['choice']


class JournalledRunner(FlowRunner):
    """The existing runner with durable reservations around leaves and predicates."""

    def __init__(self, adapter, journal, peer_id, run_id, *, clock=None):
        super().__init__(adapter, clock=clock)
        self.journal = journal
        self.peer_id = peer_id
        self.run_id = run_id
        self._indices = {}
        self._conditions = {}

    def _complete(self, index, status):
        try:
            self.journal.complete_step(self.peer_id, self.run_id, index, status)
        except ExecutionStoreError:
            raise RunAbort('indeterminate') from None

    def _perform(self, step, operation, *, uncertain_cancel=False):
        index = self._indices[id(step)]
        try:
            status = self.journal.reserve_step(self.peer_id, self.run_id, index, step['kind'])
        except ExecutionStoreError:
            raise RunAbort('indeterminate') from None
        if status != 'reserved':
            raise RunAbort('indeterminate' if status == 'success' else status)
        try:
            value = operation()
        except _DeadlineExceeded:
            self._complete(index, 'failure')
            raise
        except StepFailure:
            self._complete(index, 'failure')
            raise
        except RunAbort as error:
            status = 'indeterminate' if error.status == 'cancelled' and uncertain_cancel else error.status
            self._complete(index, status)
            raise RunAbort(status) from None
        except Exception:
            self._complete(index, 'indeterminate')
            raise RunAbort('indeterminate') from None
        self._complete(index, 'success')
        return value

    def _leaf(self, step, cancel_event, deadline):
        return self._perform(step, lambda: super(JournalledRunner, self)._leaf(step, cancel_event, deadline),
                             uncertain_cancel=step['kind'] != 'wait')

    def _evaluate(self, condition, last_result, cancel_event, deadline):
        step = self._conditions.get(id(condition))
        if step is None:
            raise RunAbort('unsupported_context')
        return self._perform(step, lambda: super(JournalledRunner, self)._evaluate(
            condition, last_result, cancel_event, deadline))

    def _steps(self, items, state, cancel_event, deadline):
        def visit(steps):
            for step in steps:
                self._indices[id(step)] = len(self._indices)
                if step['kind'] == 'if':
                    self._conditions[id(step['condition'])] = step
                    visit(step['then']); visit(step['else'])
        if state['step_index'] == -1:
            self._indices = {}
            self._conditions = {}
            visit(items)
        return super()._steps(items, state, cancel_event, deadline)

    def run(self, action, *, cancel_event=None):
        result = super().run(action, cancel_event=cancel_event)
        if result.status == 'busy' and result.step_index is None:
            return result
        try:
            status = self.journal.finish_run(self.peer_id, self.run_id, result.status)
        except ExecutionStoreError:
            return RunResult('indeterminate', reason='execution_receipt')
        return result if status == result.status else replace(result, status=status, reason='execution_receipt')
