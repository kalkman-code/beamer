"""Shared chord validation, symbol identifiers, and legacy phone-layout compatibility."""
from __future__ import annotations
import base64
import re
from typing import Any
import uuid

CAPABILITY = 'phone_layout_v1'
MACRO_CAPABILITY = 'phone_layout_macros_v1'
LEGACY_REQUEST_TYPES = (
    'phone_layout_get',
    'phone_layout_put',
    'phone_layout_delete',
    'phone_layout_defaults',
)
LEGACY_RESPONSE_TYPES = (
    'phone_layout_manifest',
    'phone_layout_profile',
    'phone_layout_result',
    'phone_layout_changed',
)
LEGACY_WIRE_TYPES = LEGACY_REQUEST_TYPES + LEGACY_RESPONSE_TYPES

DRAWER_ICONS = (
    'app', 'browser', 'copy', 'paste', 'cut', 'undo', 'redo', 'keyboard',
    'text', 'folder', 'media', 'window', 'arrow', 'star', 'code', 'terminal',
)
ICONS = DRAWER_ICONS
CHORD_MODIFIERS = ('primary', 'cmd', 'ctrl', 'alt', 'shift')


class LayoutValidationError(ValueError):
    def __init__(self, path, reason):
        self.path, self.reason = path, reason
        super().__init__(f'{path}: {reason}')


def _require(condition, path, reason):
    if not condition:
        raise LayoutValidationError(path, reason)


def _object(value, fields, path, required=()):
    _require(type(value) is dict, path, 'Expected an object')
    _require(set(value) <= set(fields), path, 'Unknown field')
    _require(set(required) <= set(value), path, 'Missing required field')


def _string(value, path, *, maximum=None, empty=False):
    _require(type(value) is str and (empty or bool(value)), path, 'Expected text' if empty else 'Expected non-empty text')
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise LayoutValidationError(path, 'Invalid Unicode') from None
    if maximum is not None:
        _require(len(value) <= maximum, path, 'Text is too long')


def validate_uuid(value, path='profile_id'):
    try:
        valid = type(value) is str and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        valid = False
    _require(valid, path, 'Expected a lowercase UUID')
    return value


def valid_machine_id(value):
    if type(value) is not str or len(value) != 22:
        return False
    try:
        data = base64.b64decode(value + '==', altchars=b'-_', validate=True)
        return len(data) == 16 and any(data) and base64.urlsafe_b64encode(data).decode('ascii').rstrip('=') == value
    except (ValueError, UnicodeError):
        return False


def _chord(value, path='chord'):
    _object(value, ('key', 'modifiers'), path, ('key', 'modifiers'))
    _string(value['key'], path + '.key')
    _require(len(value['key'].encode('utf-8')) <= 32, path + '.key', 'Key is too long')
    key = value['key']
    scalar = len(key) == 1 and not key.isspace() and not (ord(key) < 32 or 127 <= ord(key) <= 159)
    _require(scalar or re.fullmatch(r'[a-z][a-z0-9_]*', key) is not None, path + '.key', 'Invalid key name')
    mods = value['modifiers']
    _require(type(mods) is list and all(type(m) is str and m in CHORD_MODIFIERS for m in mods), path + '.modifiers', 'Invalid modifiers')
    _require(len(set(mods)) == len(mods), path + '.modifiers', 'Duplicate modifiers')
    return {'modifiers': list(mods), 'key': key}


def validate_chord(value: Any, path: str = 'chord') -> dict[str, Any]:
    return _chord(value, path)


def handle_legacy_message(peer_id: Any = None, message: Any = None) -> dict[str, Any] | None:
    """Accept and ignore or decline incoming legacy phone-layout messages without raising."""
    _ = peer_id
    if not isinstance(message, dict):
        return None
    kind = message.get('type')
    if kind in LEGACY_REQUEST_TYPES:
        request_id = message.get('request_id')
        try:
            validate_uuid(request_id, 'request_id')
        except LayoutValidationError:
            return None
        return {
            'type': 'phone_layout_result',
            'request_id': request_id,
            'status': 'unsupported',
            'reason': 'Desktop phone layout editing is not supported.',
        }
    if kind in LEGACY_RESPONSE_TYPES:
        return None
    return None
