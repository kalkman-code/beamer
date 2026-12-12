"""Bundled syntax schema; `beam.validate_action` is also mandatory for semantics."""

from .keytable import SPEC_NAMES

SCHEMA = {
    '$schema': 'https://json-schema.org/draft/2020-12/schema',
    'title': 'Beamer Flow v1',
    'description': ('Syntax allow-list for portable flows. Consumers must also apply the Beamer v1 semantic '
                    'validator for key names, URL parsing, UTF-8 byte budgets, tree limits, branch rules and '
                    'cross-node budgets.'),
    'type': 'object',
    'required': ['format', 'version', 'name', 'steps'],
    'properties': {
        'format': {'const': 'beamer-flow'},
        'version': {'const': 1},
        'name': {'type': 'string', 'minLength': 1, 'maxLength': 64},
        'creator': {'type': 'string', 'maxLength': 64},
        'licence': {'type': 'string', 'maxLength': 128},
        'steps': {'type': 'array', 'minItems': 1, 'items': {'$ref': '#/$defs/step'}},
    },
    'additionalProperties': False,
    '$defs': {
        'slot': {'type': 'string', 'pattern': '^[a-z][a-z0-9_]{0,47}$'},
        'keyName': {'anyOf': [
            {'enum': sorted(SPEC_NAMES)},
            {'type': 'string', 'minLength': 1, 'maxLength': 1, 'pattern': r'^\S$'},
        ]},
        'httpsUrl': {'type': 'string', 'minLength': 1, 'maxLength': 4096,
                     'pattern': r'^https://[^\s/@\\?#]+(?:[/?#][^\s\\]*)?$'},
        'coordinate': {'type': 'number', 'minimum': -1000000, 'maximum': 1000000},
        'condition': {
            'oneOf': [
                {'type': 'object', 'required': ['kind', 'is'], 'properties': {
                    'kind': {'const': 'machine'}, 'is': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
                {'type': 'object', 'required': ['kind', 'is'], 'properties': {
                    'kind': {'const': 'frontmost_app'}, 'is': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
                {'type': 'object', 'required': ['kind', 'is'], 'properties': {
                    'kind': {'const': 'last_result'}, 'is': {'enum': ['success', 'failure']}}, 'additionalProperties': False},
                {'type': 'object', 'required': ['kind', 'is', 'end', 'spans_midnight'], 'properties': {
                    'kind': {'const': 'local_time'}, 'is': {'type': 'integer', 'minimum': 0, 'maximum': 1439},
                    'end': {'type': 'integer', 'minimum': 0, 'maximum': 1439},
                    'spans_midnight': {'type': 'boolean'}}, 'additionalProperties': False},
            ]
        },
        'key': {'type': 'object', 'required': ['kind', 'key'], 'properties': {
            'kind': {'const': 'key'}, 'key': {'$ref': '#/$defs/keyName'},
            'app': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
        'chord': {'type': 'object', 'required': ['kind', 'key', 'modifiers'], 'properties': {
            'kind': {'const': 'chord'}, 'key': {'$ref': '#/$defs/keyName'},
            'modifiers': {'type': 'array', 'maxItems': 5, 'uniqueItems': True,
                          'items': {'enum': ['primary', 'cmd', 'ctrl', 'alt', 'shift']}},
            'app': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
        'text': {'type': 'object', 'required': ['kind', 'text'], 'properties': {
            'kind': {'const': 'text'}, 'text': {'type': 'string', 'minLength': 1, 'maxLength': 4096},
            'app': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
        'open_app': {'type': 'object', 'required': ['kind', 'binding'], 'properties': {
            'kind': {'const': 'open_app'}, 'binding': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
        'open_file': {'type': 'object', 'required': ['kind', 'binding'], 'properties': {
            'kind': {'const': 'open_file'}, 'binding': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
        'open_url': {'type': 'object', 'required': ['kind', 'url'], 'properties': {
            'kind': {'const': 'open_url'}, 'url': {'$ref': '#/$defs/httpsUrl'}}, 'additionalProperties': False},
        'wait': {'oneOf': [
            {'type': 'object', 'required': ['kind', 'milliseconds'], 'properties': {
                'kind': {'const': 'wait'}, 'milliseconds': {'type': 'integer', 'minimum': 0, 'maximum': 5000}},
                'additionalProperties': False},
            {'type': 'object', 'required': ['kind', 'until', 'timeout_ms'], 'properties': {
                'kind': {'const': 'wait'}, 'until': {'$ref': '#/$defs/condition'},
                'timeout_ms': {'type': 'integer', 'minimum': 1, 'maximum': 5000}}, 'additionalProperties': False},
        ]},
        'move': {'type': 'object', 'required': ['kind', 'display', 'x', 'y', 'app'], 'properties': {
            'kind': {'const': 'move'}, 'display': {'$ref': '#/$defs/slot'},
            'x': {'$ref': '#/$defs/coordinate'}, 'y': {'$ref': '#/$defs/coordinate'},
            'app': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
        'click_anchor': {'type': 'object', 'required': ['kind', 'at', 'button', 'app'], 'properties': {
            'kind': {'const': 'click'}, 'at': {'const': 'anchor'}, 'button': {'enum': ['left', 'right', 'middle']},
            'app': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
        'click_point': {'type': 'object', 'required': ['kind', 'display', 'x', 'y', 'button', 'app'], 'properties': {
            'kind': {'const': 'click'}, 'display': {'$ref': '#/$defs/slot'},
            'x': {'$ref': '#/$defs/coordinate'}, 'y': {'$ref': '#/$defs/coordinate'},
            'button': {'enum': ['left', 'right', 'middle']},
            'app': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
        'switch_machine': {'type': 'object', 'required': ['kind', 'machine'], 'properties': {
            'kind': {'const': 'switch_machine'}, 'machine': {'$ref': '#/$defs/slot'}}, 'additionalProperties': False},
        'beamer': {'type': 'object', 'required': ['kind', 'action'], 'properties': {
            'kind': {'const': 'beamer'}, 'action': {'enum': ['return_home', 'show_action_list',
                'pause_crossing_feedback', 'resume_crossing_feedback']}}, 'additionalProperties': False},
        'if': {'type': 'object', 'required': ['kind', 'condition', 'then', 'else'], 'properties': {
            'kind': {'const': 'if'}, 'condition': {'$ref': '#/$defs/condition'},
            'then': {'type': 'array', 'items': {'$ref': '#/$defs/step'}},
            'else': {'type': 'array', 'items': {'$ref': '#/$defs/step'}}}, 'additionalProperties': False},
        'step': {'oneOf': [{'$ref': f'#/$defs/{name}'} for name in (
            'key', 'chord', 'text', 'open_app', 'open_file', 'open_url', 'wait', 'move',
            'click_anchor', 'click_point', 'switch_machine', 'beamer', 'if')]},
    },
}
