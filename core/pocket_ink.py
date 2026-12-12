"""Unadvertised Pocket ink contract; pixels never travel on the input link."""
import json
import math
import struct

from core import protocol, video_contract
from core.portal_peek import Frame

CAPABILITY = 'pocket_ink_v1'
MAX_CONTROL_BYTES = 64 * 1024
MAX_STILL_BYTES = 8 * 1024 * 1024
# Two RGBA surfaces for composition use at most 64 MiB before encoder overhead.
MAX_STILL_PIXELS = 8 * 1024 * 1024
BINDING = video_contract.COMMON - {'type'}


def read(value):
    if (not isinstance(value, dict) or getattr(value, 'malformed', False)
            or set(value) != {'type', 'data'} or value['type'] != 'phone_screen'):
        return None
    data = value['data']
    if type(data) is not dict or data.get('kind') not in ('ink_freeze', 'ink_return'):
        return None
    fields = {'kind', 'stream', 'direction', 'video', 'still'}
    if data['kind'] == 'ink_return':
        fields.add('strokes')
    if (set(data) != fields or data['direction'] != 'computer-to-phone'
            or not video_contract.identity(data['stream']) or not video_contract.identity(data['still'])
            or type(data['video']) is not dict or set(data['video']) != BINDING):
        return None
    binding = data['video']
    if (type(binding['version']) is not int or binding['version'] != 1
            or not video_contract.integer(binding['epoch'], 1, 2**64 - 1)
            or any(not video_contract.identity(binding[key]) for key in ('source', 'destination', 'grant', 'stream'))
            or binding['source'] == binding['destination']):
        return None
    strokes = []
    if data['kind'] == 'ink_return':
        if type(data['strokes']) is not list or len(data['strokes']) > 128:
            return None
        count = 0
        for stroke in data['strokes']:
            if type(stroke) is not list or not 1 <= len(stroke) <= 2048:
                return None
            count += len(stroke)
            if count > 2048:
                return None
            points = []
            for point in stroke:
                if (type(point) is not list or len(point) != 2
                        or any(type(n) not in (int, float) or not 0 <= n <= 1 or not math.isfinite(n) for n in point)):
                    return None
                points.append(tuple(float(n) for n in point))
            strokes.append(tuple(points))
    try:
        if len(json.dumps(value, allow_nan=False).encode('utf-8')) > MAX_CONTROL_BYTES:
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    return dict(data, video=dict(binding), strokes=tuple(strokes))


def valid_still(frame):
    if (not isinstance(frame, Frame) or frame.codec != 'png' or type(frame.data) is not bytes
            or type(frame.width) is not int or type(frame.height) is not int
            or not 0 < frame.width <= 8192 or not 0 < frame.height <= 8192
            or frame.width * frame.height > MAX_STILL_PIXELS
            or not protocol.png_fits(frame.data, MAX_STILL_BYTES)):
        return False
    width, height, depth, colour = struct.unpack_from('>IIBB', frame.data, 16)
    return (width, height) == (frame.width, frame.height) and depth == 8 and colour in (2, 6)
