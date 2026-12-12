"""Strict, optional Beam namespace. Transport authentication is job 4, not a parser property."""

import copy
import json
import re

from . import beam, protocol
from .i18n import N_

CAPABILITY = 'beam_v1'
FLOW_CAPABILITY = 'beam_flows_v1'
REQUEST_TYPES = frozenset(('beam_menu_get', 'beam_edit_get', 'beam_put', 'beam_delete', 'beam_invoke', 'beam_cancel'))
RESPONSE_TYPES = frozenset(('beam_menu', 'beam_edit', 'beam_result', 'beam_invoke_result', 'beam_changed'))
TYPES = REQUEST_TYPES | RESPONSE_TYPES
MUTATION_STATUSES = ('applied', 'draft_saved', 'conflict', 'permission_denied', 'not_found',
                     'unsupported_schema', 'invalid_action', 'invalid_operation', 'busy', 'snapshot_changed')
RUN_STATUSES = ('permission_denied', 'not_found', 'stale_action', 'unsupported_context',
                'busy', 'cancelled', 'indeterminate', 'success', 'failure', 'confirmation_required')
STATUSES = tuple(dict.fromkeys(MUTATION_STATUSES + RUN_STATUSES))


def oversized_namespace(raw):
    """Classify top-level type without decoding a potentially large clipboard/file body."""
    if len(raw) <= beam.MAX_FRAME_BYTES:
        return False
    depth, offset = 0, 0
    while offset < len(raw):
        byte = raw[offset]
        if byte in (123, 91):
            depth += 1
        elif byte in (125, 93):
            depth -= 1
        elif byte == 34:
            start = offset
            offset += 1
            while offset < len(raw):
                quote = raw.find(b'"', offset)
                if quote < 0:
                    return False
                back = quote - 1
                while back > start and raw[back] == 92:
                    back -= 1
                offset = quote
                if (quote - back - 1) % 2 == 0:
                    break
                offset += 1
            end = offset + 1
            if depth == 1 and end - start <= 32:
                try:
                    key = json.loads(raw[start:end])
                except (ValueError, UnicodeError):
                    return False
                cursor = end
                while cursor < len(raw) and raw[cursor] in b' \t\r\n':
                    cursor += 1
                if key == 'type' and raw[cursor:cursor + 1] == b':':
                    cursor += 1
                    while cursor < len(raw) and raw[cursor] in b' \t\r\n':
                        cursor += 1
                    if raw[cursor:cursor + 1] == b'"':
                        cursor += 1
                        prefix = []
                        for expected in b'beam_':
                            if cursor >= len(raw):
                                break
                            value = raw[cursor]
                            cursor += 1
                            if value == 92 and raw[cursor:cursor + 1] == b'u':
                                try:
                                    value = int(raw[cursor + 1:cursor + 5], 16)
                                except ValueError:
                                    break
                                cursor += 5
                            if value != expected:
                                break
                            prefix.append(value)
                        if len(prefix) == 5:
                            return True
        offset += 1
    return False


def capability_offer(base, peer_caps, platform, *, enabled=False, flows=False):
    """Keep every base capability; old readers ignore the bounded handshake extension."""
    result = list(base)
    beam.require(len(result) <= protocol.MAX_EXTENDED_CAPS and len(set(result)) == len(result), N_('Invalid base capability budget'))
    if not enabled or platform not in protocol.PLATFORMS or (peer_caps is not None and not supports_beam(peer_caps)):
        return result
    cap = FLOW_CAPABILITY if flows and (peer_caps is None or FLOW_CAPABILITY in peer_caps) else CAPABILITY
    result = [item for item in result if item not in (CAPABILITY, FLOW_CAPABILITY)]
    return protocol.offer_capability(result, cap)


def supports_beam(caps):
    return CAPABILITY in caps or FLOW_CAPABILITY in caps


def negotiated_capability(own_caps, peer_caps):
    """A FLOW offer includes A even when the other side advertises only the A tag."""
    if not supports_beam(own_caps) or not supports_beam(peer_caps):
        return None
    return FLOW_CAPABILITY if FLOW_CAPABILITY in own_caps and FLOW_CAPABILITY in peer_caps else CAPABILITY


def _hash(value):
    beam.require(type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value) is not None, N_('Invalid content hash'))


def _bool(value):
    beam.require(type(value) is bool, N_('Invalid boolean'))


def _rows(rows):
    beam.require(type(rows) is list and len(rows) <= 64, N_('Menu page is too large'))
    seen, shapes = set(), set()
    for row in rows:
        beam.fields(row, ('action_id', 'revision', 'content_hash', 'shape', 'label', 'available', 'confirmation_required', 'requires_flows'))
        beam.identifier(row['action_id']); beam.integer(row['revision']); _hash(row['content_hash'])
        beam.text(row['label']); beam.require(type(row['shape']) is str and row['shape'] in beam.SHAPES, N_('Invalid shape'))
        beam.require(row['action_id'] not in seen and row['shape'] not in shapes, N_('Duplicate menu mapping'))
        seen.add(row['action_id']); shapes.add(row['shape'])
        for field in ('available', 'confirmation_required', 'requires_flows'):
            _bool(row[field])


def _validate(message, direction, owner_id):
    beam.canonical(message, beam.MAX_FRAME_BYTES)
    beam.fields(message, ('type', 'data'))
    kind, data = message['type'], message['data']
    allowed = REQUEST_TYPES if direction == 'to_owner' else RESPONSE_TYPES if direction == 'from_owner' else TYPES
    beam.require(direction in (None, 'to_owner', 'from_owner') and type(kind) is str and kind in allowed, N_('Invalid message direction/type'))
    beam.require(isinstance(data, dict), N_('Invalid message body'))
    common = ('owner_id',) if kind == 'beam_changed' else ('owner_id', 'request_id')
    beam.machine(data.get('owner_id'))
    beam.require(owner_id is None or owner_id == data['owner_id'], N_('Wrong destination'))
    if kind != 'beam_changed':
        beam.identifier(data.get('request_id'))
    if kind in ('beam_menu_get', 'beam_edit_get'):
        if kind == 'beam_menu_get':
            beam.fields(data, common + ('set_id',), ('offset', 'collection_revision'))
            if data['set_id'] is not None:
                beam.identifier(data['set_id'])
            beam.require(('offset' in data) == ('collection_revision' in data), N_("Menu page needs a saved snapshot"))
            if 'offset' in data:
                beam.integer(data['offset'], 0, 63); beam.integer(data['collection_revision'])
        else:
            beam.fields(data, common + ('set_id', 'action_id'))
    elif kind == 'beam_menu':
        beam.fields(data, common + ('set_id', 'collection_revision', 'entries', 'deleted', 'next_offset'))
        _rows(data['entries'])
        beam.require(type(data['deleted']) is list and len(data['deleted']) <= 64, N_('Too many tombstones'))
        seen = set()
        for item in data['deleted']:
            beam.fields(item, ('action_id', 'revision')); beam.identifier(item['action_id']); beam.integer(item['revision'])
            beam.require(item['action_id'] not in seen, N_('Duplicate tombstone')); seen.add(item['action_id'])
        beam.require(not seen.intersection(row['action_id'] for row in data['entries']), N_('Live and deleted action'))
        if data['next_offset'] is not None:
            beam.integer(data['next_offset'], 1, 63)
    elif kind in ('beam_edit', 'beam_put'):
        if kind == 'beam_put':
            beam.fields(data, common + ('operation_id', 'set_id', 'action_id', 'base_revision', 'base_collection_revision', 'shape', 'action'))
            beam.identifier(data['operation_id']); beam.integer(data['base_revision'], 0); beam.integer(data['base_collection_revision'])
        else:
            beam.fields(data, common + ('set_id', 'action_id', 'revision', 'collection_revision', 'shape', 'action', 'content_hash'))
            beam.integer(data['revision']); _hash(data['content_hash'])
        beam.require(type(data['shape']) is str and data['shape'] in beam.SHAPES, N_('Invalid shape'))
        beam.validate_action(data['action'])
    elif kind == 'beam_delete':
        beam.fields(data, common + ('operation_id', 'set_id', 'action_id', 'base_revision', 'base_collection_revision'))
        beam.identifier(data['operation_id']); beam.integer(data['base_revision']); beam.integer(data['base_collection_revision'])
    elif kind == 'beam_result':
        beam.fields(data, common + ('operation_id', 'collection_revision', 'status'), ('action_id', 'revision'))
        beam.identifier(data['operation_id'])
        if 'revision' in data:
            beam.integer(data['revision'], 0)
        beam.require(type(data['status']) is str and data['status'] in MUTATION_STATUSES, N_('Unknown mutation result'))
    elif kind == 'beam_invoke':
        beam.fields(data, common + ('set_id', 'action_id', 'revision', 'collection_revision', 'content_hash', 'run_id', 'route_generation'))
        beam.integer(data['revision']); _hash(data['content_hash']); beam.integer(data['route_generation'], 0)
        beam.identifier(data['run_id'])
    elif kind == 'beam_invoke_result':
        beam.fields(data, common + ('run_id', 'status'))
        beam.identifier(data['run_id']); beam.require(type(data['status']) is str and data['status'] in RUN_STATUSES, N_('Unknown run result'))
    elif kind == 'beam_cancel':
        beam.fields(data, common + ('run_id',)); beam.identifier(data['run_id'])
    elif kind == 'beam_changed':
        beam.fields(data, common + ('set_id', 'collection_revision'))
    if 'set_id' in data:
        if kind != 'beam_menu_get' or data['set_id'] is not None:
            beam.identifier(data['set_id'])
    if 'action_id' in data:
        beam.identifier(data['action_id'])
    if 'collection_revision' in data:
        beam.integer(data['collection_revision'])
    return copy.deepcopy(message)


def read(message, *, direction=None, owner_id=None):
    try:
        return _validate(message, direction, owner_id)
    except (ValueError, TypeError, KeyError, UnicodeError, OverflowError, RecursionError):
        return None


def parse(raw, **kwargs):
    try:
        return read(beam.parse_json(raw, beam.MAX_FRAME_BYTES), **kwargs)
    except beam.BeamError:
        return None


def message(kind, data):
    result = read({'type': kind, 'data': data})
    if result is None:
        raise beam.BeamError(N_('Invalid Beam message'))
    return result
