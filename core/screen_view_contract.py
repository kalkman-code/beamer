"""Strict screen-view-v1 requests on an admitted video-v1 control link."""

import re

from core import video_contract


def from_wire(message, *, wrapped=False):
    if isinstance(message, dict) and message.get('type') == 'screen_ink':
        from core import screen_ink
        if screen_ink.read(message) is None:
            raise ValueError('invalid phone screen-ink envelope')
        return message.copy()
    if wrapped:
        if (not isinstance(message, dict) or set(message) != {'type', 'data'}
                or not isinstance(message['data'], dict) or 'type' in message['data']):
            raise ValueError('invalid phone screen-view envelope')
        message = dict(message['data'], type=message['type'])
    if isinstance(message, dict) and message.get('type') in TYPES:
        return validate(message)
    return video_contract.validate(message)


def to_wire(message, *, wrapped=False):
    if isinstance(message, dict) and message.get('type') == 'screen_ink':
        from core import screen_ink
        if screen_ink.read(message) is None:
            raise ValueError('invalid phone screen-ink envelope')
        return message.copy()
    message = from_wire(message)
    if wrapped:
        return {'type': message['type'], 'data': {key: value for key, value in message.items() if key != 'type'}}
    return message

CAPABILITY = 'screen-view-v1'
REQUEST_TIMEOUT_SECONDS = 30
SOURCE_PROMPT_INTERVAL_SECONDS = 30
TYPES = frozenset(('screen_view_request', 'screen_view_result', 'screen_view_cancel'))
PROFILES = frozenset(video_contract.PROFILES)
STATUSES = frozenset(('pending', 'declined', 'unavailable', 'busy', 'stopped'))
REQUEST_FIELDS = frozenset(('type', 'version', 'request', 'profile'))
RESULT_FIELDS = frozenset(('type', 'version', 'request', 'status', 'reason'))
CANCEL_FIELDS = frozenset(('type', 'version', 'request'))


def supported(caps):
    return (video_contract.supported(caps) and CAPABILITY in caps)


def negotiated(own_caps, peer_caps):
    return supported(own_caps) and supported(peer_caps)


def validate(message):
    if not isinstance(message, dict):
        raise ValueError('invalid screen view control object')
    kind = message.get('type')
    fields = {'screen_view_request': REQUEST_FIELDS,
              'screen_view_result': RESULT_FIELDS,
              'screen_view_cancel': CANCEL_FIELDS}.get(kind) if isinstance(kind, str) else None
    if (fields is None or set(message) != fields
            or type(message['version']) is not int or message['version'] != 1
            or not video_contract.identity(message['request'])):
        raise ValueError('invalid screen view version, fields or request')
    if kind == 'screen_view_request':
        if not isinstance(message['profile'], str) or message['profile'] not in PROFILES:
            raise ValueError('invalid screen view profile')
    elif kind == 'screen_view_result':
        status, reason = message['status'], message['reason']
        if (not isinstance(status, str) or status not in STATUSES
                or not isinstance(reason, str) or not 1 <= len(reason) <= 64
                or re.fullmatch('[a-z-]+', reason) is None):
            raise ValueError('invalid screen view result')
    return message.copy()
