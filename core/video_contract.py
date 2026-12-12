"""Private video-v1 contract. Nothing advertises this capability automatically."""

import re

CAPABILITY = 'video-v1'
CODEC = 'h264-constrained-baseline-l4-sdr420-8-nob'
PROFILES = {
    'small': (640, 360, 10, 1200000),
    'expanded': (1280, 720, 30, 4000000),
    'maximised': (1920, 1080, 30, 8000000),
    'low': (640, 360, 5, 600000),
}
COMMON = {'type', 'version', 'stream', 'source', 'destination', 'grant', 'epoch'}
OFFER = COMMON | {'display', 'config', 'profile', 'codec', 'port'}
STATE = COMMON | {'serial', 'state', 'safe', 'reason'}
FEEDBACK = COMMON | {'serial', 'received', 'lost', 'delay_ms', 'keyframe'}


def supported(caps):
    return isinstance(caps, (list, tuple)) and CAPABILITY in caps


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def identity(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{32}', value) is not None and value != '0' * 32


def validate(message):
    if not isinstance(message, dict):
        raise ValueError('invalid video control object')
    kind = message.get('type')
    fields = {'video_offer': OFFER, 'video_accept': OFFER,
              'video_state': STATE, 'video_feedback': FEEDBACK}.get(kind) if isinstance(kind, str) else None
    if (fields is None or set(message) != fields or type(message['version']) is not int
            or message['version'] != 1 or not integer(message['epoch'], 1, 2**64 - 1)
            or any(not identity(message[f]) for f in ('stream', 'source', 'destination', 'grant'))
            or message['source'] == message['destination']):
        raise ValueError('invalid video version, fields or binding')
    if kind in ('video_offer', 'video_accept'):
        display, profile = message['display'], message['profile']
        if (not isinstance(display, str) or not 1 <= len(display.encode('utf-8')) <= 128
                or any(ord(c) < 32 or ord(c) == 127 for c in display)
                or not identity(message['config']) or not isinstance(profile, str) or profile not in PROFILES
                or message['codec'] != CODEC or not integer(message['port'], 1, 65535)):
            raise ValueError('invalid video display, configuration, profile or port')
    elif not integer(message['serial'], 1, 2**64 - 1):
        raise ValueError('invalid video control serial')
    elif kind == 'video_state':
        if (message['state'] not in ('live', 'paused', 'stopped') or type(message['safe']) is not bool
                or message['safe'] != (message['state'] == 'live')
                or not isinstance(message['reason'], str) or not 1 <= len(message['reason']) <= 64
                or re.fullmatch('[a-z0-9-]+', message['reason']) is None):
            raise ValueError('invalid video safety state')
    elif (not integer(message['received'], 0, 1000) or not integer(message['lost'], 0, 1000)
          or message['received'] + message['lost'] > 1000
          or not integer(message['delay_ms'], 0, 1000) or type(message['keyframe']) is not bool):
        raise ValueError('invalid video feedback')
    return message.copy()


def matches(offer, accepted):
    try:
        validate(offer)
        validate(accepted)
    except ValueError:
        return False
    return (offer['type'] == 'video_offer' and accepted['type'] == 'video_accept'
            and all(offer[field] == accepted[field] for field in OFFER - {'type', 'port'}))
