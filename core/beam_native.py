"""Receiver-local policy for the native Beam operations; no GUI imports."""

import datetime
import os
import stat
import threading
import time
from pathlib import Path

from . import beam
from .beam_runner import RunAbort, StepFailure
from .beam_store import _check_bindings, _binding_requirements

_DOCUMENTS = frozenset(('.txt', '.md', '.pdf', '.png', '.jpg', '.jpeg', '.gif', '.webp',
                        '.csv', '.json', '.rtf', '.docx', '.xlsx', '.pptx'))
_EXECUTABLE_MAGIC = (b'#!', b'MZ', b'\x7fELF', b'\xfe\xed\xfa\xce', b'\xce\xfa\xed\xfe',
                     b'\xfe\xed\xfa\xcf', b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe')


def safe_file(identity, is_local):
    """Storage validation is lexical; execution also checks the resolved native object."""
    try:
        _check_bindings({'file': {'kind': 'file', 'identity': identity, 'label': 'File'}})
        path = Path(identity).resolve(strict=True)
        info = path.stat()
        if (not stat.S_ISREG(info.st_mode) or path.suffix.casefold() not in _DOCUMENTS
                or not is_local(path) or (os.name != 'nt' and info.st_mode & 0o111)):
            raise RunAbort('unsupported_context')
        with path.open('rb') as source:
            if source.read(8).startswith(_EXECUTABLE_MAGIC):
                raise RunAbort('unsupported_context')
        return path
    except RunAbort:
        raise
    except (OSError, ValueError):
        raise RunAbort('unsupported_context') from None


def safe_url(url):
    try:
        beam.validate_action({'version': 1, 'name': 'URL', 'steps': [{'kind': 'open_url', 'url': url}]})
    except ValueError:
        raise RunAbort('unsupported_context') from None
    return url


def native_completion(submit, cancel_event, timeout=2):
    """Bound an asynchronous native request without polling a UI/capture thread."""
    finished = threading.Event()
    outcome = []
    def complete(success):
        outcome.append(success)
        finished.set()
    def cancelled():
        if cancel_event.wait(timeout): finished.set()
    threading.Thread(target=cancelled, name='Beam-open-cancel', daemon=True).start()
    submit(complete)
    if not finished.wait(timeout):
        cancel_event.set()
        raise RunAbort('indeterminate')
    if cancel_event.is_set():
        raise RunAbort('cancelled')
    if not outcome:
        raise RunAbort('indeterminate')
    if isinstance(outcome[0], Exception):
        raise outcome[0]
    if outcome[0] is not True:
        raise StepFailure('Native open request refused')


class NativeAdapter:
    def __init__(self, backend, bindings, machine_id, *, current=lambda: True, anchor=None,
                 local_now=None):
        self.backend = backend
        self.bindings = _check_bindings(bindings)
        self.machine_id = machine_id
        self.current = current
        self.anchor = tuple(anchor if anchor is not None else backend.pointer())
        self.topology = dict(backend.displays())
        coordinate_signature = getattr(backend, 'coordinate_signature', lambda: None)
        self.coordinate_signature = coordinate_signature()
        self.local_now = local_now or (lambda: datetime.datetime.now().astimezone())
        self.owned = []

    def _binding(self, slot, kind):
        value = self.bindings.get(slot)
        if value is None or value['kind'] != kind:
            raise RunAbort('unsupported_context')
        return value['identity']

    def _session(self):
        if self.current() is not True:
            raise RunAbort('unsupported_context')
        ready = self.backend.session_ready()
        if ready is not True:
            raise RunAbort('permission_denied' if ready is False else 'unsupported_context')

    def _app(self, slot):
        expected = self.backend.resolve_app(self._binding(slot, 'app'))
        actual = self.backend.frontmost()
        if not expected or not actual or actual != expected:
            raise RunAbort('unsupported_context')
        return expected

    def _inputs(self):
        owned = set(self.owned)
        physical = getattr(self.backend, 'physically_held', None)
        if physical is not None and any(physical(kind, name) for kind, name in owned):
            raise RunAbort('unsupported_context')
        if ((set(self.backend.physical_inputs()) | set(self.backend.injected_inputs())) - owned):
            raise RunAbort('unsupported_context')

    def _keys(self, step):
        modifiers = step.get('modifiers', [])
        primary = 'cmd' if self.backend.platform == 'macos' else 'ctrl'
        keys = [primary if key == 'primary' else key for key in modifiers] + [step['key']]
        if len(set(keys)) != len(keys) or not all(self.backend.supports_key(key) for key in keys):
            raise RunAbort('unsupported_context')
        return keys

    def _point(self, step):
        displays = self.backend.displays()
        signature = getattr(self.backend, 'coordinate_signature', lambda: None)()
        if displays != self.topology or signature != self.coordinate_signature:
            raise RunAbort('unsupported_context')
        if step.get('at') == 'anchor':
            point = self.anchor
            if not any(rect.x <= point[0] < rect.right and rect.y <= point[1] < rect.bottom
                       for rect in displays.values()):
                raise RunAbort('unsupported_context')
            return point
        identity = self._binding(step['display'], 'display')
        rect = displays.get(identity)
        convert = getattr(self.backend, 'logical_point', None)
        if convert is not None:
            point = convert(identity, step['x'], step['y'])
            if (rect is None or point is None or not rect.x <= point[0] < rect.right
                    or not rect.y <= point[1] < rect.bottom):
                raise RunAbort('unsupported_context')
            return point
        if rect is None or not 0 <= step['x'] < rect.width or not 0 <= step['y'] < rect.height:
            raise RunAbort('unsupported_context')
        return rect.x + step['x'], rect.y + step['y']

    def preflight(self, action):
        for slot, kinds in _binding_requirements(action).items():
            if len(kinds) != 1:
                raise RunAbort('unsupported_context')
            kind = next(iter(kinds))
            identity = self._binding(slot, kind)
            if kind == 'app' and not self.backend.resolve_app(identity):
                raise RunAbort('unsupported_context')
        def visit(items):
            for step in items:
                kind = step['kind']
                if kind in ('key', 'chord'):
                    self._keys(step)
                if kind == 'open_file':
                    safe_file(self._binding(step['binding'], 'file'), self.backend.local_file)
                elif kind == 'open_app':
                    if not self.backend.resolve_app(self._binding(step['binding'], 'app')):
                        raise RunAbort('unsupported_context')
                elif kind == 'open_url':
                    safe_url(step['url'])
                elif kind in ('move', 'click'):
                    self._point(step)
                elif kind == 'switch_machine':
                    # Routing APIs queue a switch; job15 must prove the acceptance receipt.
                    raise RunAbort('unsupported_context')
                elif kind == 'if':
                    if step['condition']['kind'] == 'frontmost_app' and self.evaluate(step['condition']) is None:
                        raise RunAbort('unsupported_context')
                    visit(step['then']); visit(step['else'])
                elif kind == 'wait' and 'until' in step:
                    if step['until']['kind'] == 'frontmost_app' and self.evaluate(step['until']) is None:
                        raise RunAbort('unsupported_context')
        self._session()
        visit(action['steps'])

    def revalidate(self, step):
        self._session()
        if 'app' in step:
            self._app(step['app'])
        if step['kind'] in ('key', 'chord', 'text', 'move', 'click'):
            self._inputs()

    def _check(self, step, cancel):
        if cancel.is_set():
            raise RunAbort('cancelled')
        self.revalidate(step)

    def execute(self, step, cancel_event):
        self._check(step, cancel_event)
        self.backend.cancel_event = cancel_event
        self.backend.before_effect = lambda: self._check(step, cancel_event)
        kind = step['kind']
        if kind in ('key', 'chord'):
            try:
                for key in self._keys(step):
                    self._check(step, cancel_event)
                    self.owned.append(('key', key))
                    self.backend.inject_key(key, True)
            finally:
                self.release_owned_inputs()
        elif kind == 'text':
            # Bound each native transaction so cancellation/focus can interrupt a long literal.
            for start in range(0, len(step['text']), 32):
                self._check(step, cancel_event)
                self.backend.inject_text(step['text'][start:start + 32])
        elif kind in ('move', 'click'):
            point = self._point(step)
            self._check(step, cancel_event)
            self.backend.move(*point)
            if kind == 'click':
                try:
                    self._check(step, cancel_event)
                    self.owned.append(('button', step['button']))
                    self.backend.inject_mouse_button(step['button'], True)
                finally:
                    self.release_owned_inputs()
        elif kind == 'open_app':
            identity = self.backend.resolve_app(self._binding(step['binding'], 'app'))
            if not identity:
                raise RunAbort('unsupported_context')
            self._check(step, cancel_event)
            self.backend.open_app(identity)
        elif kind == 'open_file':
            path = safe_file(self._binding(step['binding'], 'file'), self.backend.local_file)
            self._check(step, cancel_event)
            self.backend.open_file(path)
        elif kind == 'open_url':
            url = safe_url(step['url'])
            self._check(step, cancel_event)
            self.backend.open_url(url)
        elif kind == 'beamer':
            self.backend.beamer(step['action'])
        else:
            raise RunAbort('unsupported_context')

    def evaluate(self, condition):
        self._session()
        kind = condition['kind']
        if kind == 'machine':
            return self.machine_id == self._binding(condition['is'], 'machine')
        if kind == 'frontmost_app':
            expected = self.backend.resolve_app(self._binding(condition['is'], 'app'))
            actual = self.backend.frontmost()
            return None if not expected or not actual else expected == actual
        if kind == 'local_time':
            now = self.local_now()
            minute = now.hour * 60 + now.minute
            if condition['spans_midnight']:
                return minute >= condition['is'] or minute < condition['end']
            return condition['is'] <= minute < condition['end']
        return None

    def wait_for(self, condition, timeout_ms, cancel_event):
        changed = threading.Event()
        end = time.monotonic() + timeout_ms / 1000
        unsubscribe = self.backend.subscribe(changed.set)
        if unsubscribe is None:
            return None
        # Event has no multi-wait API; one bounded cancellation waiter wakes the native subscription.
        def cancelled():
            if cancel_event.wait(timeout_ms / 1000):
                changed.set()
        threading.Thread(target=cancelled, name='Beam-wait-cancel', daemon=True).start()
        try:
            while not cancel_event.is_set():
                changed.clear()
                value = self.evaluate(condition)
                if value is not False:
                    return value
                remaining = end - time.monotonic()
                if remaining <= 0:
                    return False
                if condition['kind'] == 'local_time':
                    now = self.local_now()
                    remaining = min(remaining, 60 - now.second - now.microsecond / 1000000)
                changed.wait(remaining)
            raise RunAbort('cancelled')
        finally:
            unsubscribe()

    def release_owned_inputs(self):
        failed = False
        while self.owned:
            kind, name = self.owned.pop()
            try:
                physical = getattr(self.backend, 'physically_held', None)
                if physical is not None and physical(kind, name):
                    forget = getattr(self.backend, 'forget_owned', None)
                    if forget is not None: forget(kind, name)
                    continue
                if kind == 'key': self.backend.inject_key(name, False)
                else: self.backend.inject_mouse_button(name, False)
            except Exception:
                failed = True
        if failed:
            raise RunAbort('indeterminate')
