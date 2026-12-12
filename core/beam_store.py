"""Durable owner-scoped Beam mappings. No transport, GUI or execution adapters."""

import copy
import hashlib
import os
import re
import tempfile
import threading
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import beam
from .beam_wire import MUTATION_STATUSES

try:
    import fcntl
except ImportError:
    fcntl = None
    import msvcrt

MAX_SETS = 64
MAX_ACTIONS = 64
MAX_PEERS = 64
MAX_DRAFTS = 64
MAX_TOMBSTONES = 64
MAX_RECEIPTS = 256
MAX_STORE_BYTES = 4 * 1024 * 1024
_BINDING_KINDS = frozenset(('app', 'file', 'machine', 'display'))
_BINDING_KEYS = frozenset(('kind', 'identity', 'label'))
_DANGEROUS_IDENTITIES = frozenset((
    'terminal', 'iterm', 'iterm2', 'powershell', 'pwsh', 'cmd', 'bash', 'zsh',
    'scripteditor', 'scripteditor2', 'script editor', 'script runner', 'automator',
    'shortcuts', 'osascript', 'jxa', 'workflow', 'autohotkey', 'ahk',
    'task scheduler', 'windowsterminal', 'keyboardmaestro', 'raycast',
    'konsole', 'kgx', 'xterm', 'uxterm', 'kitty', 'alacritty', 'wezterm',
    'ghostty', 'fish', 'dash', 'csh', 'tcsh',
    'rundll32', 'regsvr32', 'mshta', 'wscript', 'cscript', 'python', 'pythonw',
    'python3', 'node', 'nodejs', 'perl', 'ruby', 'java', 'javaw', 'lua',
))
_EXECUTABLE_SUFFIXES = frozenset((
    '.app', '.exe', '.com', '.bat', '.cmd', '.ps1', '.psm1', '.sh', '.bash',
    '.zsh', '.py', '.pyw', '.js', '.mjs', '.cjs', '.jar', '.scpt', '.workflow',
    '.hta', '.lnk', '.url', '.desktop', '.command', '.vbs', '.wsf', '.scr', '.msi',
))
_RECEIPT_KEY = re.compile(r'^[A-Za-z0-9_:-]{1,256}$')


class StoreError(ValueError):
    """Invalid or unavailable owner store state."""


class ConcurrentStoreError(StoreError):
    """Another store instance changed the file after this instance loaded it."""


def _fail(reason):
    raise StoreError(reason)


def _check_uuid(value):
    try:
        beam.identifier(value)
    except beam.BeamError as error:
        raise StoreError(str(error)) from None


def _check_machine(value):
    try:
        beam.machine(value)
    except beam.BeamError as error:
        raise StoreError(str(error)) from None


def _check_label(value):
    try:
        return beam.text(value)
    except beam.BeamError as error:
        raise StoreError(str(error)) from None


def _check_bindings(value):
    if type(value) is not dict or len(value) > 32:
        _fail('Invalid local binding map')
    result = {}
    for slot, binding in value.items():
        try:
            beam.slot(slot)
        except beam.BeamError as error:
            raise StoreError(str(error)) from None
        if type(binding) is not dict or set(binding) != _BINDING_KEYS:
            _fail('Invalid local binding record')
        kind, identity, label = binding['kind'], binding['identity'], binding['label']
        if type(kind) is not str or kind not in _BINDING_KINDS:
            _fail('Unsupported local binding kind')
        if type(identity) is not str or not identity or len(identity) > 1024:
            _fail('Invalid local binding identity')
        try:
            identity.encode('utf-8')
        except UnicodeError:
            _fail('Invalid local binding identity')
        if any(unicodedata.category(char).startswith('C') for char in identity):
            _fail('Invalid local binding identity')
        _check_label(label)
        folded = (identity + ' ' + label).casefold()
        tokens = set(re.split(r'[^a-z0-9]+', folded))
        compact = re.sub(r'[^a-z0-9]+', '', folded)
        if tokens & _DANGEROUS_IDENTITIES or any(item in compact for item in (
                'scripteditor', 'scriptrunner', 'commandprompt', 'taskscheduler',
                'keyboardmaestro', 'windowsterminal', 'powershell', 'autohotkey',
                'orgkdekonsole', 'orggnometerminal', 'orggnomeconsole')):
            _fail('Dangerous app or automation binding is unsupported')
        if kind == 'machine':
            _check_machine(identity)
        elif kind == 'app' and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', identity) is None:
            normalised = identity.replace('\\', '/')
            windows_absolute = re.match(r'^[A-Za-z]:/', normalised) is not None
            if (not (normalised.startswith('/') or windows_absolute) or normalised.startswith('//')
                    or normalised.startswith('/?/') or normalised.startswith('/./')
                    or any(part in ('.', '..') for part in normalised.split('/'))
                    or ':' in normalised[(2 if windows_absolute else 0):]):
                _fail('Invalid local executable identity')
        elif kind == 'file':
            normalised = identity.replace('\\', '/')
            windows_absolute = re.match(r'^[A-Za-z]:/', normalised) is not None
            if (normalised.startswith('//') or normalised.startswith('/?/') or normalised.startswith('/./')
                    or (':' in identity and not windows_absolute)
                    or (windows_absolute and ':' in normalised[2:])
                    or not (normalised.startswith('/') or windows_absolute)):
                _fail('Network and URI file bindings are unsupported')
            if any(part == '..' for part in normalised.split('/')):
                _fail('Path traversal is unsupported')
            if Path(normalised).suffix.casefold() in _EXECUTABLE_SUFFIXES:
                _fail('Executable and script bindings are unsupported')
        result[slot] = {'kind': kind, 'identity': identity, 'label': label}
    return copy.deepcopy(result)


def _binding_slots(action):
    found = set()

    def visit(items):
        for step in items:
            for key in ('binding', 'app', 'display', 'machine'):
                if key in step:
                    found.add(step[key])
            if step['kind'] == 'if':
                condition = step['condition']
                if condition['kind'] in ('machine', 'frontmost_app'):
                    found.add(condition['is'])
                visit(step['then'])
                visit(step['else'])
            elif step['kind'] == 'wait' and 'until' in step:
                condition = step['until']
                if condition['kind'] in ('machine', 'frontmost_app'):
                    found.add(condition['is'])

    visit(action['steps'])
    return found


def _binding_requirements(action):
    required = {}

    def add(slot, kind):
        required.setdefault(slot, set()).add(kind)

    def visit(items):
        for step in items:
            if 'app' in step:
                add(step['app'], 'app')
            if 'display' in step:
                add(step['display'], 'display')
            if 'binding' in step:
                add(step['binding'], 'app' if step['kind'] == 'open_app' else 'file')
            if 'machine' in step:
                add(step['machine'], 'machine')
            if step['kind'] == 'wait' and 'until' in step:
                condition = step['until']
                if condition['kind'] == 'machine':
                    add(condition['is'], 'machine')
                elif condition['kind'] == 'frontmost_app':
                    add(condition['is'], 'app')
            if step['kind'] == 'if':
                condition = step['condition']
                if condition['kind'] == 'machine':
                    add(condition['is'], 'machine')
                elif condition['kind'] == 'frontmost_app':
                    add(condition['is'], 'app')
                visit(step['then'])
                visit(step['else'])

    visit(action['steps'])
    return required


def _validate_binding_kinds(action, bindings, *, reject_mixed=False):
    for slot, kinds in _binding_requirements(action).items():
        if reject_mixed and len(kinds) != 1:
            _fail('Action uses one local binding slot for incompatible native objects')
        binding = bindings.get(slot)
        if binding is not None and binding['kind'] not in kinds:
            _fail('Local binding kind does not match the action slot')


def _remote_inputs_bound(action, bindings):
    def visit(items):
        for step in items:
            if step['kind'] in ('key', 'chord', 'text', 'click'):
                slot = step.get('app')
                if slot is None or slot not in bindings or bindings[slot]['kind'] != 'app':
                    return False
            if step['kind'] == 'if' and (not visit(step['then']) or not visit(step['else'])):
                return False
        return True
    return visit(action['steps'])


def _binding_route_supported(action, bindings):
    requirements = _binding_requirements(action)
    if not _binding_slots(action) <= set(bindings):
        return False
    if any(len(kinds) != 1 for kinds in requirements.values()):
        return False
    return all(bindings[slot]['kind'] == next(iter(kinds))
               for slot, kinds in requirements.items())


def _has_risky_confirmation(action):
    risky = {'text', 'open_app', 'open_file', 'open_url', 'click', 'move', 'switch_machine'}
    def visit(items):
        for step in items:
            if step['kind'] in risky:
                return True
            if step['kind'] in ('key', 'chord') and 'app' in step:
                return True
            if step['kind'] == 'if' and (visit(step['then']) or visit(step['else'])):
                return True
        return False
    return visit(action['steps'])


def _new_data(owner_id):
    return {
        'version': 1,
        'owner_id': owner_id,
        'collection_revision': 1,
        'sets': {},
        'actions': {},
        'drafts': {},
        'tombstones': [],
        'used_action_ids': [],
        'peers': {},
        'receipts': {},
    }


def _canonical(value):
    try:
        return beam.canonical(value, MAX_STORE_BYTES)
    except beam.BeamError as error:
        raise StoreError('Invalid Beam store data') from error


class BeamStore:
    """One current OS user's destination store, addressed by explicit path and owner ID."""

    def __init__(self, path, owner_id):
        _check_machine(owner_id)
        if path is None:
            _fail('An explicit Beam store path is required')
        self.path = Path(path)
        self.owner_id = owner_id
        self.on_change = None
        self._lock = threading.RLock()
        self._data = _new_data(owner_id)
        self._digest = None
        self._initialise()

    @property
    def collection_revision(self):
        with self._lock:
            self._assert_fresh()
            return self._data['collection_revision']

    def _initialise(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._advisory_lock():
            if self.path.exists():
                self._load(self._read_disk())
            else:
                self._validate_state(self._data)
                self._save_bytes(_canonical(self._data))

    @contextmanager
    def _advisory_lock(self):
        lock_path = self.path.with_name(self.path.name + '.lock')
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, 'a+b') as lock_file:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            else:
                lock_file.seek(0, os.SEEK_END)
                if lock_file.tell() == 0:
                    lock_file.write(b'\0')
                    lock_file.flush()
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)

    def _load(self, raw):
        if len(raw) > MAX_STORE_BYTES:
            _fail('Beam store exceeds its size limit')
        try:
            data = beam.parse_json(raw, MAX_STORE_BYTES)
            self._validate_state(data)
        except (beam.BeamError, StoreError, TypeError, KeyError, RecursionError):
            _fail('Beam store is corrupt or unsupported')
        if data['owner_id'] != self.owner_id:
            _fail('Beam store belongs to another owner')
        self._data = data
        self._digest = hashlib.sha256(raw).hexdigest()

    def _assert_fresh(self):
        try:
            raw = self._read_disk()
        except OSError:
            raise ConcurrentStoreError('Beam store is unavailable') from None
        if hashlib.sha256(raw).hexdigest() != self._digest:
            raise ConcurrentStoreError('Beam store changed; reload before editing or authorising')
        try:
            value = beam.parse_json(raw, MAX_STORE_BYTES)
            self._validate_state(value)
        except (beam.BeamError, StoreError, TypeError, KeyError, RecursionError):
            _fail('Beam store is corrupt or unsupported')
        if value['owner_id'] != self.owner_id:
            _fail('Beam store belongs to another owner')

    def _read_disk(self):
        try:
            with self.path.open('rb') as source:
                if os.fstat(source.fileno()).st_size > MAX_STORE_BYTES:
                    _fail('Beam store exceeds its size limit')
                raw = source.read(MAX_STORE_BYTES + 1)
                if len(raw) > MAX_STORE_BYTES:
                    _fail('Beam store exceeds its size limit')
                return raw
        except FileNotFoundError:
            raise ConcurrentStoreError('Beam store is unavailable') from None

    @contextmanager
    def _transaction(self):
        with self._lock, self._advisory_lock():
            self._assert_fresh()
            before = copy.deepcopy(self._data)
            try:
                yield
                self._validate_state(self._data)
                self._save()
            except BaseException:
                self._data = before
                raise
        if before != self._data and self.on_change is not None:
            self.on_change()

    def _save_bytes(self, payload):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix='.' + self.path.name + '.', dir=self.path.parent)
        try:
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            if hasattr(os, 'O_DIRECTORY'):
                directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            self._digest = hashlib.sha256(payload).hexdigest()
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _save(self):
        self._save_bytes(_canonical(self._data))

    def _validate_state(self, data):
        expected = set(_new_data(self.owner_id))
        if type(data) is not dict or set(data) != expected or type(data.get('version')) is not int or data['version'] != 1:
            _fail('Unsupported Beam store format')
        if type(data['owner_id']) is not str:
            _fail('Invalid Beam owner')
        _check_machine(data['owner_id'])
        beam.integer(data['collection_revision'], 1)
        if any(type(data[key]) is not dict for key in ('sets', 'actions', 'drafts', 'peers', 'receipts')):
            _fail('Invalid Beam store collections')
        if type(data['tombstones']) is not list or type(data['used_action_ids']) is not list:
            _fail('Invalid Beam tombstones')
        if len(data['sets']) > MAX_SETS or len(data['actions']) > MAX_ACTIONS or len(data['drafts']) > MAX_DRAFTS:
            _fail('Beam store capacity exceeded')
        if len(data['peers']) > MAX_PEERS or len(data['tombstones']) > MAX_TOMBSTONES:
            _fail('Beam store capacity exceeded')
        if len(data['receipts']) > MAX_RECEIPTS or len(data['used_action_ids']) > MAX_ACTIONS + MAX_TOMBSTONES:
            _fail('Beam store capacity exceeded')
        for set_id, record in data['sets'].items():
            _check_uuid(set_id)
            if type(record) is not dict or set(record) != {'name', 'private'} or type(record['private']) is not bool:
                _fail('Invalid Beam set')
            _check_label(record['name'])
        used = set()
        deleted = set()
        shapes = set()
        for item in data['tombstones']:
            if type(item) is not dict or set(item) != {'set_id', 'action_id', 'revision'}:
                _fail('Invalid Beam tombstone')
            _check_uuid(item['set_id']); _check_uuid(item['action_id']); beam.integer(item['revision'])
            if item['set_id'] not in data['sets'] or item['action_id'] in deleted:
                _fail('Invalid Beam tombstone')
            deleted.add(item['action_id'])
        if len(data['used_action_ids']) != len(set(data['used_action_ids'])):
            _fail('Duplicate Beam action identity')
        for action_id in data['used_action_ids']:
            _check_uuid(action_id)
        for action_id, record in data['actions'].items():
            _check_uuid(action_id)
            required = {'set_id', 'shape', 'action', 'bindings', 'revision', 'content_hash', 'enabled', 'reviewed'}
            if type(record) is not dict or set(record) != required or action_id in deleted:
                _fail('Invalid Beam action record')
            _check_uuid(record['set_id'])
            if record['set_id'] not in data['sets'] or record['shape'] not in beam.SHAPES:
                _fail('Invalid Beam action mapping')
            mapping = (record['set_id'], record['shape'])
            if mapping in shapes:
                _fail('Duplicate Beam shape mapping')
            shapes.add(mapping)
            try:
                validated = beam.validate_action(record['action'])
                bindings = _check_bindings(record['bindings'])
                _validate_binding_kinds(record['action'], bindings, reject_mixed=True)
            except (beam.BeamError, StoreError):
                _fail('Invalid saved Beam action')
            if validated != record['action'] or beam.content_hash(record['action'], bindings) != record['content_hash']:
                _fail('Invalid saved Beam action hash')
            beam.integer(record['revision'])
            if type(record['enabled']) is not bool or type(record['reviewed']) is not bool:
                _fail('Invalid saved Beam action state')
            if record['enabled'] and not record['reviewed']:
                _fail('Unreviewed Beam action is enabled')
            used.add(action_id)
        if set(data['actions']) - set(data['used_action_ids']):
            _fail('Beam action identity history is incomplete')
        tombstone_ids = set(deleted)
        revisions = {action_id: record['revision'] for action_id, record in data['actions'].items()}
        for item in data['tombstones']:
            revisions[item['action_id']] = item['revision']
        for draft_id, draft in data['drafts'].items():
            _check_uuid(draft_id)
            required = {'kind', 'source', 'peer_id', 'set_id', 'action_id', 'shape', 'action', 'bindings',
                        'requested_base_revision', 'requested_base_collection_revision', 'base_revision',
                        'base_collection_revision', 'status', 'enabled'}
            if type(draft) is not dict or set(draft) != required or draft['kind'] not in ('put', 'delete'):
                _fail('Invalid Beam draft')
            if draft['source'] not in ('local', 'remote') or draft['status'] not in ('pending', 'conflict'):
                _fail('Invalid Beam draft state')
            if type(draft['enabled']) is not bool or draft['enabled']:
                _fail('Beam drafts are always disabled')
            if (draft['source'] == 'remote') != (draft['peer_id'] is not None):
                _fail('Invalid Beam draft source')
            if draft['peer_id'] is not None:
                _check_machine(draft['peer_id'])
            _check_uuid(draft['set_id']); _check_uuid(draft['action_id'])
            if draft['set_id'] not in data['sets']:
                _fail('Invalid Beam draft set')
            beam.integer(draft['requested_base_revision'], 0)
            beam.integer(draft['requested_base_collection_revision'], 0)
            beam.integer(draft['base_revision'], 0)
            beam.integer(draft['base_collection_revision'], 1)
            if draft['base_revision'] > revisions.get(draft['action_id'], 0) or draft['base_collection_revision'] > data['collection_revision']:
                _fail('Beam draft base exceeds current owner revision')
            current_draft_action = data['actions'].get(draft['action_id'])
            if current_draft_action is not None and current_draft_action['set_id'] != draft['set_id']:
                _fail('Beam draft action belongs to another set')
            if draft['kind'] == 'delete' and current_draft_action is None and not (
                    draft['status'] == 'conflict' and draft['action_id'] in tombstone_ids):
                _fail('Beam delete draft has no live action')
            if draft['kind'] == 'put' and current_draft_action is None and draft['action_id'] in tombstone_ids and draft['status'] != 'conflict':
                _fail('Beam put draft reuses a tombstoned action')
            if draft['kind'] == 'put':
                if draft['shape'] not in beam.SHAPES:
                    _fail('Invalid Beam draft shape')
                beam.validate_action(draft['action'])
                draft_bindings = _check_bindings(draft['bindings'])
                _validate_binding_kinds(draft['action'], draft_bindings)
            elif any(draft[field] is not None for field in ('shape', 'action')) or draft['bindings'] != {}:
                _fail('Invalid Beam delete draft')
        for peer_id, peer in data['peers'].items():
            _check_machine(peer_id)
            if type(peer) is not dict or set(peer) != {'defaults', 'grants'} or type(peer['defaults']) is not dict or type(peer['grants']) is not dict:
                _fail('Invalid Beam peer')
            if len(peer['grants']) > MAX_SETS:
                _fail('Beam grant capacity exceeded')
            for set_id, grant in peer['grants'].items():
                _check_uuid(set_id)
                if set_id not in data['sets'] or type(grant) is not dict or set(grant) != {'read', 'run', 'edit', 'hashes'}:
                    _fail('Invalid Beam grant')
                if any(type(grant[key]) is not bool for key in ('read', 'run', 'edit')):
                    _fail('Invalid Beam grant')
                if type(grant['hashes']) is not list or len(grant['hashes']) > MAX_ACTIONS:
                    _fail('Invalid Beam run approval')
                for digest in grant['hashes']:
                    if type(digest) is not str or re.fullmatch(r'[0-9a-f]{64}', digest) is None:
                        _fail('Invalid Beam run approval')
            for set_id in peer['defaults'].values():
                _check_uuid(set_id)
                if set_id not in data['sets']:
                    _fail('Invalid Beam peer default')
        for receipt_key, receipt in data['receipts'].items():
            if _RECEIPT_KEY.fullmatch(receipt_key) is None or type(receipt) is not dict or set(receipt) != {'digest', 'result'}:
                _fail('Invalid Beam operation receipt')
            parts = receipt_key.split(':')
            if len(parts) != 2:
                _fail('Invalid Beam operation receipt')
            _check_machine(parts[0]); _check_uuid(parts[1])
            if type(receipt['digest']) is not str or re.fullmatch(r'[0-9a-f]{64}', receipt['digest']) is None:
                _fail('Invalid Beam operation receipt')
            result = receipt['result']
            if type(result) is not dict or result.get('status') not in MUTATION_STATUSES:
                _fail('Invalid Beam operation receipt')
            if result['status'] == 'draft_saved':
                if set(result) not in ({'status', 'draft_id', 'collection_revision'},
                                       {'status', 'draft_id', 'collection_revision', 'wire_status'}):
                    _fail('Invalid Beam operation receipt result')
                if result.get('wire_status', 'draft_saved') not in ('draft_saved', 'conflict'):
                    _fail('Invalid Beam wire receipt status')
                _check_uuid(result['draft_id'])
                beam.integer(result['collection_revision'], 1)
            else:
                if set(result) != {'status', 'collection_revision'}:
                    _fail('Invalid Beam operation receipt result')
                beam.integer(result['collection_revision'], 1)
            if result['collection_revision'] > data['collection_revision']:
                _fail('Invalid Beam operation receipt revision')
        if type(data['used_action_ids']) is not list:
            _fail('Invalid Beam action history')
        if any(type(key) is not str or key != 'menu' for peer in data['peers'].values()
               for key in peer['defaults']):
            _fail('Invalid Beam peer default selector')
        if not tombstone_ids <= set(data['used_action_ids']) or used & tombstone_ids:
            _fail('Beam tombstone history is incomplete')

    def _set(self, set_id):
        _check_uuid(set_id)
        record = self._data['sets'].get(set_id)
        if record is None:
            raise StoreError('Set not found')
        return record

    def _peer(self, peer_id):
        _check_machine(peer_id)
        peer = self._data['peers'].get(peer_id)
        if peer is None:
            raise StoreError('Peer is not paired')
        return peer

    def _current_revision(self, action_id):
        current = self._data['actions'].get(action_id)
        if current is not None:
            return current['revision']
        if any(item['action_id'] == action_id for item in self._data['tombstones']):
            return next(item['revision'] for item in self._data['tombstones'] if item['action_id'] == action_id)
        return 0

    def _exact_base(self, action_id, base_revision, base_collection_revision):
        beam.integer(base_revision, 0); beam.integer(base_collection_revision, 0)
        return (base_revision == self._current_revision(action_id)
                and base_collection_revision == self._data['collection_revision'])

    def _assert_action_id_available(self, action_id):
        _check_uuid(action_id)
        if action_id in self._data['used_action_ids']:
            _fail('Beam action IDs are never reused')

    def _save_draft(self, *, kind, source, peer_id, set_id, action_id, shape=None,
                    action=None, bindings=None, requested_base_revision=0,
                    requested_base_collection_revision=0, base_revision=0,
                    base_collection_revision=0, status='pending'):
        if len(self._data['drafts']) >= MAX_DRAFTS:
            _fail('Beam draft capacity reached; review or discard a draft')
        draft_id = str(uuid.uuid4())
        self._data['drafts'][draft_id] = {
            'kind': kind, 'source': source, 'peer_id': peer_id, 'set_id': set_id,
            'action_id': action_id, 'shape': shape, 'action': copy.deepcopy(action),
            'bindings': copy.deepcopy(bindings or {}),
            'enabled': False,
            'requested_base_revision': requested_base_revision,
            'requested_base_collection_revision': requested_base_collection_revision,
            'base_revision': base_revision, 'base_collection_revision': base_collection_revision,
            'status': status,
        }
        return draft_id

    def create_set(self, set_id, name, *, private=False):
        _check_uuid(set_id); _check_label(name)
        if type(private) is not bool:
            _fail('Invalid private set flag')
        with self._transaction():
            if set_id in self._data['sets'] or len(self._data['sets']) >= MAX_SETS:
                _fail('Set identity already exists or capacity reached')
            self._data['sets'][set_id] = {'name': name, 'private': private}
            self._data['collection_revision'] += 1
        return self.get_set(set_id)

    def get_set(self, set_id):
        _check_uuid(set_id)
        with self._lock:
            self._assert_fresh()
            value = self._data['sets'].get(set_id)
            return copy.deepcopy(value)

    def owner_snapshot(self):
        """Local settings only; never use this projection for a paired peer."""
        with self._lock:
            self._assert_fresh()
            sources = {}
            for peer_id, peer in self._data['peers'].items():
                for set_id in peer['grants']:
                    menu = self.menu_snapshot(peer_id, set_id)
                    for row in menu['entries'] if menu else ():
                        if row['available']:
                            sources.setdefault(row['action_id'], []).append(peer_id)
            return copy.deepcopy({
                'collection_revision': self._data['collection_revision'],
                'sets': [dict(item, set_id=key) for key, item in self._data['sets'].items()],
                'actions': [dict(item, action_id=key, sources=sources.get(key, []),
                                 missing_bindings=sorted(_binding_slots(item['action']) - set(item['bindings'])))
                            for key, item in self._data['actions'].items()],
                'drafts': [dict(item, draft_id=key) for key, item in self._data['drafts'].items()],
            })

    def owner_peer_grants(self):
        """Return grant controls for the owner UI, never for transport projections."""
        with self._lock:
            self._assert_fresh()
            return copy.deepcopy([
                {'peer_id': peer_id, 'sets': peer['grants'],
                 'menu_default': peer['defaults'].get('menu')}
                for peer_id, peer in sorted(self._data['peers'].items())
            ])

    def pair_peer(self, peer_id):
        _check_machine(peer_id)
        with self._transaction():
            if peer_id not in self._data['peers'] and len(self._data['peers']) >= MAX_PEERS:
                _fail('Beam peer capacity reached')
            if peer_id not in self._data['peers']:
                self._data['peers'][peer_id] = {'defaults': {}, 'grants': {}}
                self._data['collection_revision'] += 1

    def unpair_peer(self, peer_id):
        with self._transaction():
            self._peer(peer_id)
            del self._data['peers'][peer_id]
            self._data['collection_revision'] += 1

    def revoke_unpaired(self, paired_ids):
        """Forget Beam grants when the app removes a direct pairing, even with no live link."""
        current = set(paired_ids)
        for peer_id in current:
            _check_machine(peer_id)
        with self._lock:
            self._assert_fresh()
            removed = set(self._data['peers']) - current
        if removed:
            with self._transaction():
                for peer_id in removed:
                    self._data['peers'].pop(peer_id, None)
                self._data['collection_revision'] += 1

    def reconcile_paired(self, paired_ids):
        """Mirror direct pairing identities; discovering a peer never grants it authority."""
        current = set(paired_ids)
        for peer_id in current:
            _check_machine(peer_id)
        if len(current) > MAX_PEERS:
            _fail('Beam peer capacity reached')
        with self._lock:
            self._assert_fresh()
            if set(self._data['peers']) == current:
                return
        with self._transaction():
            existing = self._data['peers']
            if set(existing) != current:
                self._data['peers'] = {peer_id: existing.get(peer_id, {'defaults': {}, 'grants': {}})
                                       for peer_id in sorted(current)}
                self._data['collection_revision'] += 1

    def set_peer_grants(self, peer_id, set_id, *, read=False, run=False, edit=False, run_hashes=(),
                        menu_default=None, expected_collection_revision=None):
        _check_uuid(set_id); self._validate_grants(read, run, edit, run_hashes)
        if menu_default is not None and type(menu_default) is not bool:
            _fail('Invalid Beam menu default')
        if menu_default is True and not read:
            _fail('Peer cannot read this set')
        with self._transaction():
            if (expected_collection_revision is not None
                    and expected_collection_revision != self._data['collection_revision']):
                _fail('Beam permissions changed during review')
            peer = self._peer(peer_id); self._set(set_id)
            for digest in run_hashes:
                if not self._hash_is_approved(set_id, digest):
                    _fail('Run approval must name exact locally reviewed content')
            replacement = {
                'read': read, 'run': run, 'edit': edit,
                'hashes': sorted(set(run_hashes)),
            }
            if peer['grants'].get(set_id) != replacement:
                peer['grants'][set_id] = replacement
                self._data['collection_revision'] += 1
            if menu_default is True and peer['defaults'].get('menu') != set_id:
                peer['defaults']['menu'] = set_id
                self._data['collection_revision'] += 1
            if not read or menu_default is False:
                defaults = {key: value for key, value in peer['defaults'].items() if value != set_id}
                if defaults != peer['defaults']:
                    peer['defaults'] = defaults
                    self._data['collection_revision'] += 1

    @staticmethod
    def _validate_grants(read, run, edit, run_hashes):
        if any(type(value) is not bool for value in (read, run, edit)):
            _fail('Invalid Beam permission')
        if type(run_hashes) not in (list, tuple, set) or len(run_hashes) > MAX_ACTIONS:
            _fail('Invalid Beam run approval list')
        for digest in run_hashes:
            if type(digest) is not str or re.fullmatch(r'[0-9a-f]{64}', digest) is None:
                _fail('Invalid Beam run approval')

    def _hash_is_approved(self, set_id, digest):
        return any(record['set_id'] == set_id and record['enabled'] and record['reviewed']
                   and record['content_hash'] == digest for record in self._data['actions'].values())

    def set_default(self, peer_id, set_id):
        _check_uuid(set_id)
        with self._transaction():
            peer = self._peer(peer_id); self._set(set_id)
            grant = peer['grants'].get(set_id)
            if grant is None or not grant['read']:
                _fail('Peer cannot read this set')
            if peer['defaults'].get('menu') != set_id:
                peer['defaults']['menu'] = set_id
                self._data['collection_revision'] += 1

    def peer_default(self, peer_id):
        _check_machine(peer_id)
        with self._lock:
            self._assert_fresh()
            peer = self._data['peers'].get(peer_id)
            return None if peer is None else copy.deepcopy(peer['defaults'].get('menu'))

    def set_peer_default(self, actor_peer_id, target_peer_id, set_id):
        if actor_peer_id != target_peer_id:
            _fail('Peers cannot change another peer default')
        raise StoreError('Peer defaults are owner-controlled')

    def local_put(self, set_id, action_id, shape, action, *, base_revision, base_collection_revision,
                  bindings=None, must_be_new=False):
        if type(must_be_new) is not bool:
            _fail('Invalid new-action requirement')
        _check_uuid(set_id); _check_uuid(action_id)
        if shape not in beam.SHAPES:
            _fail('Invalid Beam shape')
        try:
            clean_action = beam.validate_action(action)
            clean_bindings = _check_bindings(bindings or {})
        except beam.BeamError as error:
            raise StoreError(str(error)) from None
        with self._transaction():
            self._set(set_id)
            current = self._data['actions'].get(action_id)
            if must_be_new:
                if current is not None or any(
                        draft['action_id'] == action_id for draft in self._data['drafts'].values()):
                    _fail('A new local action cannot replace an existing action')
                self._assert_action_id_available(action_id)
            if current is None:
                self._assert_action_id_available(action_id)
                if len(self._data['actions']) + sum(1 for item in self._data['drafts'].values() if item['kind'] == 'put' and item['action_id'] not in self._data['actions']) >= MAX_ACTIONS:
                    _fail('Beam action capacity reached')
            elif current['set_id'] != set_id:
                _fail('Action belongs to another set')
            matched = self._exact_base(action_id, base_revision, base_collection_revision)
            effective_collection_revision = self._data['collection_revision']
            if current is not None:
                current['enabled'] = False
                current['reviewed'] = False
                self._revoke_hash(current['content_hash'])
                self._data['collection_revision'] += 1
                effective_collection_revision = self._data['collection_revision']
            return self._save_draft(
                kind='put', source='local', peer_id=None, set_id=set_id, action_id=action_id,
                shape=shape, action=clean_action, bindings=clean_bindings,
                requested_base_revision=base_revision,
                requested_base_collection_revision=base_collection_revision,
                base_revision=base_revision,
                base_collection_revision=effective_collection_revision,
                status='pending' if matched else 'conflict',
            )

    def approve_draft(self, draft_id, *, bindings=None, expected_draft=None, expected_hash=None):
        return self.review_draft(draft_id, accept=True, bindings=bindings,
                                 expected_draft=expected_draft, expected_hash=expected_hash)

    def replace_local_draft(self, draft_id, expected, shape, action, *, bindings=None):
        """Replace an exact local draft without creating approval or another draft."""
        _check_uuid(draft_id)
        if shape not in beam.SHAPES:
            _fail('Invalid Beam shape')
        clean_action = beam.validate_action(action)
        clean_bindings = _check_bindings(bindings or {})
        with self._transaction():
            draft = self._data['drafts'].get(draft_id)
            if (draft is None or draft != expected or draft['source'] != 'local'
                    or draft['kind'] != 'put' or draft['peer_id'] is not None):
                _fail('Draft changed or is not a local draft; refresh before editing')
            draft.update(shape=shape, action=clean_action, bindings=clean_bindings, enabled=False)
        return draft_id

    def review_draft(self, draft_id, *, accept=True, bindings=None,
                     expected_draft=None, expected_hash=None):
        _check_uuid(draft_id)
        if type(accept) is not bool:
            _fail('Invalid review choice')
        if (expected_draft is None) != (expected_hash is None):
            _fail('Expected draft and review hash must be supplied together')
        if expected_draft is not None and (type(expected_draft) is not dict or type(expected_hash) is not str):
            _fail('Invalid expected draft review')
        with self._transaction():
            draft = self._data['drafts'].get(draft_id)
            if draft is None:
                _fail('Draft not found')
            if not accept:
                del self._data['drafts'][draft_id]
                return {'status': 'not_found', 'draft_id': draft_id}
            if expected_draft is not None and (draft != expected_draft or
                    beam.content_hash(draft['action'], draft['bindings']) != expected_hash):
                return {'status': 'stale', 'draft_id': draft_id}
            if draft['status'] == 'conflict' or not self._exact_base(
                    draft['action_id'], draft['base_revision'], draft['base_collection_revision']):
                draft['status'] = 'conflict'
                return {'status': 'conflict', 'draft_id': draft_id,
                        'collection_revision': self._data['collection_revision']}
            if draft['kind'] == 'delete':
                return self._apply_delete(draft_id, draft)
            clean_bindings = _check_bindings(draft['bindings'] if bindings is None else bindings)
            _validate_binding_kinds(draft['action'], clean_bindings, reject_mixed=True)
            if any(action_id != draft['action_id'] and action['set_id'] == draft['set_id']
                   and action['shape'] == draft['shape'] for action_id, action in self._data['actions'].items()):
                draft['status'] = 'conflict'
                return {'status': 'conflict', 'draft_id': draft_id,
                        'collection_revision': self._data['collection_revision']}
            return self._apply_put(draft_id, draft, clean_bindings)

    def _apply_put(self, draft_id, draft, bindings):
        action_id = draft['action_id']
        old = self._data['actions'].get(action_id)
        if old is None:
            self._assert_action_id_available(action_id)
            if len(self._data['actions']) >= MAX_ACTIONS:
                _fail('Beam action capacity reached')
            self._data['used_action_ids'].append(action_id)
            revision = 1
        else:
            revision = old['revision'] + 1
            self._revoke_hash(old['content_hash'])
        digest = beam.content_hash(draft['action'], bindings)
        self._data['actions'][action_id] = {
            'set_id': draft['set_id'], 'shape': draft['shape'],
            'action': copy.deepcopy(draft['action']), 'bindings': copy.deepcopy(bindings),
            'revision': revision, 'content_hash': digest, 'enabled': True, 'reviewed': True,
        }
        self._data['collection_revision'] += 1
        del self._data['drafts'][draft_id]
        return {'status': 'applied', 'action_id': action_id, 'revision': revision,
                'content_hash': digest, 'collection_revision': self._data['collection_revision']}

    def _apply_delete(self, draft_id, draft):
        current = self._data['actions'].get(draft['action_id'])
        if current is None:
            draft['status'] = 'conflict'
            return {'status': 'conflict', 'draft_id': draft_id,
                    'collection_revision': self._data['collection_revision']}
        if len(self._data['tombstones']) >= MAX_TOMBSTONES:
            _fail('Beam tombstone capacity reached; a full-snapshot policy is required')
        revision = current['revision'] + 1
        self._revoke_hash(current['content_hash'])
        self._conflict_drafts_for_action(draft['action_id'], except_id=draft_id)
        del self._data['actions'][draft['action_id']]
        self._data['tombstones'].append({'set_id': draft['set_id'], 'action_id': draft['action_id'], 'revision': revision})
        self._data['collection_revision'] += 1
        del self._data['drafts'][draft_id]
        return {'status': 'applied', 'action_id': draft['action_id'], 'revision': revision,
                'collection_revision': self._data['collection_revision']}

    def _revoke_hash(self, digest):
        for peer in self._data['peers'].values():
            for grant in peer['grants'].values():
                grant['hashes'] = [item for item in grant['hashes'] if item != digest]

    def _conflict_drafts_for_action(self, action_id, *, except_id=None):
        for draft_id, draft in self._data['drafts'].items():
            if draft_id != except_id and draft['action_id'] == action_id:
                draft['status'] = 'conflict'

    def rebase_draft(self, draft_id):
        _check_uuid(draft_id)
        with self._transaction():
            draft = self._data['drafts'].get(draft_id)
            if draft is None:
                _fail('Draft not found')
            if any(item['action_id'] == draft['action_id'] for item in self._data['tombstones']):
                _fail('Deleted Beam action drafts cannot be rebased')
            draft['base_revision'] = self._current_revision(draft['action_id'])
            draft['base_collection_revision'] = self._data['collection_revision']
            draft['status'] = 'pending'
            return copy.deepcopy(draft)

    def delete_local(self, set_id, action_id, *, base_revision, base_collection_revision):
        _check_uuid(set_id); _check_uuid(action_id)
        beam.integer(base_revision, 1); beam.integer(base_collection_revision, 0)
        with self._transaction():
            self._set(set_id)
            current = self._data['actions'].get(action_id)
            if current is None or current['set_id'] != set_id:
                _fail('Action not found')
            if not self._exact_base(action_id, base_revision, base_collection_revision):
                return {'status': 'conflict', 'action_id': action_id,
                        'collection_revision': self._data['collection_revision']}
            if len(self._data['tombstones']) >= MAX_TOMBSTONES:
                _fail('Beam tombstone capacity reached; a full-snapshot policy is required')
            revision = current['revision'] + 1
            self._revoke_hash(current['content_hash'])
            self._conflict_drafts_for_action(action_id)
            del self._data['actions'][action_id]
            self._data['tombstones'].append({'set_id': set_id, 'action_id': action_id, 'revision': revision})
            self._data['collection_revision'] += 1
            return {'status': 'applied', 'action_id': action_id, 'revision': revision,
                    'collection_revision': self._data['collection_revision']}

    def remote_put(self, peer_id, operation_id, request):
        _check_machine(peer_id); _check_uuid(operation_id)
        try:
            clean = self._validate_remote_put(request)
        except (beam.BeamError, StoreError, TypeError, KeyError):
            return {'status': 'unsupported_schema'}
        digest = hashlib.sha256(_canonical({'operation': 'put', 'request': clean})).hexdigest()
        receipt_key = peer_id + ':' + operation_id
        with self._transaction():
            receipt = self._receipt(receipt_key, digest)
            if receipt is not None:
                return receipt
            peer = self._data['peers'].get(peer_id)
            grant = None if peer is None else peer['grants'].get(clean['set_id'])
            if grant is None or not grant['edit']:
                result = {'status': 'permission_denied', 'collection_revision': self._data['collection_revision']}
            else:
                self._set(clean['set_id'])
                action_id = clean['action_id']
                current = self._data['actions'].get(action_id)
                tombstoned = any(item['action_id'] == action_id for item in self._data['tombstones'])
                if current is None and (tombstoned or action_id in self._data['used_action_ids']):
                    result = {'status': 'conflict', 'collection_revision': self._data['collection_revision']}
                else:
                    if current is not None:
                        if current['set_id'] != clean['set_id']:
                            result = {'status': 'conflict', 'collection_revision': self._data['collection_revision']}
                            self._record_receipt(receipt_key, digest, result)
                            return result
                        matched = self._exact_base(action_id, clean['base_revision'], clean['base_collection_revision'])
                        if matched:
                            old_hash = current['content_hash']
                            current['enabled'] = False
                            current['reviewed'] = False
                            self._revoke_hash(old_hash)
                            self._data['collection_revision'] += 1
                        effective_base_collection = self._data['collection_revision']
                        status = 'pending' if matched else 'conflict'
                    else:
                        matched = self._exact_base(action_id, clean['base_revision'], clean['base_collection_revision'])
                        effective_base_collection = self._data['collection_revision']
                        status = 'pending' if matched else 'conflict'
                    draft_id = self._save_draft(
                        kind='put', source='remote', peer_id=peer_id,
                        set_id=clean['set_id'], action_id=action_id, shape=clean['shape'],
                        action=clean['action'], bindings={},
                        requested_base_revision=clean['base_revision'],
                        requested_base_collection_revision=clean['base_collection_revision'],
                        base_revision=self._current_revision(action_id),
                        base_collection_revision=effective_base_collection, status=status,
                    )
                    result = {'status': 'draft_saved', 'draft_id': draft_id,
                              'wire_status': 'draft_saved' if matched else 'conflict',
                              'collection_revision': self._data['collection_revision']}
            self._record_receipt(receipt_key, digest, result)
            return copy.deepcopy(result)

    def _validate_remote_put(self, request):
        beam.fields(request, ('set_id', 'action_id', 'base_revision', 'base_collection_revision', 'shape', 'action'))
        _check_uuid(request['set_id']); _check_uuid(request['action_id'])
        beam.integer(request['base_revision'], 0); beam.integer(request['base_collection_revision'], 0)
        if type(request['shape']) is not str or request['shape'] not in beam.SHAPES:
            raise beam.BeamError('Invalid Beam shape')
        return {
            'set_id': request['set_id'], 'action_id': request['action_id'],
            'base_revision': request['base_revision'],
            'base_collection_revision': request['base_collection_revision'],
            'shape': request['shape'], 'action': beam.validate_action(request['action']),
        }

    def remote_delete(self, peer_id, operation_id, set_id, action_id, *, base_revision, base_collection_revision):
        _check_machine(peer_id); _check_uuid(operation_id); _check_uuid(set_id); _check_uuid(action_id)
        beam.integer(base_revision, 1); beam.integer(base_collection_revision, 0)
        request = {'set_id': set_id, 'action_id': action_id, 'base_revision': base_revision,
                   'base_collection_revision': base_collection_revision}
        digest = hashlib.sha256(_canonical({'operation': 'delete', 'request': request})).hexdigest()
        receipt_key = peer_id + ':' + operation_id
        with self._transaction():
            receipt = self._receipt(receipt_key, digest)
            if receipt is not None:
                return receipt
            peer = self._data['peers'].get(peer_id)
            grant = None if peer is None else peer['grants'].get(set_id)
            if grant is None or not grant['edit']:
                result = {'status': 'permission_denied', 'collection_revision': self._data['collection_revision']}
            else:
                self._set(set_id)
                current = self._data['actions'].get(action_id)
                if current is None or current['set_id'] != set_id:
                    result = {'status': 'conflict', 'collection_revision': self._data['collection_revision']}
                else:
                    matched = self._exact_base(action_id, base_revision, base_collection_revision)
                    if matched:
                        current['enabled'] = False
                        current['reviewed'] = False
                        self._revoke_hash(current['content_hash'])
                        self._data['collection_revision'] += 1
                    draft_id = self._save_draft(
                        kind='delete', source='remote', peer_id=peer_id, set_id=set_id,
                        action_id=action_id, requested_base_revision=base_revision,
                        requested_base_collection_revision=base_collection_revision,
                        base_revision=self._current_revision(action_id),
                        base_collection_revision=self._data['collection_revision'],
                        status='pending' if matched else 'conflict',
                    )
                    result = {'status': 'draft_saved', 'draft_id': draft_id,
                              'wire_status': 'draft_saved' if matched else 'conflict',
                              'collection_revision': self._data['collection_revision']}
            self._record_receipt(receipt_key, digest, result)
            return copy.deepcopy(result)

    def _receipt(self, key, digest):
        existing = self._data['receipts'].get(key)
        if existing is None:
            return None
        if existing['digest'] != digest:
            return {'status': 'invalid_operation'}
        return copy.deepcopy(existing['result'])

    def _record_receipt(self, key, digest, result):
        if len(self._data['receipts']) >= MAX_RECEIPTS:
            _fail('Beam receipt capacity reached; a full-snapshot policy is required')
        self._data['receipts'][key] = {'digest': digest, 'result': copy.deepcopy(result)}

    def menu(self, peer_id, set_id=None):
        snapshot = self.menu_snapshot(peer_id, set_id)
        return None if snapshot is None else snapshot['entries']

    def menu_snapshot(self, peer_id, set_id=None):
        _check_machine(peer_id)
        with self._lock:
            self._assert_fresh()
            peer = self._data['peers'].get(peer_id)
            if peer is None:
                return None
            if set_id is None:
                set_id = peer['defaults'].get('menu')
            if set_id is None:
                return None
            _check_uuid(set_id)
            record = self._data['sets'].get(set_id)
            grant = peer['grants'].get(set_id)
            if record is None or grant is None or not grant['read']:
                return None
            if record['private'] and not grant['read']:
                return None
            rows = []
            for action_id, action in self._data['actions'].items():
                if action['set_id'] != set_id or not action['enabled'] or not action['reviewed']:
                    continue
                bound = _binding_slots(action['action']) <= set(action['bindings'])
                kinds_ok = all(len(kinds) == 1 and action['bindings'].get(slot, {}).get('kind') in kinds
                               for slot, kinds in _binding_requirements(action['action']).items()
                               if slot in action['bindings'])
                available = bool(grant['run'] and action['content_hash'] in grant['hashes']
                                 and bound and kinds_ok
                                 and _binding_route_supported(action['action'], action['bindings'])
                                 and _remote_inputs_bound(action['action'], action['bindings']))
                rows.append({
                    'action_id': action_id, 'revision': action['revision'],
                    'content_hash': action['content_hash'], 'shape': action['shape'],
                    'label': action['action']['name'], 'available': available,
                    'confirmation_required': _has_risky_confirmation(action['action']),
                    'requires_flows': beam.needs_flows(action['action']),
                })
            rows = sorted(rows, key=lambda row: (beam.SHAPES.index(row['shape']), row['action_id']))
            deleted = [copy.deepcopy(item) for item in self._data['tombstones'] if item['set_id'] == set_id]
            return {
                'set_id': set_id,
                'collection_revision': self._data['collection_revision'],
                'entries': copy.deepcopy(rows),
                'deleted': deleted,
            }

    def edit_action(self, peer_id, set_id, action_id):
        """Return the edit projection only to a paired peer with an explicit edit grant."""
        _check_machine(peer_id); _check_uuid(set_id); _check_uuid(action_id)
        with self._lock:
            self._assert_fresh()
            peer = self._data['peers'].get(peer_id)
            grant = None if peer is None else peer['grants'].get(set_id)
            action = self._data['actions'].get(action_id)
            if grant is None or not grant['edit'] or action is None or action['set_id'] != set_id:
                return None
            return copy.deepcopy({
                'set_id': set_id, 'action_id': action_id,
                'revision': action['revision'],
                'collection_revision': self._data['collection_revision'],
                'shape': action['shape'], 'action': action['action'],
                'content_hash': action['content_hash'],
            })

    def can_edit(self, peer_id, set_id):
        _check_machine(peer_id); _check_uuid(set_id)
        with self._lock:
            self._assert_fresh()
            peer = self._data['peers'].get(peer_id)
            grant = None if peer is None else peer['grants'].get(set_id)
            return bool(grant is not None and grant['edit'])

    def authorise_run(self, peer_id, set_id, action_id, content_hash):
        _check_machine(peer_id); _check_uuid(set_id); _check_uuid(action_id)
        with self._lock:
            self._assert_fresh()
            peer = self._data['peers'].get(peer_id)
            action = self._data['actions'].get(action_id)
            grant = None if peer is None else peer['grants'].get(set_id)
            if (action is None or action['set_id'] != set_id or not action['enabled'] or not action['reviewed']
                    or action['content_hash'] != content_hash or grant is None or not grant['read']
                    or not grant['run'] or content_hash not in grant['hashes']):
                return False
            return (_binding_slots(action['action']) <= set(action['bindings'])
                    and _binding_route_supported(action['action'], action['bindings'])
                    and _remote_inputs_bound(action['action'], action['bindings'])
                    and all(len(kinds) == 1 and action['bindings'].get(slot, {}).get('kind') in kinds
                            for slot, kinds in _binding_requirements(action['action']).items()
                            if slot in action['bindings']))

    def get_action(self, set_id, action_id):
        with self._lock:
            self._assert_fresh()
            value = self._data['actions'].get(action_id)
            if value is None or value['set_id'] != set_id:
                return None
            result = copy.deepcopy(value)
            result['action_id'] = action_id
            return result

    def run_snapshot(self, set_id, action_id):
        """Freeze the record and its collection epoch under one store lock."""
        with self._lock:
            return self.get_action(set_id, action_id), self._data['collection_revision']

    def get_draft(self, draft_id):
        with self._lock:
            self._assert_fresh()
            value = self._data['drafts'].get(draft_id)
            return copy.deepcopy(value)

    def tombstones(self, set_id):
        with self._lock:
            self._assert_fresh()
            return copy.deepcopy([item for item in self._data['tombstones'] if item['set_id'] == set_id])


def preview_ios_settings(settings, *, platform, current_shapes=()):
    """Preview an explicitly supplied exported BeamSettings value without side effects."""
    if platform not in ('macos', 'windows', 'linux'):
        raise StoreError('Unsupported target platform')
    try:
        encoded = beam.canonical(settings, beam.MAX_FRAME_BYTES)
        source = beam.parse_json(encoded, beam.MAX_FRAME_BYTES)
        if type(settings) is not dict or set(settings) != {'actions'}:
            _fail('Expected an exported iOS BeamSettings object')
        raw_actions = settings['actions']
        if type(raw_actions) is dict:
            pairs = list(raw_actions.items())
        elif type(raw_actions) is list and len(raw_actions) % 2 == 0:
            pairs = list(zip(raw_actions[::2], raw_actions[1::2]))
        else:
            _fail('Unsupported Swift Codable actions encoding')
        if len(pairs) > 64:
            _fail('Exported BeamSettings has too many mappings')
        if type(current_shapes) not in (list, tuple, set, frozenset):
            _fail('Invalid destination shape snapshot')
        if any(type(shape) is not str or shape not in beam.SHAPES for shape in current_shapes):
            _fail('Invalid destination shape snapshot')
        occupied = set(current_shapes)
        mappings, conflicts = [], []
        seen = set()
        machine_number = 0
        for shape, old_action in pairs:
            if type(shape) is not str or shape not in beam.SHAPES or shape in seen:
                conflicts.append({'shape': shape if type(shape) is str else '', 'reason': 'unknown_or_duplicate_shape'})
                continue
            seen.add(shape)
            try:
                translated, slots = _translate_legacy_action(old_action, machine_number)
                if slots:
                    machine_number += 1
                candidate = {'shape': shape, 'action': translated, 'unbound_slots': slots,
                             'enabled': False, 'requires_local_review': True}
                if shape in occupied:
                    conflicts.append({'shape': shape, 'reason': 'destination_shape_exists',
                                      'candidate': candidate})
                else:
                    mappings.append(candidate)
                if slots:
                    conflicts.append({'shape': shape, 'reason': 'machine_requires_local_binding'})
            except StoreError:
                conflicts.append({'shape': shape, 'reason': 'unsupported_legacy_mapping',
                                  'value': copy.deepcopy(old_action)})
        default_actions = _legacy_platform_defaults(platform)
        suggestions = [
            {'shape': shape, 'action': action, 'label': 'Platform default suggestion',
             'enabled': False, 'requires_local_review': True}
            for shape, action in default_actions.items() if shape not in seen and shape not in occupied
        ]
        return {'source': source, 'platform': platform, 'mappings': mappings,
                'suggestions': suggestions, 'conflicts': conflicts,
                'automatic_upload': False, 'grants_created': False}
    except (beam.BeamError, TypeError, RecursionError):
        raise StoreError('Invalid exported iOS BeamSettings') from None


def _translate_legacy_action(value, machine_number):
    if type(value) is not dict or type(value.get('kind')) is not str:
        _fail('Unsupported legacy Beam action')
    if value['kind'] == 'shortcut' and set(value) == {'kind', 'shortcut'}:
        shortcut_value = value['shortcut']
        if type(shortcut_value) is not dict or set(shortcut_value) != {'label', 'key', 'modifiers'}:
            _fail('Unsupported legacy shortcut')
        try:
            name = beam.text(shortcut_value['label'])
            key = shortcut_value['key']
            modifiers = shortcut_value['modifiers']
            if type(modifiers) is not list or any(m not in beam.MODIFIERS for m in modifiers):
                _fail('Unsupported legacy modifier')
            step = {'kind': 'chord' if modifiers else 'key', 'key': key}
            if modifiers:
                step['modifiers'] = list(modifiers)
            action = beam.validate_action({'version': 1, 'name': name, 'steps': [step]})
        except (beam.BeamError, KeyError, TypeError) as error:
            raise StoreError('Unsupported legacy shortcut') from error
        return action, {}
    if value['kind'] == 'switchMachine' and set(value) == {'kind', 'machineID'}:
        machine_id = value['machineID']
        if type(machine_id) is not str or not machine_id:
            _fail('Unsupported legacy machine mapping')
        slot_name = f'machine_{machine_number + 1}'
        action = {'version': 1, 'name': 'Switch computer',
                  'steps': [{'kind': 'switch_machine', 'machine': slot_name}]}
        return action, {slot_name: {'kind': 'machine', 'source_id': machine_id, 'bound': False}}
    _fail('Unsupported legacy Beam action')


def _legacy_platform_defaults(platform):
    primary = 'cmd' if platform == 'macos' else 'ctrl'
    circle_key = 'up' if platform == 'macos' else 'tab'
    circle_modifiers = ['ctrl'] if platform == 'macos' else ['cmd']
    return {
        'circle': {'version': 1, 'name': 'Mission Control',
                   'steps': [{'kind': 'chord', 'key': circle_key, 'modifiers': circle_modifiers}]},
        'z': {'version': 1, 'name': 'Undo',
              'steps': [{'kind': 'chord', 'key': 'z', 'modifiers': [primary]}]},
        'tick': {'version': 1, 'name': 'Enter', 'steps': [{'kind': 'key', 'key': 'enter'}]},
    }
