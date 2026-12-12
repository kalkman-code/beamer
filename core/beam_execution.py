"""Durable receiver execution reservations, independent of expiring audit history.

Only the return value ``reserved`` authorises a new run/step. Reserve a run before
asking for consent, and reserve each leaf before its first side effect. Complete a
step only when its native outcome is known; finish before sending the final receipt.
Cancellation records intent; the caller must also wake its worker/cancel native work.
An effect already dispatched cannot be undone by this store.

One live instance owns the file. Closing/crashing with unfinished work makes that
work indeterminate on the next open. There is no resume, retry, receipt eviction or
reset API. At 4,096 receipts, new runs fail closed until a future protocol can safely
retire an execution epoch. The lease sidecar also durably marks initialisation;
a missing database is refused once that marker exists. Deleting both the database
and its marker destroys local replay protection and is outside this contract.
Audit expiry never deletes receipts.
"""

import copy
import datetime
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import beam

try:
    import fcntl
except ImportError:
    fcntl = None
    import msvcrt

MAX_RECEIPTS = 4096
MAX_AUDIT_RUNS = 200
AUDIT_SECONDS = 7 * 24 * 60 * 60
MAX_DATABASE_BYTES = 16 * 1024 * 1024
_METADATA = frozenset(('set_id', 'action_id', 'content_hash', 'revision',
                       'collection_revision', 'route_generation', 'target_ids'))
_KINDS = frozenset(('key', 'chord', 'text', 'move', 'click', 'open_app', 'open_file',
                    'open_url', 'beamer', 'switch_machine', 'wait', 'if', 'server'))
_FINAL = frozenset(('permission_denied', 'not_found', 'stale_action',
                    'unsupported_context', 'busy', 'cancelled', 'indeterminate',
                    'success', 'failure', 'confirmation_required'))
_STEP_RESULTS = frozenset(('success', 'failure', 'permission_denied', 'cancelled',
                          'unsupported_context', 'stale_action', 'indeterminate'))
_FATAL_STEP = _STEP_RESULTS - {'success', 'failure'}


class ExecutionStoreError(ValueError):
    """Safe failure; never contains database paths or caller payloads."""


def _invalid():
    raise ExecutionStoreError('Invalid Beam execution metadata')


def _metadata(value):
    try:
        if type(value) is not dict or set(value) != _METADATA:
            _invalid()
        beam.identifier(value['set_id']); beam.identifier(value['action_id'])
        if type(value['content_hash']) is not str or re.fullmatch('[a-f0-9]{64}', value['content_hash']) is None:
            _invalid()
        beam.integer(value['revision']); beam.integer(value['collection_revision'])
        beam.integer(value['route_generation'], 0)
        targets = value['target_ids']
        if type(targets) is not list or not 1 <= len(targets) <= 32 or len(set(targets)) != len(targets):
            _invalid()
        for target in targets: beam.machine(target)
        return beam.canonical(value).decode('utf-8')
    except (ValueError, TypeError, KeyError):
        _invalid()


def _identity(peer_id, run_id):
    try:
        beam.machine(peer_id); beam.identifier(run_id)
    except (ValueError, TypeError):
        _invalid()


def _decode(value):
    try:
        if type(value) is not str: _invalid()
        return beam.parse_json(value.encode('utf-8'))
    except (ValueError, TypeError, UnicodeError):
        _invalid()


def _summary(value, peer_id, run_id):
    value = _decode(value)
    if type(value) is not dict or set(value) != _METADATA | {
            'source_id', 'run_id', 'local_timestamp', 'timezone', 'status', 'steps'}:
        _invalid()
    _identity(peer_id, run_id)
    _metadata({key: value[key] for key in _METADATA})
    if value['source_id'] != peer_id or value['run_id'] != run_id:
        _invalid()
    try:
        datetime.datetime.strptime(value['local_timestamp'], '%d-%m-%Y %H:%M:%S%z')
    except (ValueError, TypeError):
        _invalid()
    if (type(value['timezone']) is not str or re.fullmatch('[A-Za-z0-9_+:-]{1,32}', value['timezone']) is None
            or type(value['status']) is not str or value['status'] not in _FINAL | {'pending'}
            or type(value['steps']) is not list or len(value['steps']) > 32):
        _invalid()
    previous = -1
    for step in value['steps']:
        if (type(step) is not dict or set(step) != {'index', 'kind', 'status'}
                or type(step['index']) is not int or not previous < step['index'] < 32
                or type(step['kind']) is not str or step['kind'] not in _KINDS
                or type(step['status']) is not str or step['status'] not in _STEP_RESULTS):
            _invalid()
        previous = step['index']
    return value


class BeamExecutionJournal:
    def __init__(self, path, owner_id, *, clock=time.time):
        try:
            beam.machine(owner_id)
        except ValueError:
            _invalid()
        self.path = Path(path)
        self.owner_id = owner_id
        self._clock = clock
        self._lock = threading.RLock()
        self._database = None
        self._lease = None
        self._closed = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._lease = open(self.path.with_name(self.path.name + '.lock'), 'a+b')
            if fcntl is not None:
                fcntl.flock(self._lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                self._lease.seek(0, os.SEEK_END)
                if not self._lease.tell():
                    self._lease.write(b'\0'); self._lease.flush()
                self._lease.seek(0)
                msvcrt.locking(self._lease.fileno(), msvcrt.LK_NBLCK, 1)
            self._lease.seek(0)
            saved_marker = self._lease.read(128)
            marker = b'\0BEAM-EXECUTION-1:' + owner_id.encode('ascii') + b'\n'
            if saved_marker not in (b'', b'\0', marker):
                _invalid()
            if self.path.is_symlink() or (self.path.exists() and self.path.stat().st_size > MAX_DATABASE_BYTES):
                _invalid()
            fresh = not self.path.exists()
            if fresh and saved_marker == marker:
                raise ExecutionStoreError('Beam execution database is missing')
            descriptor = os.open(self.path, os.O_RDWR | (os.O_CREAT | os.O_EXCL if fresh else 0), 0o600)
            os.close(descriptor)
            self._database = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
            self._database.row_factory = sqlite3.Row
            self._database.execute('PRAGMA trusted_schema=OFF')
            self._database.execute('PRAGMA journal_mode=DELETE')
            self._database.execute('PRAGMA synchronous=EXTRA')
            page_size = self._database.execute('PRAGMA page_size').fetchone()[0]
            self._database.execute('PRAGMA max_page_count=' + str(MAX_DATABASE_BYTES // page_size))
            with self._transaction() as db:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if tables != (set() if fresh else {'identity', 'receipts', 'audit'}):
                    _invalid()
                db.execute('CREATE TABLE IF NOT EXISTS identity (version INTEGER, owner TEXT)')
                row = db.execute('SELECT version, owner FROM identity').fetchall()
                if not row and fresh:
                    db.execute('INSERT INTO identity VALUES (1, ?)', (owner_id,))
                elif len(row) != 1 or tuple(row[0]) != (1, owner_id):
                    _invalid()
                db.execute('CREATE TABLE IF NOT EXISTS receipts ('
                    'peer TEXT, run TEXT, metadata TEXT, status TEXT, cancelled INTEGER, '
                    'step_index INTEGER, step_kind TEXT, step_status TEXT, PRIMARY KEY(peer, run))')
                db.execute('CREATE TABLE IF NOT EXISTS audit ('
                    'peer TEXT, run TEXT, started REAL, summary TEXT, PRIMARY KEY(peer, run))')
                self._validate_saved(db)
                rows = db.execute("SELECT peer, run FROM receipts WHERE status='pending'").fetchall()
                for row in rows:
                    db.execute("UPDATE receipts SET status='indeterminate' WHERE peer=? AND run=?", tuple(row))
                    self._audit_update(db, *row, status='indeterminate')
                self._prune(db)
            if saved_marker != marker:
                self._lease.write(marker[len(saved_marker):])
                self._lease.flush()
                os.fsync(self._lease.fileno())
                if hasattr(os, 'O_DIRECTORY'):
                    directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
        except (OSError, sqlite3.Error, ValueError):
            self.close()
            raise ExecutionStoreError('Beam execution storage unavailable') from None

    def _commit(self):
        self._database.execute('COMMIT')

    def _validate_saved(self, db):
        if db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0] > MAX_RECEIPTS:
            _invalid()
        for row in db.execute('SELECT * FROM receipts'):
            _identity(row['peer'], row['run'])
            if _metadata(_decode(row['metadata'])) != row['metadata']:
                _invalid()
            if (row['status'] not in _FINAL | {'pending'} or row['cancelled'] not in (0, 1)
                    or type(row['step_index']) is not int or not -1 <= row['step_index'] < 32):
                _invalid()
            if row['step_index'] == -1:
                if row['step_kind'] is not None or row['step_status'] is not None: _invalid()
            elif row['step_kind'] not in _KINDS or row['step_status'] not in _STEP_RESULTS | {'pending'}:
                _invalid()
        for row in db.execute('SELECT * FROM audit'):
            summary = _summary(row['summary'], row['peer'], row['run'])
            receipt = self._row(db, row['peer'], row['run'])
            if _metadata({key: summary[key] for key in _METADATA}) != receipt['metadata']:
                _invalid()

    @contextmanager
    def _transaction(self):
        with self._lock:
            if self._closed or self._database is None:
                raise ExecutionStoreError('Beam execution storage unavailable')
            try:
                self._database.execute('BEGIN IMMEDIATE')
                yield self._database
                self._commit()
            except BaseException as error:
                if self._database.in_transaction:
                    self._database.execute('ROLLBACK')
                if isinstance(error, (OSError, sqlite3.Error)):
                    raise ExecutionStoreError('Beam execution storage unavailable') from None
                raise

    def _prune(self, db):
        db.execute('DELETE FROM audit WHERE started<=?', (self._clock() - AUDIT_SECONDS,))
        db.execute('DELETE FROM audit WHERE rowid NOT IN '
                   '(SELECT rowid FROM audit ORDER BY started DESC, rowid DESC LIMIT ?)', (MAX_AUDIT_RUNS,))

    def _row(self, db, peer_id, run_id):
        row = db.execute('SELECT * FROM receipts WHERE peer=? AND run=?', (peer_id, run_id)).fetchone()
        if row is None:
            raise ExecutionStoreError('Beam execution reservation not found')
        return row

    def _audit_update(self, db, peer_id, run_id, *, status=None, step=None):
        row = db.execute('SELECT summary FROM audit WHERE peer=? AND run=?', (peer_id, run_id)).fetchone()
        if row is None:
            return
        summary = _summary(row['summary'], peer_id, run_id)
        if status is not None:
            summary['status'] = status
        if step is not None:
            steps = summary['steps']
            if steps and steps[-1]['index'] == step['index']:
                steps[-1] = step
            else:
                steps.append(step)
        db.execute('UPDATE audit SET summary=? WHERE peer=? AND run=?',
                   (beam.canonical(summary).decode('utf-8'), peer_id, run_id))

    def reserve_run(self, peer_id, run_id, metadata):
        _identity(peer_id, run_id)
        encoded = _metadata(metadata)
        with self._transaction() as db:
            self._prune(db)
            previous = db.execute('SELECT metadata, status FROM receipts WHERE peer=? AND run=?',
                                  (peer_id, run_id)).fetchone()
            if previous is not None:
                if previous['metadata'] != encoded:
                    return 'permission_denied'
                return 'busy' if previous['status'] == 'pending' else previous['status']
            if db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0] >= MAX_RECEIPTS:
                raise ExecutionStoreError('Beam execution receipt capacity reached')
            db.execute('INSERT INTO receipts VALUES (?, ?, ?, ?, 0, -1, NULL, NULL)',
                       (peer_id, run_id, encoded, 'pending'))
            now = self._clock()
            local = datetime.datetime.fromtimestamp(now).astimezone()
            offset = local.strftime('%z')
            summary = dict(json.loads(encoded), source_id=peer_id, run_id=run_id,
                           local_timestamp=local.strftime('%d-%m-%Y %H:%M:%S%z'),
                           timezone='UTC' + offset[:3] + ':' + offset[3:], status='pending', steps=[])
            db.execute('INSERT INTO audit VALUES (?, ?, ?, ?)',
                       (peer_id, run_id, now, beam.canonical(summary).decode('utf-8')))
            self._prune(db)
        return 'reserved'

    def reserve_step(self, peer_id, run_id, index, kind):
        _identity(peer_id, run_id)
        if type(index) is not int or not 0 <= index < 32 or type(kind) is not str or kind not in _KINDS:
            _invalid()
        with self._transaction() as db:
            row = self._row(db, peer_id, run_id)
            if row['status'] != 'pending': return row['status']
            if row['step_status'] in _FATAL_STEP: return row['step_status']
            if row['cancelled']: return 'cancelled'
            if index <= row['step_index']:
                return (row['step_status'] if index == row['step_index'] and kind == row['step_kind']
                        and row['step_status'] != 'pending' else 'indeterminate')
            if row['step_status'] == 'pending': return 'indeterminate'
            db.execute('UPDATE receipts SET step_index=?, step_kind=?, step_status=? WHERE peer=? AND run=?',
                       (index, kind, 'pending', peer_id, run_id))
            self._audit_update(db, peer_id, run_id, step={'index': index, 'kind': kind, 'status': 'indeterminate'})
        return 'reserved'

    def complete_step(self, peer_id, run_id, index, status):
        _identity(peer_id, run_id)
        if type(index) is not int or type(status) is not str or status not in _STEP_RESULTS:
            _invalid()
        with self._transaction() as db:
            row = self._row(db, peer_id, run_id)
            if row['status'] != 'pending': return row['status']
            if row['step_index'] != index or row['step_status'] != 'pending':
                raise ExecutionStoreError('Beam execution step is not reserved')
            db.execute('UPDATE receipts SET step_status=? WHERE peer=? AND run=?', (status, peer_id, run_id))
            terminal = status if status in _FATAL_STEP else None
            if terminal is not None:
                db.execute('UPDATE receipts SET status=? WHERE peer=? AND run=?', (terminal, peer_id, run_id))
            self._audit_update(db, peer_id, run_id, status=terminal,
                               step={'index': index, 'kind': row['step_kind'], 'status': status})
        return status

    def finish_run(self, peer_id, run_id, status):
        _identity(peer_id, run_id)
        if type(status) is not str or status not in _FINAL:
            _invalid()
        with self._transaction() as db:
            row = self._row(db, peer_id, run_id)
            if row['status'] != 'pending': return row['status']
            if row['step_status'] in _FATAL_STEP:
                status = row['step_status']
            elif row['step_status'] == 'pending':
                status = 'indeterminate'
            elif row['cancelled'] and status != 'indeterminate':
                status = 'cancelled'
            db.execute('UPDATE receipts SET status=? WHERE peer=? AND run=?', (status, peer_id, run_id))
            self._audit_update(db, peer_id, run_id, status=status)
            self._prune(db)
        return status

    def cancel_run(self, peer_id, run_id):
        _identity(peer_id, run_id)
        with self._transaction() as db:
            row = db.execute('SELECT status FROM receipts WHERE peer=? AND run=?', (peer_id, run_id)).fetchone()
            if row is None or row['status'] != 'pending': return False
            db.execute('UPDATE receipts SET cancelled=1 WHERE peer=? AND run=?', (peer_id, run_id))
        return True

    def audit_snapshot(self):
        with self._transaction() as db:
            self._prune(db)
            return [copy.deepcopy(_summary(row['summary'], row['peer'], row['run'])) for row in
                    db.execute('SELECT * FROM audit ORDER BY started DESC, rowid DESC')]

    def close(self):
        with self._lock:
            self._closed = True
            if self._database is not None:
                self._database.close()
                self._database = None
            if self._lease is not None:
                self._lease.close()
                self._lease = None
