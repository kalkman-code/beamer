"""Proof-bearing named actions; the wire never carries executable names or arguments."""

from collections import deque
from contextlib import nullcontext
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import threading
import time
import tomllib
import uuid

from core import pairing
from core.beam_execution import BeamExecutionJournal, ExecutionStoreError

CAPABILITY = 'server_v2'
IDENTIFIER = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')
ACTION_ID = re.compile(r'[a-z][a-z0-9_-]{0,47}\Z')
HASH = re.compile(r'[a-f0-9]{64}\Z')
MAX_OUTPUT = 65536


def _journal_id(value):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'beamer-server-v2/' + value))


class ActionError(ValueError):
    pass


def _read_private(path, limit=262144):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or info.st_mode & 0o022 or info.st_size > limit):
            raise ActionError('Unsafe server file')
        with os.fdopen(descriptor, 'rb', closefd=False) as source:
            value = source.read(limit + 1)
        if len(value) > limit:
            raise ActionError('Server file exceeds limit')
        return value
    finally:
        os.close(descriptor)


def _program(path):
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise ActionError('Program must have an absolute path')
    resolved = Path(path).resolve(strict=True)
    for item in (resolved, *resolved.parents):
        info = item.stat()
        if info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022:
            raise ActionError('Program path is writable by another account')
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise ActionError('Program must be executable')
    if resolved.name in {'sh', 'bash', 'dash', 'zsh', 'fish', 'env', 'python', 'python3', 'perl', 'ruby'}:
        raise ActionError('Use a fixed executor instead of an interpreter')
    return str(resolved), hashlib.sha256(resolved.read_bytes()).hexdigest()


class ActionRegistry:
    def __init__(self, actions):
        self.actions = actions

    @classmethod
    def load(cls, path):
        try:
            document = tomllib.loads(_read_private(path).decode('utf-8'))
            if set(document) != {'action'} or type(document['action']) is not list or not 1 <= len(document['action']) <= 64:
                raise ActionError('Configure one to 64 named actions')
            actions = {}
            for row in document['action']:
                if (type(row) is not dict or not {'id', 'label', 'peers', 'argv'} <= row.keys()
                        or row.keys() - {'id', 'label', 'peers', 'argv', 'choices', 'timeout', 'cooldown'}):
                    raise ActionError('Invalid action fields')
                ident, label, peers, argv = (row[key] for key in ('id', 'label', 'peers', 'argv'))
                if type(ident) is not str or not ACTION_ID.fullmatch(ident) or ident in actions:
                    raise ActionError('Invalid or duplicate action ID')
                if type(label) is not str or not label.strip() or len(label) > 64 or any(ord(c) < 32 for c in label):
                    raise ActionError('Invalid action label')
                if (type(peers) is not list or not 1 <= len(peers) <= 64
                        or any(type(p) is not str or not IDENTIFIER.fullmatch(p) for p in peers) or len(set(peers)) != len(peers)):
                    raise ActionError('Invalid pairing grants')
                if (type(argv) is not list or not 1 <= len(argv) <= 32
                        or any(type(arg) is not str or not arg or len(arg) > 1024 or '\0' in arg for arg in argv)):
                    raise ActionError('Invalid fixed arguments')
                executable, digest = _program(argv[0])
                choices = row.get('choices', [])
                if (type(choices) is not list or len(choices) > 32
                        or any(type(c) is not str or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', c)
                               or c.startswith('-') or c in ('.', '..') for c in choices)
                        or len(set(choices)) != len(choices)
                        or bool(choices) != any('{choice}' in arg for arg in argv[1:])):
                    raise ActionError('Invalid fixed choices')
                timeout, cooldown = row.get('timeout', 10), row.get('cooldown', 2)
                if (type(timeout) not in (int, float) or not 0 < timeout <= 60
                        or type(cooldown) not in (int, float) or not 0.1 <= cooldown <= 3600):
                    raise ActionError('Invalid timeout or cooldown')
                clean = dict(id=ident, label=label.strip(), peers=sorted(peers),
                    argv=[executable, *argv[1:]], choices=choices, timeout=float(timeout),
                    cooldown=float(cooldown), executable_sha256=digest)
                clean['hash'] = hashlib.sha256(json.dumps(clean, sort_keys=True,
                    separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
                actions[ident] = clean
            return cls(actions)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise ActionError('Invalid or unsafe server action configuration') from exc

    def menu(self, peer):
        return [{key: row[key] for key in ('id', 'label', 'hash', 'choices')}
                for row in self.actions.values() if peer in row['peers']]

    def action(self, peer, ident):
        row = self.actions.get(ident)
        if row is None or peer not in row['peers']:
            raise ActionError('Action unavailable')
        return row


class ServerEndpoint:
    def __init__(self, registry, journal_path, machine_id, *, clock=time.time):
        self.registry, self.machine_id, self.clock = registry, machine_id, clock
        self.journal = BeamExecutionJournal(journal_path, machine_id)
        self.audit_path = Path(journal_path).with_suffix('.jsonl')
        self.lock = threading.RLock()
        self.pending = {}
        self.worker = None
        self.active = None
        self.closed = False
        self.cooldowns = {}
        try:
            self.history = deque(maxlen=3200)
            if self.audit_path.exists():
                for line in _read_private(self.audit_path, 16 * 1024 * 1024).splitlines():
                    row = json.loads(line)
                    if type(row) is not dict or row.get('state') not in ('finished', 'rejected', 'started'):
                        raise ActionError('Invalid server audit')
                    self.history.append(row)
            # The execution journal owns crash recovery; a started audit is never retried.
            for row in self.journal.audit_snapshot():
                if row['status'] == 'indeterminate':
                    original = next((item for item in reversed(self.history)
                        if item['peer'] == row['source_id'] and _journal_id(item['request_id']) == row['run_id']), None)
                    if original is not None and original['state'] == 'started':
                        self._audit(dict(state='finished', peer=row['source_id'], request_id=original['request_id'],
                            action_id=original['action_id'], status='indeterminate'))
        except Exception:
            self.journal.close()
            raise

    def _audit(self, row):
        row = dict(row, timestamp_ms=int(self.clock() * 1000))
        if self.audit_path.exists() and self.audit_path.stat().st_size > 16 * 1024 * 1024:
            raise ActionError('Server audit capacity reached')
        fd = os.open(self.audit_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ActionError('Unsafe server audit file')
            with os.fdopen(fd, 'a', closefd=False) as target:
                target.write(json.dumps(row, sort_keys=True, separators=(',', ':')) + '\n')
                target.flush()
                os.fsync(fd)
        finally:
            os.close(fd)
        self.history.append(row)

    def _result(self, peer, request, action='', status='permission_denied', **values):
        return {'type': 'server_action_result', 'data': dict(request_id=request,
            action_id=action, status=status, **values)}

    def receive(self, peer, epoch, entry, message, *, live, post, guard=nullcontext):
        # Only the server executor needs ECDSA; desktop imports retain their
        # libsodium-only dependency set, including Intel macOS builds.
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        if (not isinstance(message, dict) or getattr(message, 'malformed', False)
                or set(message) != {'type', 'data'} or not live()):
            return None
        kind, data = message['type'], message['data']
        fields = {
            'server_menu_get': ({'request_id'}, set()),
            'server_history_get': ({'request_id'}, set()),
            'server_action_prepare': ({'request_id', 'action_id', 'action_hash'}, {'choice_index'}),
            'server_action_run': ({'request_id', 'signature'}, set()),
            'server_action_cancel': ({'request_id'}, set()),
        }
        if kind not in fields or type(data) is not dict:
            return None
        required, optional = fields[kind]
        if not required <= data.keys() or data.keys() - required - optional:
            return None
        request = data['request_id']
        if type(request) is not str or not IDENTIFIER.fullmatch(request):
            return None
        with self.lock:
            if self.closed or not live():
                return None
            now = self.clock()
            self.pending = {key: value for key, value in self.pending.items() if value['expires'] > now}
            key = (peer, epoch, request)
            if kind == 'server_menu_get':
                return {'type': 'server_menu', 'data': dict(request_id=request,
                    machine_id=self.machine_id, actions=self.registry.menu(peer))}
            if kind == 'server_history_get':
                seen, rows = set(), []
                for row in reversed(self.history):
                    if row['peer'] == peer and row['state'] == 'finished' and row['request_id'] not in seen:
                        seen.add(row['request_id'])
                        rows.append({field: row[field] for field in
                            ('request_id', 'action_id', 'status', 'exit_code', 'duration_ms') if field in row})
                    if len(rows) == 50:
                        break
                return {'type': 'server_history', 'data': dict(request_id=request,
                    machine_id=self.machine_id, runs=rows)}
            if kind == 'server_action_cancel':
                self.pending.pop(key, None)
                if self.active and self.active[:3] == key:
                    self.active[3].set()
                return self._result(peer, request, status='cancelled')
            action_id = data.get('action_id', '')
            try:
                if kind == 'server_action_prepare':
                    if type(action_id) is not str or type(data['action_hash']) is not str:
                        raise ActionError('Invalid action')
                    row = self.registry.action(peer, action_id)
                    if not hmac.compare_digest(row['hash'], data['action_hash']):
                        return self._result(peer, request, action_id, 'stale_action')
                    choice = data.get('choice_index')
                    if row['choices']:
                        if type(choice) is not int or not 0 <= choice < len(row['choices']):
                            raise ActionError('Invalid choice')
                    elif 'choice_index' in data:
                        raise ActionError('Unexpected choice')
                    pairing._server_key(entry.get('server_key'))
                    if len(self.pending) >= 128 or sum(k[0] == peer for k in self.pending) >= 4 or key in self.pending:
                        return self._result(peer, request, action_id, 'busy')
                    expires = int((now + 30) * 1000)
                    challenge = '\n'.join(('beamer-server-v2', self.machine_id, peer, epoch,
                        request, action_id, row['hash'], str(choice) if choice is not None else '-',
                        str(expires), pairing._b64(os.urandom(32)))).encode('ascii')
                    self.pending[key] = dict(row=row, choice=choice, challenge=challenge,
                        expires=expires / 1000, authority=entry['server_key'])
                    return {'type': 'server_action_challenge', 'data': dict(request_id=request,
                        action_id=action_id, action_hash=row['hash'], challenge=pairing._b64(challenge), expires_at=expires)}
                pending = self.pending.pop(key, None)
                if pending is None or pending['authority'] != entry.get('server_key'):
                    raise ActionError('No live confirmation')
                row, action_id = pending['row'], pending['row']['id']
                if self.registry.action(peer, action_id)['hash'] != row['hash']:
                    return self._result(peer, request, action_id, 'stale_action')
                authority = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),
                    pairing._server_key(entry['server_key']))
                signature = pairing._unb64(data['signature'])
                if not 8 <= len(signature) <= 80 or pairing._b64(signature) != data['signature']:
                    raise ActionError('Invalid signature')
                authority.verify(signature, pending['challenge'], ec.ECDSA(hashes.SHA256()))
                if self.worker and self.worker.is_alive() or self.cooldowns.get((peer, action_id), 0) > now:
                    return self._result(peer, request, action_id, 'busy')
                with guard():
                    if not live():
                        raise ActionError('Pairing revoked')
                    metadata = dict(set_id=_journal_id('actions'), action_id=_journal_id(action_id), content_hash=row['hash'],
                        revision=1, collection_revision=1, route_generation=0, target_ids=[self.machine_id])
                    if self.journal.reserve_run(peer, _journal_id(request), metadata) != 'reserved':
                        raise ActionError('Run already reserved')
                    self._audit(dict(state='started', peer=peer, request_id=request,
                        action_id=action_id, action_hash=row['hash'], status='started'))
                cancel = threading.Event()
                self.active = (*key, cancel)
                self.cooldowns[(peer, action_id)] = now + row['cooldown']
                self.worker = threading.Thread(target=self._execute,
                    args=(peer, epoch, request, pending, cancel, live, post, guard),
                    name='beamerd-action', daemon=False)
                self.worker.start()
                return None
            except (ActionError, ValueError, TypeError, InvalidSignature, ExecutionStoreError, pairing.PairingError):
                self._audit(dict(state='rejected', peer=peer, request_id=request,
                    action_id=action_id, status='permission_denied'))
                return self._result(peer, request, action_id)

    def _execute(self, peer, epoch, request, pending, cancel, live, post, guard):
        row = pending['row']
        process, status, exit_code = None, 'permission_denied', None
        started, output_size, digest = time.monotonic(), 0, hashlib.sha256()
        try:
            with guard():
                if (not live() or cancel.is_set() or pending['expires'] <= self.clock()
                        or self.registry.action(peer, row['id'])['hash'] != row['hash']):
                    raise ActionError('Authority expired')
                executable, current_hash = _program(row['argv'][0])
                if current_hash != row['executable_sha256']:
                    raise ActionError('Executor changed')
                choice = pending['choice']
                argv = [arg.replace('{choice}', row['choices'][choice]) if choice is not None else arg for arg in row['argv']]
                if self.journal.reserve_step(peer, _journal_id(request), 0, 'server') != 'reserved':
                    raise ActionError('Execution not reserved')
                process = subprocess.Popen(argv, shell=False, cwd='/',
                    env={'PATH': '/usr/bin:/bin', 'HOME': '/', 'LANG': 'C'},
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    start_new_session=True)
            status = 'failure'
            os.set_blocking(process.stdout.fileno(), False)
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    if cancel.is_set() or not live():
                        status = 'cancelled'
                        break
                    if time.monotonic() - started >= row['timeout']:
                        break
                    for _, _ in selector.select(0.025):
                        chunk = os.read(process.stdout.fileno(), 8192)
                        if chunk:
                            output_size += len(chunk)
                            digest.update(chunk)
                        else:
                            selector.unregister(process.stdout)
                    if output_size > MAX_OUTPUT:
                        break
                    if process.poll() is not None and not selector.get_map():
                        status = 'success' if process.returncode == 0 else 'failure'
                        break
        except (OSError, ActionError, ExecutionStoreError):
            status = 'failure' if process else 'permission_denied'
        finally:
            if process is not None:
                # Kill the group even if its parent exited and a child retained stdout.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                process.stdout.close()
                exit_code = process.returncode
            duration = int((time.monotonic() - started) * 1000)
            with self.lock:
                if process is not None:
                    self.journal.complete_step(peer, _journal_id(request), 0, status)
                status = self.journal.finish_run(peer, _journal_id(request), status)
                self._audit(dict(state='finished', peer=peer, request_id=request,
                    action_id=row['id'], action_hash=row['hash'], status=status,
                    exit_code=exit_code, duration_ms=duration,
                    output_bytes=output_size, output_sha256=digest.hexdigest()))
                self.active = None
            if live():
                post(self._result(peer, request, row['id'], status, exit_code=exit_code, duration_ms=duration))

    def reload(self, registry):
        with self.lock:
            self.registry = registry
            self.pending.clear()
            if self.active:
                self.active[3].set()

    def wait(self, timeout=3):
        worker = self.worker
        if worker:
            worker.join(timeout)
        return worker is None or not worker.is_alive()

    def close(self):
        with self.lock:
            self.closed = True
            self.pending.clear()
            if self.active:
                self.active[3].set()
        self.wait(65)
        self.journal.close()
