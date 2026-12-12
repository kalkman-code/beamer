"""Small still images on a directly paired desktop's existing encrypted link."""

import base64
import copy
import math
import struct

from . import protocol
from .portal_peek import MAX_BYTES, MAX_WIDTH, MAX_HEIGHT


CAPABILITY = 'portal_peek_v2'
MESSAGE = 'portal_peek'
DESKTOPS = frozenset(('macos', 'windows', 'linux'))
_EDGES = frozenset(('left', 'right', 'top', 'bottom'))
_SOF = frozenset((0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9,
                  0xca, 0xcb, 0xcd, 0xce, 0xcf))


def capability_offer(base, peer_caps, platform, *, enabled=False):
    result = [cap for cap in base if cap != CAPABILITY]
    if (not enabled or platform not in DESKTOPS
            or peer_caps is not None and CAPABILITY not in peer_caps):
        return result
    return protocol.offer_capability(result, CAPABILITY)


def frame_dimensions(data, codec):
    """Read bounded encoded headers before any native image decoder allocates pixels."""
    if type(data) is not bytes or not 0 < len(data) <= MAX_BYTES:
        return None
    try:
        dimensions = _jpeg_dimensions(data) if codec == 'jpeg' else (
            _webp_dimensions(data) if codec == 'webp' else None)
    except (ValueError, IndexError, struct.error):
        return None
    if (dimensions is None or not 0 < dimensions[0] <= MAX_WIDTH
            or not 0 < dimensions[1] <= MAX_HEIGHT):
        return None
    return dimensions


def _jpeg_dimensions(data):
    if not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9'):
        return None
    cursor, dimensions = 2, None
    while cursor < len(data) - 2:
        if data[cursor] != 0xff:
            return None
        while cursor < len(data) and data[cursor] == 0xff:
            cursor += 1
        marker = data[cursor]
        cursor += 1
        if marker == 0xda:
            return dimensions
        if marker in (0x00, 0xd8, 0xd9) or 0xd0 <= marker <= 0xd7:
            return None
        length = int.from_bytes(data[cursor:cursor + 2], 'big')
        if length < 2 or cursor + length > len(data) - 2:
            return None
        if marker in _SOF:
            if length < 8:
                return None
            current = (int.from_bytes(data[cursor + 5:cursor + 7], 'big'),
                       int.from_bytes(data[cursor + 3:cursor + 5], 'big'))
            if dimensions is not None and dimensions != current:
                return None
            dimensions = current
        cursor += length
    return dimensions


def _webp_dimensions(data):
    if (len(data) < 20 or data[:4] != b'RIFF' or data[8:12] != b'WEBP'
            or int.from_bytes(data[4:8], 'little') + 8 != len(data)):
        return None
    cursor, declared, dimensions = 12, None, None
    while cursor + 8 <= len(data):
        kind, size = data[cursor:cursor + 4], int.from_bytes(data[cursor + 4:cursor + 8], 'little')
        cursor += 8
        if cursor + size + (size & 1) > len(data):
            return None
        chunk = data[cursor:cursor + size]
        if kind in (b'ANIM', b'ANMF'):
            return None
        if kind == b'VP8X':
            if size != 10 or chunk[0] & 2 or declared is not None:
                return None
            declared = (1 + int.from_bytes(chunk[4:7], 'little'),
                        1 + int.from_bytes(chunk[7:10], 'little'))
        elif kind == b'VP8 ':
            if dimensions is not None or size < 10 or chunk[0] & 1 or chunk[3:6] != b'\x9d\x01\x2a':
                return None
            dimensions = (int.from_bytes(chunk[6:8], 'little') & 0x3fff,
                          int.from_bytes(chunk[8:10], 'little') & 0x3fff)
        elif kind == b'VP8L':
            if dimensions is not None or size < 5 or chunk[0] != 0x2f or chunk[4] & 0xe0:
                return None
            bits = int.from_bytes(chunk[1:5], 'little')
            dimensions = (1 + (bits & 0x3fff), 1 + ((bits >> 14) & 0x3fff))
        cursor += size + (size & 1)
    if cursor != len(data) or declared is not None and declared != dimensions:
        return None
    return dimensions


def _identity(data):
    token, generation = data.get('token'), data.get('generation')
    return (type(token) is str and len(token) == 32
            and all(char in '0123456789abcdef' for char in token)
            and type(generation) is int and 0 < generation <= 2 ** 53 - 1)


def _arrival(value):
    if (type(value) is not dict or set(value) != {'edge', 'offset', 'display', 'side'}
            or type(value['edge']) is not str or value['edge'] not in _EDGES
            or type(value['offset']) not in (int, float)
            or not 0 <= value['offset'] <= 1 or not math.isfinite(value['offset'])):
        return False
    display, side = value['display'], value['side']
    return (side is None if display is None else
            type(display) is str and 1 <= len(display) <= 128
            and all(ord(char) >= 32 and ord(char) != 127 for char in display)
            and type(side) is str and side in _EDGES)


def envelope(data):
    return read({'type': MESSAGE, 'data': data})


def read(message):
    if (not isinstance(message, dict) or getattr(message, 'malformed', False)
            or set(message) != {'type', 'data'}
            or message['type'] != MESSAGE or type(message['data']) is not dict):
        return None
    data = message['data']
    kind = data.get('kind')
    if kind == 'state':
        valid = set(data) == {'kind', 'enabled'} and type(data['enabled']) is bool
    elif kind == 'request':
        valid = (set(data) in ({'kind', 'token', 'generation', 'arrival'},
                              {'kind', 'token', 'generation', 'arrival', 'origin'})
                 and _identity(data) and _arrival(data['arrival'])
                 and ('origin' not in data or _arrival(data['origin'])))
    elif kind == 'reciprocal_request':
        valid = (set(data) == {'kind', 'token', 'generation', 'arrival',
                              'approach_token', 'approach_generation'}
                 and _identity(data) and _arrival(data['arrival'])
                 and _identity(dict(token=data['approach_token'], generation=data['approach_generation'])))
    elif kind in ('frame', 'reciprocal_frame'):
        if (set(data) != {'kind', 'token', 'generation', 'image', 'width', 'height', 'codec'}
                or not _identity(data) or type(data['width']) is not int or type(data['height']) is not int
                or type(data['image']) is not str or data['codec'] not in ('jpeg', 'webp')
                or not 0 < len(data['image']) <= 4 * ((MAX_BYTES + 2) // 3)):
            return None
        try:
            raw = base64.b64decode(data['image'], validate=True)
        except (ValueError, TypeError):
            return None
        valid = frame_dimensions(raw, data['codec']) == (data['width'], data['height'])
    else:
        valid = False
    return copy.deepcopy(message) if valid else None
