"""Local-only review facts shared by the desktop Beam settings pages."""

from . import beam
from .beam_editor import FlowEditor
from .beam_store import _binding_requirements
import json


def required_bindings(action):
    action = beam.validate_action(action, allow_empty=True)
    requirements = _binding_requirements(action)
    if any(len(kinds) != 1 for kinds in requirements.values()):
        raise beam.BeamError('A local slot cannot bind different object kinds')
    return {slot: next(iter(kinds)) for slot, kinds in sorted(requirements.items())}


def capture_run_review(store, set_id, action_id):
    snapshot = store.owner_snapshot()
    record = next((item for item in snapshot['actions']
                   if item['set_id'] == set_id and item['action_id'] == action_id), None)
    if record is None or not record['enabled'] or not record['reviewed']:
        raise beam.BeamError('Choose an enabled, locally reviewed action')
    if record['missing_bindings']:
        raise beam.BeamError('Bind every required local slot before running')
    return {
        'set_id': set_id, 'action_id': action_id,
        'revision': record['revision'], 'content_hash': record['content_hash'],
        'collection_revision': snapshot['collection_revision'],
    }


def matches_run_review(store, review):
    if type(review) is not dict or set(review) != {
            'set_id', 'action_id', 'revision', 'content_hash', 'collection_revision'}:
        return False
    snapshot = store.owner_snapshot()
    if snapshot['collection_revision'] != review['collection_revision']:
        return False
    record = next((item for item in snapshot['actions']
                   if item['set_id'] == review['set_id'] and item['action_id'] == review['action_id']), None)
    if record is None or not record['enabled'] or not record['reviewed']:
        return False
    return (record['revision'] == review['revision']
            and record['content_hash'] == review['content_hash'])


def owner_grants(store):
    return store.owner_peer_grants()


def review_report(action, bindings, *, content_hash=None, revision=None):
    clean = beam.validate_action(action)
    rows = [FlowEditor(clean).summary(), 'Complete action data:',
            json.dumps(clean, ensure_ascii=False, indent=2, sort_keys=True),
            'Local bindings:']
    rows.extend(f"{slot} · {value['kind']} · {value['label']} · {value['identity']}"
                for slot, value in sorted(bindings.items()))
    if not bindings:
        rows.append('None required')
    if revision is not None:
        rows.append(f'Revision: {revision}')
    if content_hash is not None:
        rows.append(f'Content SHA-256: {content_hash}')
    return '\n'.join(rows)
