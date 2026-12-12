"""Typed, local-only Beam flow execution over caller-supplied adapters."""

import threading
import time
from dataclasses import dataclass

from . import beam
from .beam_wire import RUN_STATUSES

RUN_DEADLINE_SECONDS = 30
_RUN_STATUSES = frozenset(RUN_STATUSES)


class StepFailure(Exception):
    """An operational step failed and may be consumed by the next last_result branch."""


class RunAbort(Exception):
    """A fatal run outcome which a flow branch must never consume."""

    def __init__(self, status, reason=''):
        if status not in _RUN_STATUSES - {'success'}:
            raise ValueError('Unsupported run abort status')
        self.status = status
        self.reason = reason
        super().__init__(reason or status)




@dataclass(frozen=True)
class RunResult:
    status: str
    last_result: bool | None = None
    step_index: int | None = None
    reason: str | None = None


class RecordingAdapter:
    """Safe record-only adapter for tests and dry-run evidence; it has no OS effects."""

    def __init__(self, *, conditions=None, wait_results=None, fail_on=(), abort_on=(), unknown_conditions=False):
        self.conditions = dict(conditions or {})
        self.wait_results = dict(wait_results or {})
        self.fail_on = set(fail_on)
        self.abort_on = set(abort_on)
        self.unknown_conditions = unknown_conditions
        self.events = []
        self.revalidated = []
        self.releases = 0
        self.physical_held = set()
        self.owned_held = set()

    @staticmethod
    def _condition_key(condition):
        return condition['kind'], condition.get('is'), condition.get('end')

    def revalidate(self, step):
        self.revalidated.append(dict(step))

    def execute(self, step, cancel_event):
        if cancel_event.is_set():
            raise RunAbort('cancelled')
        kind = step['kind']
        self.events.append((kind, dict(step)))
        if kind in self.abort_on:
            raise RunAbort('permission_denied')
        if kind in self.fail_on:
            raise StepFailure(kind)

    def evaluate(self, condition):
        if self.unknown_conditions:
            return None
        return self.conditions.get(self._condition_key(condition), True)

    def wait_for(self, condition, timeout_ms, cancel_event):
        if self.unknown_conditions:
            return None
        return self.wait_results.get(self._condition_key(condition), True)

    def release_owned_inputs(self):
        self.releases += 1
        self.owned_held.clear()


class _DeadlineExceeded(Exception):
    pass


class FlowRunner:
    """Serial runner; instantiate one per destination and reuse it for all sources."""

    def __init__(self, adapter, *, clock=None):
        self.adapter = adapter
        self._clock = clock or time.monotonic
        self._run_lock = threading.Lock()
        self._active_lock = threading.Lock()
        self._active_cancel = None

    def cancel(self):
        with self._active_lock:
            active = self._active_cancel
            if active is None:
                return False
            active.set()
            return True

    def stop_all(self):
        return self.cancel()

    def _check(self, cancel_event, deadline):
        if cancel_event.is_set():
            if self._clock() >= deadline:
                raise _DeadlineExceeded
            raise RunAbort('cancelled')
        if self._clock() >= deadline:
            raise _DeadlineExceeded

    def _evaluate(self, condition, last_result, cancel_event, deadline):
        if condition['kind'] == 'last_result':
            if last_result is None:
                raise RunAbort('unsupported_context')
            return last_result == (condition['is'] == 'success')
        self._check(cancel_event, deadline)
        value = self.adapter.evaluate(condition)
        self._check(cancel_event, deadline)
        if value is None:
            raise RunAbort('unsupported_context')
        if type(value) is not bool:
            raise RunAbort('unsupported_context')
        return value

    def _leaf(self, step, cancel_event, deadline):
        self._check(cancel_event, deadline)
        self.adapter.revalidate(step)
        self._check(cancel_event, deadline)
        kind = step['kind']
        if kind == 'wait':
            if 'milliseconds' in step:
                remaining = max(0.0, deadline - self._clock())
                cancel_event.wait(min(step['milliseconds'] / 1000, remaining))
                self._check(cancel_event, deadline)
                return
            remaining_ms = max(0, int((deadline - self._clock()) * 1000))
            timeout_ms = min(step['timeout_ms'], remaining_ms)
            value = self.adapter.wait_for(step['until'], timeout_ms, cancel_event)
            self._check(cancel_event, deadline)
            if value is None:
                raise RunAbort('unsupported_context')
            if type(value) is not bool:
                raise RunAbort('unsupported_context')
            if not value:
                if remaining_ms <= step['timeout_ms']:
                    raise _DeadlineExceeded
                raise StepFailure('condition wait timed out')
            return
        self.adapter.execute(step, cancel_event)
        self._check(cancel_event, deadline)

    def _steps(self, items, state, cancel_event, deadline):
        for index, step in enumerate(items):
            self._check(cancel_event, deadline)
            state['step_index'] += 1
            try:
                if step['kind'] == 'if':
                    condition = step['condition']
                    result = self._evaluate(condition, state['last_result'], cancel_event, deadline)
                    self._steps(step['then'] if result else step['else'], state, cancel_event, deadline)
                else:
                    self._leaf(step, cancel_event, deadline)
                    state['last_result'] = True
            except StepFailure:
                state['last_result'] = False
                next_step = items[index + 1] if index + 1 < len(items) else None
                if (next_step is None or next_step['kind'] != 'if'
                        or next_step['condition']['kind'] != 'last_result'):
                    raise RunAbort('failure', 'step_failure') from None

    def run(self, action, *, cancel_event=None):
        validated = beam.validate_action(action)
        if not self._run_lock.acquire(blocking=False):
            return RunResult('busy')
        cancel_event = cancel_event or threading.Event()
        with self._active_lock:
            self._active_cancel = cancel_event
        deadline = self._clock() + RUN_DEADLINE_SECONDS
        deadline_fired = threading.Event()

        def fire_deadline():
            deadline_fired.set()
            cancel_event.set()

        deadline_timer = threading.Timer(RUN_DEADLINE_SECONDS, fire_deadline)
        deadline_timer.daemon = True
        deadline_timer.start()
        state = {'last_result': None, 'step_index': -1}
        status = 'success'
        reason = None
        try:
            self._steps(validated['steps'], state, cancel_event, deadline)
            self._check(cancel_event, deadline)
        except _DeadlineExceeded:
            status = 'failure'
            reason = 'deadline'
        except RunAbort as error:
            if (error.status == 'cancelled'
                    and (deadline_fired.is_set() or self._clock() >= deadline)):
                status = 'failure'
                reason = 'deadline'
            else:
                status = error.status
                reason = error.reason or error.status
        except StepFailure:
            status = 'failure'
            reason = 'step_failure'
        except Exception:
            status = 'indeterminate'
            reason = 'adapter_error'
        finally:
            deadline_timer.cancel()
            try:
                self.adapter.release_owned_inputs()
            except Exception:
                status = 'indeterminate'
                reason = 'release_error'
            with self._active_lock:
                self._active_cancel = None
            self._run_lock.release()
        return RunResult(status, state['last_result'], state['step_index'], reason)
