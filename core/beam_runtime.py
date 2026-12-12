"""One cancellable worker per destination. Transport calls only admit work."""

import threading
import uuid
import time
from contextlib import contextmanager
from dataclasses import replace

from . import beam
from .beam_native import NativeAdapter
from .beam_runner import RunAbort, RunResult
from .beam_consent import JournalledRunner
from .beam_execution import BeamExecutionJournal, ExecutionStoreError
from .beam_store import StoreError, _has_risky_confirmation


class BeamRuntime:
    def __init__(self, store, backend_factory, *, local_context=lambda: True, confirmation=None, journal=None):
        self.store = store
        self.backend_factory = backend_factory
        self.local_context = local_context
        self._lock = threading.RLock()
        self._active = None
        self._closed = False
        self._hardware_held = set()
        self._intervention_epoch = 0
        self._authority_reviews = 0
        self._physical_serial = 0
        self._last_physical_release = None
        self.confirmation = confirmation
        self.journal = journal or BeamExecutionJournal(store.path.with_suffix('.execution.sqlite'), store.owner_id)
        self._owns_journal = journal is None
        self.local_set_id = None

    @property
    def input_fenced(self):
        with self._lock:
            return self._authority_reviews > 0 or bool(self.confirmation and self.confirmation.pending)

    @contextmanager
    def authority_review(self):
        with self._lock:
            self._authority_reviews += 1
            self.stop_all()
        try:
            backend = self.backend_factory()
            if backend.session_ready() is not True or backend.injected_inputs():
                raise RunAbort('unsupported_context')
            yield
        finally:
            with self._lock:
                self._authority_reviews -= 1

    def audit_snapshot(self):
        return self.journal.audit_snapshot()

    def physical_serial(self):
        with self._lock:
            return self._physical_serial

    def local_approval(self, after):
        with self._lock:
            released = self._last_physical_release
            if (released is None or released[0] <= after or time.monotonic() - released[1] > 1
                    or self._hardware_held):
                return False
            self._last_physical_release = None
            return True

    def capture_epoch(self):
        with self._lock:
            return self._intervention_epoch

    def _fresh(self, record, revision, context, peer=None):
        if not context():
            return False
        current, collection_revision = self.store.run_snapshot(record['set_id'], record['action_id'])
        if (current is None or not current['enabled'] or not current['reviewed']
                or collection_revision != revision
                or current['revision'] != record['revision'] or current['content_hash'] != record['content_hash']):
            return False
        return peer is None or self.store.authorise_run(peer, record['set_id'], record['action_id'], record['content_hash'])

    def _start(self, record, context, complete, *, anchor=None, peer=None, run_id=None,
               collection_revision=None, route_generation=0, require_confirmation=False):
        revision = self.store.collection_revision if collection_revision is None else collection_revision
        run_id = run_id or str(uuid.uuid4())
        journal_peer = peer or self.store.owner_id
        metadata = dict(set_id=record['set_id'], action_id=record['action_id'],
            content_hash=record['content_hash'], revision=record['revision'],
            collection_revision=revision, route_generation=route_generation, target_ids=[self.store.owner_id])
        with self._lock:
            if self._closed:
                return 'unsupported_context'
            try:
                status = self.journal.reserve_run(journal_peer, run_id, metadata)
                if status != 'reserved': return status
                if self._active is not None or self.input_fenced:
                    return self.journal.finish_run(journal_peer, run_id, 'busy')
            except ExecutionStoreError:
                return 'unsupported_context'
            cancel = threading.Event()
            def work():
                result = RunResult('indeterminate')
                try:
                    adapter = NativeAdapter(self.backend_factory(), record['bindings'], self.store.owner_id,
                        current=lambda: self._fresh(record, revision, context, peer), anchor=anchor)
                    adapter.preflight(record['action'])
                    if require_confirmation:
                        if adapter.backend.injected_inputs():
                            raise RunAbort('unsupported_context')
                        status = self.confirmation.wait(dict(record, source_id=journal_peer), cancel,
                            lambda: self._fresh(record, revision, context, peer))
                        if status != 'success': raise RunAbort(status)
                        adapter.preflight(record['action'])
                    result = JournalledRunner(adapter, self.journal, journal_peer, run_id).run(
                        record['action'], cancel_event=cancel)
                except RunAbort as error:
                    result = RunResult(error.status)
                except (ValueError, OSError, StoreError):
                    result = RunResult('unsupported_context')
                except Exception:
                    result = RunResult('indeterminate')
                finally:
                    try:
                        status = self.journal.finish_run(journal_peer, run_id, result.status)
                        if status != result.status: result = replace(result, status=status)
                    except ExecutionStoreError:
                        result = RunResult('indeterminate')
                    cancel.set()
                    with self._lock:
                        self._active = None
                        if self._closed and self._owns_journal: self.journal.close()
                if complete is not None:
                    complete(result)
            thread = threading.Thread(target=work, name='Beam-flow', daemon=True)
            self._active = (cancel, thread, peer, run_id)
            thread.start()
            return 'accepted'

    def invoke_local(self, set_id, action_id, *, complete=None, context=None, anchor=None, expected_review=None):
        try:
            record, revision = self.store.run_snapshot(set_id, action_id)
            if record is None:
                return 'stale_action' if expected_review is not None else 'not_found'
            if expected_review is not None:
                keys = {'set_id', 'action_id', 'revision', 'content_hash', 'collection_revision'}
                actual = {key: record[key] for key in keys - {'collection_revision'}}
                actual['collection_revision'] = revision
                if (type(expected_review) is not dict or set(expected_review) != keys
                        or any(type(expected_review[key]) is not type(actual[key])
                               or expected_review[key] != actual[key] for key in keys)):
                    return 'stale_action'
            if not record['enabled'] or not record['reviewed']:
                return 'permission_denied'
            return self._start(record, context or self.local_context, complete, anchor=anchor,
                               collection_revision=revision)
        except (ValueError, OSError, StoreError):
            return 'unsupported_context'

    def invoke_remote(self, peer_id, record, data, context, complete):
        if context is None or context() is not True:
            return 'unsupported_context'
        needs_confirmation = _has_risky_confirmation(record['action'])
        if needs_confirmation and self.confirmation is None:
            return 'confirmation_required'
        return self._start(record, context, complete, peer=peer_id, run_id=data.get('run_id'),
                           collection_revision=data.get('collection_revision'),
                           route_generation=data.get('route_generation', 0),
                           require_confirmation=needs_confirmation)

    def dispatch_capture(self, result, current_context, *, complete=None, send_remote=None):
        if result.event.value != 'recognised' or result.context is None:
            return 'unsupported_context'
        frozen = result.context
        def same_context():
            current = current_context()
            return (type(result.intervention_epoch) is int
                    and result.intervention_epoch == self.capture_epoch()
                    and current is not None and (
                current.source_id, current.destination_id, current.route_generation, current.menu_revision
            ) == (frozen.source_id, frozen.destination_id, frozen.route_generation, frozen.menu_revision))
        if not same_context():
            return 'unsupported_context'
        if frozen.destination_id != self.store.owner_id:
            return send_remote(result) if send_remote is not None else 'unsupported_context'
        snapshot = self.store.owner_snapshot()
        if snapshot['collection_revision'] != frozen.menu_revision:
            return 'stale_action'
        rows = [row for row in snapshot['actions'] if row['shape'] == result.shape
                and row['enabled'] and row['reviewed']
                and (self.local_set_id is None or row['set_id'] == self.local_set_id)]
        if len(rows) != 1:
            return 'not_found'
        row = rows[0]
        expected_review = {key: row[key] for key in ('set_id', 'action_id', 'revision', 'content_hash')}
        expected_review['collection_revision'] = snapshot['collection_revision']
        return self.invoke_local(row['set_id'], row['action_id'], complete=complete,
                                 context=same_context, anchor=frozen.anchor, expected_review=expected_review)

    def remote_request(self, result, menu, *, capability=None):
        from . import beam_wire as wire
        context = result.context
        rows = [row for row in (menu or {}).get('entries', [])
                if row['shape'] == result.shape and row['available']
                and (not row['requires_flows'] or capability == wire.FLOW_CAPABILITY)]
        if len(rows) != 1 or menu['collection_revision'] != context.menu_revision:
            return None
        row = rows[0]
        return wire.message('beam_invoke', dict(owner_id=context.destination_id,
            request_id=str(uuid.uuid4()), set_id=menu['set_id'], action_id=row['action_id'],
            revision=row['revision'], collection_revision=menu['collection_revision'],
            content_hash=row['content_hash'], run_id=str(uuid.uuid4()), route_generation=context.route_generation))

    def cancel_source(self, peer, run_id=None):
        with self._lock:
            if (self._active is None or self._active[2] != peer
                    or run_id is not None and self._active[3] != run_id):
                return False
            self._active[0].set()
            if self.confirmation: self.confirmation.cancel()
            try: self.journal.cancel_run(peer, self._active[3])
            except ExecutionStoreError: pass
            return True

    def stop_all(self):
        with self._lock:
            self._intervention_epoch += 1
            if self._active is None:
                return False
            self._active[0].set()
            if self.confirmation: self.confirmation.cancel()
            try: self.journal.cancel_run(self._active[2] or self.store.owner_id, self._active[3])
            except ExecutionStoreError: pass
            return True

    def hardware_held(self):
        with self._lock:
            return frozenset(self._hardware_held)

    def physical_input(self, kind=None, name=None, down=None):
        if kind in ('key', 'button') and name is not None and type(down) is bool:
            with self._lock:
                token = kind, name
                if down: self._hardware_held.add(token)
                else: self._hardware_held.discard(token)
                self._physical_serial += 1
                if not down and ((kind == 'button' and name == 'left')
                        or (kind == 'key' and name in ('space', 'return', 'enter'))):
                    self._last_physical_release = self._physical_serial, time.monotonic()
        if self.input_fenced:
            if kind == 'key' and name in ('escape', 'esc') and down is True:
                return self.stop_all()
            return False
        return self.stop_all()

    def close(self):
        with self._lock:
            self._closed = True
            active = self._active
            if active is not None:
                active[0].set()
                if self.confirmation: self.confirmation.cancel()
        if active is not None and active[1] is not threading.current_thread():
            active[1].join(.3)
        with self._lock:
            if self._active is None and self._owns_journal: self.journal.close()
