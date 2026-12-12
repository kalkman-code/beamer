"""Destination Beam transport service. No native runner or input authority."""

import threading
import copy
import time

from . import beam_wire as wire
from . import beam
from .beam_store import StoreError


class BeamClient:
    """Session-local owner cache. Pending work is bounded and never retried on reconnect."""
    def __init__(self, owner_id, clock=time.monotonic, *, capability=wire.CAPABILITY):
        self.owner_id = owner_id
        self.capability = capability
        self._clock = clock
        self._lock = threading.RLock()
        self._pending = {}
        self._menu = None
        self._revision = 0

    @property
    def menu(self):
        with self._lock:
            return copy.deepcopy(self._menu)

    def invalidate(self):
        with self._lock:
            self._pending.clear()
            self._menu = None

    @staticmethod
    def _lifetime(message):
        return 65 if message['type'] == 'beam_invoke' else 30

    def pending(self, message):
        with self._lock:
            item = self._pending.get(message['data']['request_id'])
            return item is not None and self._clock() - item[0] < self._lifetime(item[1]) and item[1] is message

    def prepare(self, message):
        if self.capability not in (wire.CAPABILITY, wire.FLOW_CAPABILITY):
            return None
        clean = wire.read(message, direction='to_owner', owner_id=self.owner_id)
        if clean is None:
            return None
        with self._lock:
            now = self._clock()
            self._pending = {key: item for key, item in self._pending.items()
                             if now - item[0] < self._lifetime(item[1])}
            request_id = clean['data']['request_id']
            if request_id in self._pending or len(self._pending) >= 64:
                return None
            if clean['type'] == 'beam_cancel':
                self._pending = {key: item for key, item in self._pending.items()
                    if not (item[1]['type'] == 'beam_invoke'
                            and item[1]['data']['run_id'] == clean['data']['run_id'])}
            if clean['type'] == 'beam_invoke':
                data, menu = clean['data'], self._menu
                row = None if menu is None else next((row for row in menu['entries'] if row['action_id'] == data['action_id']), None)
                if (row is None or not row['available']
                        or row['requires_flows'] and self.capability != wire.FLOW_CAPABILITY
                        or menu['collection_revision'] != self._revision
                        or data['set_id'] != menu['set_id'] or data['collection_revision'] != menu['collection_revision']
                        or data['revision'] != row['revision'] or data['content_hash'] != row['content_hash']):
                    return None
            self._pending[request_id] = (now, clean)
            return clean

    def receive(self, message):
        clean = wire.read(message, direction='from_owner', owner_id=self.owner_id)
        if clean is None:
            return None
        data, kind = clean['data'], clean['type']
        with self._lock:
            if kind == 'beam_changed':
                self._revision = max(self._revision, data['collection_revision'])
                self.invalidate()
                return clean
            pending = self._pending.get(data['request_id'])
            if pending is None or self._clock() - pending[0] >= self._lifetime(pending[1]):
                return None
            request = pending[1]
            expected = {'beam_menu_get': 'beam_menu', 'beam_edit_get': 'beam_edit',
                        'beam_put': 'beam_result', 'beam_delete': 'beam_result',
                        'beam_invoke': 'beam_invoke_result', 'beam_cancel': 'beam_invoke_result'}[request['type']]
            if kind != expected:
                return None
            original = request['data']
            for key in ('set_id', 'action_id', 'operation_id', 'run_id'):
                if key in data and key in original and original[key] is not None and data[key] != original[key]:
                    return None
            del self._pending[data['request_id']]
            revision = data.get('collection_revision', self._revision)
            if revision < self._revision:
                return None
            if revision > self._revision:
                self._menu = None
                self._pending.clear()
            self._revision = revision
            if kind == 'beam_menu':
                self._menu = (copy.deepcopy(data) if data['next_offset'] is None
                              and original.get('offset', 0) == 0 else None)
            elif kind == 'beam_result' or (kind == 'beam_invoke_result' and data['status'] != 'success'):
                self._menu = None
            return clean


class BeamEndpoint:
    def __init__(self, store, runtime=None):
        self.store = store
        self.owner_id = store.owner_id
        self.runtime = runtime
        self._lock = threading.RLock()
        self._listeners = set()
        self._notification = threading.local()
        store.on_change = self.changed

    def watch(self, callback):
        with self._lock:
            self._listeners.add(callback)

    def unwatch(self, callback):
        with self._lock:
            self._listeners.discard(callback)

    def changed(self):
        if self.runtime is not None:
            self.runtime.stop_all()
        if getattr(self._notification, 'deferred', False):
            return
        with self._lock:
            listeners = tuple(self._listeners)
        for callback in listeners:
            callback()

    def response_current(self, peer_id, message):
        """Recheck private projections at the writer boundary after time in a queue."""
        kind, data = message['type'], message['data']
        if kind == 'beam_menu':
            snapshot = self.store.menu_snapshot(peer_id, data['set_id'])
            return snapshot is not None and snapshot['collection_revision'] == data['collection_revision']
        if kind == 'beam_edit':
            record = self.store.edit_action(peer_id, data['set_id'], data['action_id'])
            return record is not None and record['collection_revision'] == data['collection_revision']
        return True

    def receive(self, peer_id, message, *, capability, allow_drive=False, context=None, respond=None):
        message = wire.read(message, direction='to_owner', owner_id=self.owner_id)
        if message is None or capability not in (wire.CAPABILITY, wire.FLOW_CAPABILITY):
            return None
        try:
            # The transport queues the mutation receipt before publishing its invalidation.
            self._notification.deferred = message['type'] in ('beam_put', 'beam_delete')
            return self._receive(peer_id, message, capability, allow_drive, context, respond)
        except StoreError:
            # Storage/capacity failures must not leak paths, bodies or partial receipts.
            return None
        finally:
            self._notification.deferred = False

    def _receive(self, peer_id, message, capability, allow_drive, context=None, respond=None):
        kind, data = message['type'], message['data']
        common = dict(owner_id=self.owner_id, request_id=data['request_id'])
        if kind == 'beam_menu_get':
            snapshot = self.store.menu_snapshot(peer_id, data['set_id'])
            if snapshot is None or ('collection_revision' in data and
                                    data['collection_revision'] != snapshot['collection_revision']):
                return None
            # The library is bounded to 64 live actions and 64 tombstones; a single page fits.
            if data.get('offset', 0) != 0:
                return None
            deleted = [dict(action_id=item['action_id'], revision=item['revision']) for item in snapshot['deleted']]
            return wire.message('beam_menu', dict(common, **{**snapshot, 'deleted': deleted}, next_offset=None))
        if kind == 'beam_edit_get':
            record = self.store.edit_action(peer_id, data['set_id'], data['action_id'])
            return None if record is None else wire.message('beam_edit', dict(common, **record))
        if kind in ('beam_put', 'beam_delete'):
            if not self.store.can_edit(peer_id, data['set_id']):
                return wire.message('beam_result', dict(common, operation_id=data['operation_id'],
                    status='permission_denied', collection_revision=self.store.collection_revision))
            if kind == 'beam_put':
                body = {key: data[key] for key in ('set_id', 'action_id', 'base_revision',
                                                  'base_collection_revision', 'shape', 'action')}
                result = self.store.remote_put(peer_id, data['operation_id'], body)
            else:
                result = self.store.remote_delete(peer_id, data['operation_id'], data['set_id'], data['action_id'],
                                                  base_revision=data['base_revision'],
                                                  base_collection_revision=data['base_collection_revision'])
            status = result.get('wire_status', result['status'])
            return wire.message('beam_result', dict(common, operation_id=data['operation_id'], status=status,
                                collection_revision=result.get('collection_revision', self.store.collection_revision)))
        if kind in ('beam_invoke', 'beam_cancel'):
            status = 'permission_denied'
            if kind == 'beam_cancel' and self.runtime is not None:
                status = 'cancelled' if self.runtime.cancel_source(peer_id, data['run_id']) else 'not_found'
            if kind == 'beam_invoke' and self.store.authorise_run(peer_id, data['set_id'], data['action_id'], data['content_hash']):
                record = self.store.get_action(data['set_id'], data['action_id'])
                if data['revision'] != record['revision'] or data['collection_revision'] != self.store.collection_revision:
                    status = 'stale_action'
                else:
                    status = 'unsupported_context'
                    if (self.runtime is not None and allow_drive and callable(context) and callable(respond)
                            and (not beam.needs_flows(record['action']) or capability == wire.FLOW_CAPABILITY)):
                        def completed(result):
                            respond(wire.message('beam_invoke_result', dict(common,
                                run_id=data['run_id'], status=result.status)))
                        status = self.runtime.invoke_remote(peer_id, record, data, context, completed)
                        if status == 'accepted':
                            return None
            return wire.message('beam_invoke_result', dict(common, run_id=data['run_id'], status=status))
        return None
