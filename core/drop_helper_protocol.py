"""Bounded JSON for the Windows drop helper; no commands or executable payloads."""
import json
import ntpath
import re

MAX_FRAME = 65536


def encode(message):
    raw = json.dumps(message, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(raw) > MAX_FRAME:
        raise ValueError('Drop helper frame exceeds its limit')
    return raw


def decode(raw):
    if len(raw) > MAX_FRAME:
        raise ValueError('Drop helper frame exceeds its limit')
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ValueError('Invalid drop helper JSON') from error
    if not isinstance(value, dict):
        raise ValueError('Invalid drop helper message')
    return value


def _generation(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError('Invalid drop helper generation')
    return value


def paths_message(message, generation):
    if set(message) != {'kind', 'generation', 'paths'} or message['kind'] != 'paths':
        raise ValueError('Invalid drop helper paths')
    received = _generation(message['generation'])
    paths = message['paths']
    if not isinstance(paths, list) or len(paths) > 4096:
        raise ValueError('Invalid drop helper path count')
    for path in paths:
        if not isinstance(path, str) or not 3 <= len(path) <= 32767 or '\0' in path:
            raise ValueError('Invalid drop helper path')
        drive, tail = ntpath.splitdrive(path)
        if (not re.fullmatch('[A-Za-z]:', drive) or not tail.startswith(('\\', '/'))
                or ':' in tail or '..' in tail.replace('/', '\\').split('\\')):
            raise ValueError('Only absolute local drive paths are accepted')
    return paths if received == generation else []


def notice_message(message, generation):
    if set(message) != {'kind', 'generation', 'reason'} or message['kind'] != 'notice':
        raise ValueError('Invalid drop helper notice')
    received = _generation(message['generation'])
    if message['reason'] != 'selection_too_large':
        raise ValueError('Invalid drop helper notice')
    return received == generation


def state_message(message):
    if set(message) != {'kind', 'generation', 'rects', 'probe'} or message['kind'] != 'state':
        raise ValueError('Invalid drop helper state')
    _generation(message['generation'])
    rects, probe = message['rects'], message['probe']
    if not isinstance(rects, list) or len(rects) > 128:
        raise ValueError('Invalid drop helper targets')
    for rect in rects + ([probe] if probe is not None else []):
        if (not isinstance(rect, list) or len(rect) != 4
                or any(type(n) is not int or abs(n) > 100000 for n in rect)
                or rect[2] <= 0 or rect[3] <= 0):
            raise ValueError('Invalid drop helper geometry')
    return message
