"""Strict portable Beamer Flow import/export; drafts remain local and disabled."""

from dataclasses import dataclass
import copy
import hashlib
import uuid

from . import beam
from .beam_editor import FlowEditor
from .beam_flow_schema import SCHEMA
from .beam_store import StoreError

MAX_FLOW_BYTES = 32 * 1024
_FLOW_FIELDS = frozenset(SCHEMA['properties'])


class FlowFormatError(ValueError):
    """The portable file is malformed, unsupported or unsafe to apply."""


@dataclass(frozen=True)
class FlowImportPreview:
    """Validated portable content and unverified attribution, ready for local review."""

    action: dict
    creator: str | None
    licence: str | None
    content_hash: str
    duplicate_action_ids: tuple[str, ...] = ()
    rows: tuple = ()


def schema():
    """Return the bundled v1 schema; it has no remote references or assets."""
    return copy.deepcopy(SCHEMA)


def _plain_metadata(value, maximum, field):
    if type(value) is not str:
        raise FlowFormatError(f'Invalid {field} metadata')
    try:
        return beam.text(value, maximum, empty=True)
    except beam.BeamError:
        raise FlowFormatError(f'Invalid {field} metadata') from None


def _body_hash(action):
    return hashlib.sha256(beam.canonical(action)).hexdigest()


def _duplicates(store, digest):
    if store is None:
        return ()
    snapshot = store.owner_snapshot()
    found = []
    for item in snapshot['actions'] + snapshot['drafts']:
        action = item.get('action')
        if type(action) is dict and _body_hash(action) == digest:
            action_id = item.get('action_id')
            if type(action_id) is str and action_id not in found:
                found.append(action_id)
    return tuple(found)


def preview_flow(raw, *, store=None):
    """Parse and validate the whole portable file without changing local state."""
    try:
        value = beam.parse_json(raw, MAX_FLOW_BYTES)
        if type(value) is not dict or not set(value) <= _FLOW_FIELDS:
            raise FlowFormatError('Unknown or invalid Beamer Flow property')
        if not {'format', 'version', 'name', 'steps'} <= set(value):
            raise FlowFormatError('Missing Beamer Flow property')
        if value['format'] != 'beamer-flow' or type(value['version']) is not int or value['version'] != 1:
            raise FlowFormatError('Unsupported Beamer Flow format or version')
        action = beam.validate_action({
            'version': value['version'], 'name': value['name'], 'steps': value['steps']})
        creator = _plain_metadata(value['creator'], 64, 'creator') if 'creator' in value else None
        licence = _plain_metadata(value['licence'], 128, 'licence') if 'licence' in value else None
        digest = _body_hash(action)
        rows = tuple(FlowEditor(action).rows())
        return FlowImportPreview(copy.deepcopy(action), creator, licence, digest,
                                _duplicates(store, digest), rows)
    except FlowFormatError:
        raise
    except (beam.BeamError, TypeError, ValueError, UnicodeError, RecursionError, OverflowError,
            KeyError, AttributeError, StoreError):
        raise FlowFormatError('Invalid or unsupported Beamer Flow') from None


def _sensitive_fields(items, path='steps'):
    found = []
    for index, step in enumerate(items):
        step_path = f'{path}[{index}]'
        if step['kind'] == 'text':
            found.append({'path': f'{step_path}.text', 'kind': 'literal_text', 'value': step['text']})
        elif step['kind'] == 'open_url':
            found.append({'path': f'{step_path}.url', 'kind': 'https_url', 'value': step['url']})
        elif step['kind'] == 'if':
            found.extend(_sensitive_fields(step['then'], f'{step_path}.then'))
            found.extend(_sensitive_fields(step['else'], f'{step_path}.else'))
    return found


def sensitive_review(action):
    """Return the exact literal text and URLs that explicit export would include."""
    try:
        clean = beam.validate_action(action)
    except (beam.BeamError, TypeError, ValueError):
        raise FlowFormatError('Invalid Beamer Flow action') from None
    return tuple(_sensitive_fields(clean['steps']))


def export_flow(action, *, creator=None, licence=None, include_sensitive=False, **unapproved):
    """Create a portable allow-listed flow, or return None when review is required."""
    if unapproved:
        raise FlowFormatError('Unsupported export metadata')
    if type(include_sensitive) is not bool:
        raise FlowFormatError('Sensitive export choice must be explicit')
    try:
        clean = beam.validate_action(action)
        value = {'format': 'beamer-flow', 'version': 1,
                 'name': clean['name'], 'steps': clean['steps']}
        if creator is not None:
            value['creator'] = _plain_metadata(creator, 64, 'creator')
        if licence is not None:
            value['licence'] = _plain_metadata(licence, 128, 'licence')
        if _sensitive_fields(clean['steps']) and not include_sensitive:
            return None
        return beam.canonical(value, MAX_FLOW_BYTES)
    except FlowFormatError:
        raise
    except (beam.BeamError, TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
        raise FlowFormatError('Invalid Beamer Flow action') from None


def apply_import(store, set_id, shape, preview):
    """Apply an accepted preview as a new local draft; never approve or replace an action."""
    if not isinstance(preview, FlowImportPreview):
        raise FlowFormatError('A validated import preview is required')
    try:
        action = beam.validate_action(preview.action)
        digest = _body_hash(action)
        if digest != preview.content_hash:
            raise FlowFormatError('Import preview changed; parse the file again')
        return store.local_put(
            set_id, str(uuid.uuid4()), shape, action,
            base_revision=0, base_collection_revision=store.collection_revision,
            bindings={}, must_be_new=True)
    except FlowFormatError:
        raise
    except (beam.BeamError, StoreError, TypeError, ValueError, AttributeError):
        raise FlowFormatError('Could not create a local import draft') from None
