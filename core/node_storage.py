"""Node authority survives preference rollback; no GUI or platform imports."""

import copy
import base64
import json
import os
from pathlib import Path
import secrets
import tempfile


def authority_path(path):
    return Path(path).with_name('node-authority.json')


def _recovery_path(path):
    return Path(path).with_name('node-recovery-pending.json')


def _read(path):
    value = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('The settings document must be an object')
    return value


def _revocations(value):
    from .node_mode import _machine_id
    if (not isinstance(value, dict)
            or any(not _machine_id(peer) or type(generation) is not int or generation < 1
                   for peer, generation in value.items())):
        raise ValueError('The local management revocations need recovery')
    return dict(value)


def _authority(path):
    marker = authority_path(path)
    if not marker.exists():
        return {'revocations': {}, 'child_revocations': {}, 'permissions': [], 'checkpoint': None}
    saved = _read(marker)
    if set(saved) == {'schema', 'revocations'} and type(saved['schema']) is int and saved['schema'] == 1:
        return {'revocations': _revocations(saved['revocations']), 'child_revocations': {}, 'permissions': [], 'checkpoint': None}
    expected = {'schema', 'revocations', 'child_revocations', 'permissions'}
    if saved.get('schema') == 3:
        expected.add('checkpoint')
    if (set(saved) != expected or type(saved['schema']) is not int or saved['schema'] not in (2, 3)
            or saved.get('checkpoint') is not None and not isinstance(saved['checkpoint'], dict)):
        raise ValueError('The local management authority needs a newer Beamer')
    return {'revocations': _revocations(saved['revocations']),
            'child_revocations': _revocations(saved['child_revocations']),
            'permissions': _permissions(saved['permissions']), 'checkpoint': saved.get('checkpoint')}


def _checkpoint(value):
    if not any(key in value for key in ('node_mode', 'node_children', 'node_proposals')):
        return None
    def record(item):
        return {key: copy.deepcopy(part) for key, part in item.items() if key != 'snapshot'} if isinstance(item, dict) else item
    children = value.get('node_children', {})
    return {'machine_id': value.get('machine_id'), 'node_mode': record(value.get('node_mode')),
            'node_children': {peer: record(child) for peer, child in children.items()} if isinstance(children, dict) else children,
            'node_proposals': copy.deepcopy(value.get('node_proposals', {}))}


def _permissions(value):
    from .node_mode import PERMISSIONS
    if (not isinstance(value, list) or any(not isinstance(item, str) for item in value)
            or len(value) != len(set(value)) or not set(value) <= PERMISSIONS):
        raise ValueError('The local permission revocations need recovery')
    return sorted(value)


def recovery_pending(path):
    return _recovery_path(path).exists()


def read_document(path):
    if _recovery_path(path).exists():
        raise ValueError('Local Node recovery was interrupted; remote authority remains stopped')
    value = _read(path)
    authority = _authority(path)
    if authority['checkpoint'] is not None and authority['checkpoint'] != _checkpoint(value):
        raise ValueError('The saved preferences predate the last local Node lifecycle change')
    for key, field in (('revocations', 'node_revocations'), ('child_revocations', 'node_child_revocations')):
        revocations = _revocations(value.get(field, {}))
        for peer, generation in authority[key].items():
            revocations[peer] = max(revocations.get(peer, 0), generation)
        if revocations:
            value[field] = revocations
    permissions = sorted(set(_permissions(value.get('node_revoked_permissions', []))) | set(authority['permissions']))
    if permissions or 'node_revoked_permissions' in value:
        value['node_revoked_permissions'] = permissions
    return value


def startup_role(path):
    from .node_mode import runtime_role
    path = Path(path)
    try:
        if _recovery_path(path).exists():
            return 'recovery'
        if not path.exists():
            _authority(path)
            return 'recovery' if authority_path(path).exists() else 'full'
        return runtime_role(read_document(path))
    except (OSError, ValueError, TypeError):
        return 'recovery'


def validate_document(value):
    from .node_mode import load_record
    load_record(value)
    return value


def guarded_write(path, value, before=None):
    from .node_mode import ensure_writable
    if before is None:
        before = read_document(path) if Path(path).exists() else {}
    ensure_writable(before, value)
    validate_document(value)


def transaction(path, transform, *, local_grants=()):
    """The caller holds its platform store lock. Only local lifecycle code uses this path."""
    before = read_document(path)
    staged = transform(copy.deepcopy(before))
    validate_document(staged)
    return write_document(path, staged, local_grants=local_grants)


def _atomic_write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix='.node-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != 'nt':
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_document(path, value, *, local_grants=()):
    """Persist revocation first: a failed preference write cannot revive old management."""
    path = Path(path)
    value = copy.deepcopy(value)
    authority = _authority(path)
    previous = copy.deepcopy(authority)
    for key, field in (('revocations', 'node_revocations'), ('child_revocations', 'node_child_revocations')):
        incoming = _revocations(value.get(field, {}))
        for peer, generation in incoming.items():
            authority[key][peer] = max(authority[key].get(peer, 0), generation)
        if authority[key]:
            value[field] = authority[key]
    grants = _permissions(list(local_grants))
    permissions = (set(authority['permissions']) | set(_permissions(value.get('node_revoked_permissions', [])))) - set(grants)
    authority['permissions'] = sorted(permissions)
    if permissions or 'node_revoked_permissions' in value:
        value['node_revoked_permissions'] = sorted(permissions)
    authority['checkpoint'] = _checkpoint(value)
    old_record = (previous.get('checkpoint') or {}).get('node_mode') or {}
    new_record = (authority.get('checkpoint') or {}).get('node_mode') or {}
    revoke_first = (authority['revocations'] != previous['revocations']
                    or authority['child_revocations'] != previous['child_revocations']
                    or bool(set(authority['permissions']) - set(previous['permissions']))
                    or new_record.get('paused') is True and old_record.get('paused') is False)
    journal = any(authority.values()) or authority_path(path).exists()
    if journal and revoke_first:
        _atomic_write(authority_path(path), {'schema': 3, **authority})
    _atomic_write(path, value)
    if journal and not revoke_first:
        _atomic_write(authority_path(path), {'schema': 3, **authority})
    return value


def keep_copy(source, content=None):
    source = Path(source)
    if content is None:
        content = source.read_bytes()
    for kept in source.parent.glob(source.stem + '.node-recovery-*.json'):
        try:
            if kept.read_bytes() == content:
                return
        except OSError:
            continue
    backup = source.with_name(source.stem + '.node-recovery-' + secrets.token_hex(8) + '.json')
    descriptor = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'wb') as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())


def recover_document(path):
    """Explicit local defaults: preserve corrupt files and revoke unknown identities offline."""
    from . import node_mode
    path = Path(path)
    sources = {source: source.read_bytes() for source in (path, authority_path(path)) if source.exists()}
    try:
        current = _read(path)
    except (ValueError, OSError):
        current = {}
    try:
        authority = _authority(path)
    except (ValueError, OSError):
        authority = {'revocations': {}, 'child_revocations': {}, 'permissions': [], 'checkpoint': None}
    recovered = node_mode.recover_full(current, local_consent=True)
    recovered['machine_id'] = base64.urlsafe_b64encode(secrets.token_bytes(16)).decode('ascii').rstrip('=')
    _atomic_write(_recovery_path(path), {'schema': 1})
    for source, held in sources.items():
        keep_copy(source, held)
    for field, key in (('node_revocations', 'revocations'), ('node_child_revocations', 'child_revocations')):
        for peer, generation in recovered.get(field, {}).items():
            authority[key][peer] = max(authority[key].get(peer, 0), generation)
        recovered[field] = authority[key]
    authority['permissions'] = sorted(node_mode.PERMISSIONS)
    recovered['node_revoked_permissions'] = authority['permissions']
    authority['checkpoint'] = _checkpoint(recovered)
    _atomic_write(path, recovered)
    _atomic_write(authority_path(path), {'schema': 3, **authority})
    _recovery_path(path).unlink()
    return recovered
