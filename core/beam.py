"""Computer-owned Beam data contract. No input, network or platform execution."""

import hashlib
import json
import math
import re
import unicodedata
from urllib.parse import urlsplit

from .i18n import N_
from .keytable import SPEC_NAMES
from .phone_layout import valid_machine_id, validate_uuid

MAX_REVISION = 2**53 - 1
MAX_ACTION_BYTES = 32 * 1024
MAX_FRAME_BYTES = 64 * 1024
MAX_DEPTH = 24
SHAPES = ('circle', 'tick', 'z', 'm', 'w', 's', 'arrowLeft', 'arrowRight', 'arrowUp', 'arrowDown')
BEAMER_ACTIONS = ('return_home', 'show_action_list', 'pause_crossing_feedback', 'resume_crossing_feedback')
MODIFIERS = ('primary', 'cmd', 'ctrl', 'alt', 'shift')


class BeamError(ValueError):
    pass


def require(test, reason):
    if not test:
        raise BeamError(reason)


def fields(value, required, optional=()):
    require(isinstance(value, dict) and not getattr(value, 'malformed', False), N_('Expected an object'))
    require(set(required) <= set(value) <= set(required) | set(optional), N_('Missing or unknown property'))


def text(value, maximum=64, *, empty=False):
    require(isinstance(value, str), N_('Invalid text length'))
    value = str(value)
    require((empty or bool(value)) and len(value) <= maximum, N_('Invalid text length'))
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise BeamError(N_('Invalid Unicode')) from None
    require(all(not unicodedata.category(c).startswith('C') for c in value), N_('Expected plain text'))
    return value


def integer(value, minimum=1, maximum=MAX_REVISION):
    require(type(value) is int and minimum <= value <= maximum, N_('Invalid integer'))
    return value


def identifier(value):
    try:
        return validate_uuid(value, 'id')
    except ValueError:
        raise BeamError(N_('Invalid UUID')) from None


def machine(value):
    require(valid_machine_id(value), N_("Invalid computer identity"))
    return value


def slot(value):
    require(type(value) is str and re.fullmatch(r'[a-z][a-z0-9_]{0,47}', value) is not None, N_('Invalid binding slot'))


def _tree(value, depth=0):
    require(depth <= MAX_DEPTH, N_('JSON nesting limit exceeded'))
    if isinstance(value, dict):
        require(not getattr(value, 'malformed', False), N_('Malformed JSON'))
        for key, item in value.items():
            require(isinstance(key, str), N_('Non-string property'))
            key.encode('utf-8')
            _tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _tree(item, depth + 1)
    elif isinstance(value, str):
        value.encode('utf-8')
    else:
        require(value is None or type(value) in (bool, int, float), N_('Not JSON data'))
        if type(value) in (int, float):
            require(math.isfinite(value), N_('Non-finite number'))


def canonical(value, limit=MAX_ACTION_BYTES):
    try:
        _tree(value)
        data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
        raise BeamError(N_('Invalid JSON data')) from None
    require(len(data) <= limit, N_('Data exceeds byte limit'))
    return data


def parse_json(raw, limit=MAX_ACTION_BYTES):
    require(type(raw) is bytes and len(raw) <= limit and not raw.startswith(b'\xef\xbb\xbf'), N_('Invalid JSON bytes'))

    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, N_('Duplicate property'))
            result[key] = value
        return result

    def invalid(_):
        raise BeamError(N_('Non-finite JSON'))

    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=invalid)
        canonical(value, limit)
        return value
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
        raise BeamError(N_('Invalid JSON bytes')) from None


def _key(value):
    require(type(value) is str, N_('Invalid key'))
    require(value in SPEC_NAMES or (len(value) == 1 and not value.isspace()
            and not unicodedata.category(value).startswith('C')), N_('Unknown key'))


def _condition(value):
    fields(value, ('kind', 'is'), ('end', 'spans_midnight'))
    kind = value['kind']
    require(type(kind) is str, N_('Invalid condition'))
    if kind in ('machine', 'frontmost_app'):
        fields(value, ('kind', 'is')); slot(value['is'])
    elif kind == 'last_result':
        fields(value, ('kind', 'is')); require(value['is'] in ('success', 'failure'), N_('Invalid result'))
    elif kind == 'local_time':
        fields(value, ('kind', 'is', 'end', 'spans_midnight'))
        start, end = integer(value['is'], 0, 1439), integer(value['end'], 0, 1439)
        require(type(value['spans_midnight']) is bool and start != end
                and value['spans_midnight'] == (start > end), N_('Ambiguous local time window'))
    else:
        raise BeamError(N_('Unsupported condition'))


def validate_action(value, *, allow_empty=False):
    # Native text fields may supply str subclasses; validate a detached plain JSON value.
    value = json.loads(canonical(value))
    fields(value, ('version', 'name', 'steps'))
    require(type(value['version']) is int and value['version'] == 1, N_('Unsupported action version'))
    text(value['name'])
    require(type(value['steps']) is list and (allow_empty or bool(value['steps'])), N_('Empty action'))
    budget = dict(nodes=0, waits=0, text=0)

    def steps(items, depth=0, continuation=False):
        require(type(items) is list, N_('Expected step array'))
        for index, step in enumerate(items):
            budget['nodes'] += 1
            require(budget['nodes'] <= 32, N_('An action can have at most 32 steps'))
            require(isinstance(step, dict) and type(step.get('kind')) is str, N_('Invalid step'))
            kind = step['kind']
            follows = continuation or index + 1 < len(items)
            if kind in ('key', 'chord'):
                fields(step, ('kind', 'key') + (('modifiers',) if kind == 'chord' else ()), ('app',))
                _key(step['key'])
                if kind == 'chord':
                    mods = step['modifiers']
                    require(type(mods) is list and len(mods) <= 5 and all(type(m) is str and m in MODIFIERS for m in mods)
                            and len(set(mods)) == len(mods), N_('Invalid modifiers'))
                    require(not ('primary' in mods and ('cmd' in mods or 'ctrl' in mods)), N_('Ambiguous primary modifier'))
                if 'app' in step:
                    slot(step['app'])
            elif kind == 'text':
                fields(step, ('kind', 'text'), ('app',))
                require(type(step['text']) is str and bool(step['text']), N_('Empty literal text'))
                budget['text'] += len(step['text'].encode('utf-8'))
                require(budget['text'] <= 4096, N_('Action text must fit within 4096 bytes'))
                if 'app' in step:
                    slot(step['app'])
            elif kind in ('open_app', 'open_file'):
                fields(step, ('kind', 'binding')); slot(step['binding'])
            elif kind == 'open_url':
                fields(step, ('kind', 'url')); text(step['url'], 4096)
                try:
                    url = urlsplit(step['url'])
                    require(url.scheme == 'https' and bool(url.hostname) and url.username is None
                            and url.password is None and '\\' not in step['url'] and ' ' not in step['url'], N_('HTTPS URL required'))
                    if url.port is not None:
                        integer(url.port, 1, 65535)
                except ValueError:
                    raise BeamError(N_('Invalid HTTPS URL')) from None
            elif kind == 'wait':
                fields(step, ('kind',), ('milliseconds', 'until', 'timeout_ms'))
                if 'milliseconds' in step:
                    fields(step, ('kind', 'milliseconds')); amount = integer(step['milliseconds'], 0, 5000)
                else:
                    fields(step, ('kind', 'until', 'timeout_ms')); _condition(step['until'])
                    amount = integer(step['timeout_ms'], 1, 5000)
                    require(step['until']['kind'] != 'last_result', N_('Cannot poll last result'))
                budget['waits'] += amount
                require(budget['waits'] <= 10000, N_('Total wait time cannot exceed 10 seconds'))
            elif kind in ('move', 'click'):
                if kind == 'click' and step.get('at') == 'anchor':
                    fields(step, ('kind', 'at', 'button', 'app'))
                else:
                    fields(step, ('kind', 'display', 'x', 'y', 'app') + (('button',) if kind == 'click' else ()))
                    slot(step['display'])
                    for axis in ('x', 'y'):
                        require(type(step[axis]) in (int, float) and math.isfinite(step[axis])
                                and abs(step[axis]) <= 1000000, N_('Invalid pointer position'))
                slot(step['app'])
                if kind == 'click':
                    require(step['button'] in ('left', 'right', 'middle'), N_('Unsupported click'))
            elif kind == 'switch_machine':
                fields(step, ('kind', 'machine')); slot(step['machine'])
                require(not follows, N_("Switch computer must be the last step"))
            elif kind == 'beamer':
                fields(step, ('kind', 'action')); require(step['action'] in BEAMER_ACTIONS, N_('Unknown Beamer action'))
                require(step['action'] != 'return_home' or not follows, N_('Return home must be the last step'))
            elif kind == 'if':
                fields(step, ('kind', 'condition', 'then', 'else'))
                require(depth < 4, N_('Branch depth exceeded')); _condition(step['condition'])
                require(step['condition']['kind'] != 'last_result' or index > 0, N_('No previous step result'))
                steps(step['then'], depth + 1, follows); steps(step['else'], depth + 1, follows)
            else:
                raise BeamError(N_('Unsupported step'))

    steps(value['steps'])
    return value


def needs_flows(action):
    return len(action['steps']) != 1 or action['steps'][0]['kind'] not in ('key', 'chord', 'beamer', 'switch_machine')


def content_hash(action, bindings=None):
    validate_action(action)
    return hashlib.sha256(canonical({'action': action, 'bindings': bindings or {}}, MAX_FRAME_BYTES)).hexdigest()
