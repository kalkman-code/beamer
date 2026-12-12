"""Versioned headless-display media contract and session admission; no native imports."""

import math
import os
import re

CAPABILITY = 'headless_display_v1'
COMMON = {'type', 'version', 'stream', 'source', 'destination', 'grant', 'epoch',
          'visit', 'output', 'session', 'mode_generation', 'display', 'config'}
MODE_FIELDS = {'width', 'height', 'visible', 'scale', 'codec', 'profile', 'level',
               'cadence', 'rate_bps', 'max_access_unit', 'colour'}
OFFER = COMMON | {'mode', 'port'}
STATE = COMMON | {'serial', 'state', 'safe', 'reason'}
FEEDBACK = COMMON | {'serial', 'received', 'lost', 'delay_ms', 'keyframe'}
IDENTIFIER = re.compile(r'[0-9a-f]{32}')
LEVELS = {'h264': {'4.2', '5.1'}, 'hevc': {'4.1', '5.1', '5.2', '6.1', '6.2'}}


def supported(caps):
    return isinstance(caps, (list, tuple)) and CAPABILITY in caps


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def identity(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None and value != '0' * 32


def _display(value):
    if not isinstance(value, str):
        raise ValueError('invalid display identity')
    try:
        size = len(value.encode('utf-8'))
    except UnicodeEncodeError:
        raise ValueError('invalid display identity') from None
    if (not 1 <= size <= 128
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError('invalid display identity')
    return value


def validate_mode(mode):
    if not isinstance(mode, dict) or set(mode) != MODE_FIELDS:
        raise ValueError('invalid headless mode schema')
    width, height = mode['width'], mode['height']
    if not integer(width, 1, 8192) or not integer(height, 1, 8192) or width * height > 40_000_000:
        raise ValueError('headless dimensions exceed the exact-mode bound')
    rect = mode['visible']
    if (not isinstance(rect, dict) or set(rect) != {'x', 'y', 'width', 'height'}
            or not integer(rect['x'], 0, width - 1) or not integer(rect['y'], 0, height - 1)
            or not integer(rect['width'], 1, width) or not integer(rect['height'], 1, height)
            or rect['x'] + rect['width'] > width or rect['y'] + rect['height'] > height):
        raise ValueError('invalid visible rectangle')
    if mode['scale'] not in (1, 2) or type(mode['scale']) is not int:
        raise ValueError('unsupported headless scale')
    if any(rect[field] % mode['scale'] for field in ('width', 'height')):
        raise ValueError('visible framebuffer extent is not divisible by scale')
    codec, profile, level = mode['codec'], mode['profile'], mode['level']
    if (not isinstance(codec, str) or not isinstance(profile, str) or not isinstance(level, str)
            or (codec, profile) not in (('h264', 'high'), ('hevc', 'main'))
            or level not in LEVELS[codec]):
        raise ValueError('unsupported headless codec profile or level')
    cadence = mode['cadence']
    if cadence not in (30, 60) or type(cadence) is not int or (cadence == 60 and codec != 'hevc'):
        raise ValueError('unsupported headless cadence')
    pixels = width * height
    limits = ({'4.2': (2_228_224, 133_693_440), '5.1': (9_437_184, 251_658_240)}
              if codec == 'h264' else
              {'4.1': (2_228_224, 133_693_440), '5.1': (8_912_896, 267_386_880),
               '5.2': (8_912_896, 534_773_760), '6.1': (35_651_584, 1_069_547_520),
               '6.2': (35_651_584, 2_139_095_040)})
    picture_limit, sample_rate_limit = limits[level]
    if pixels > picture_limit or pixels * cadence > sample_rate_limit:
        raise ValueError('headless dimensions exceed codec level')
    if codec == 'h264':
        macroblocks = ((width + 15) // 16) * ((height + 15) // 16)
        max_macroblocks, max_macroblocks_per_second = {
            '4.2': (8_704, 522_240), '5.1': (36_864, 983_040),
        }[level]
        if macroblocks > max_macroblocks or macroblocks * cadence > max_macroblocks_per_second:
            raise ValueError('headless dimensions exceed H.264 macroblock level')
    rate = mode['rate_bps']
    if not integer(rate, 1_000_000 if cadence == 30 else 12_000_000, 100_000_000):
        raise ValueError('invalid headless rate ceiling')
    if not integer(mode['max_access_unit'], 1, 4 * 1024 * 1024):
        raise ValueError('invalid headless access-unit bound')
    if mode['colour'] != 'bt709-sdr420-8':
        raise ValueError('unsupported headless colour format')
    return dict(mode, visible=dict(rect))


def validate(message):
    if not isinstance(message, dict):
        raise ValueError('invalid headless media control object')
    kind = message.get('type')
    if not isinstance(kind, str):
        raise ValueError('invalid headless media control type')
    fields = {'headless_offer': OFFER, 'headless_accept': OFFER,
              'headless_state': STATE, 'headless_feedback': FEEDBACK}.get(kind)
    if (fields is None or set(message) != fields or type(message['version']) is not int
            or message['version'] != 1 or not integer(message['epoch'], 1, 2**64 - 1)
            or not integer(message['mode_generation'], 1, 2**64 - 1)
            or any(not identity(message[field]) for field in
                   ('stream', 'source', 'destination', 'grant', 'visit', 'output', 'session', 'config'))
            or message['source'] == message['destination']):
        raise ValueError('invalid headless version, fields or binding')
    _display(message['display'])
    result = dict(message)
    if kind in ('headless_offer', 'headless_accept'):
        result['mode'] = validate_mode(message['mode'])
        if not integer(message['port'], 1, 65535):
            raise ValueError('invalid headless media port')
    elif kind == 'headless_state':
        if (not integer(message['serial'], 1, 2**64 - 1)
                or message['state'] not in ('live', 'stopped', 'locked', 'paused', 'revoked')
                or type(message['safe']) is not bool
                or not isinstance(message['reason'], str) or len(message['reason']) > 64
                or (message['safe'] and message['state'] != 'live')):
            raise ValueError('invalid headless safety state')
    elif (not integer(message['serial'], 1, 2**64 - 1)
          or not integer(message['received'], 0, 2**32 - 1)
          or not integer(message['lost'], 0, 2**32 - 1)
          or not integer(message['delay_ms'], 0, 10_000)
          or type(message['keyframe']) is not bool):
        raise ValueError('invalid headless feedback')
    return result


def matches(offer, accepted):
    try:
        offer = validate(offer)
        accepted = validate(accepted)
    except (TypeError, ValueError):
        return False
    return (offer['type'] == 'headless_offer' and accepted['type'] == 'headless_accept'
            and all(offer[key] == accepted[key] for key in OFFER - {'type', 'port'}))




MAX_PACKET = 1200
MAX_PAYLOAD = MAX_PACKET - 4 - 16 * 5 - 8 * 4 - 4 - 2 * 2 - 1 - 16
MAX_FRAME = 4 * 1024 * 1024
MAX_FRAGMENTS = (MAX_FRAME + MAX_PAYLOAD - 1) // MAX_PAYLOAD
TRANSPORT_POLICY = {
    'magic': b'HMD1', 'max_packet': MAX_PACKET, 'max_payload': MAX_PAYLOAD,
    'max_frame': MAX_FRAME, 'max_fragments': MAX_FRAGMENTS,
    'assembly_seconds': 0.15, 'replay_bits': 8192,
    'packet_burst': MAX_FRAGMENTS,
    'contract': None, 'state_kind': 'headless_state', 'feedback_kind': 'headless_feedback',
}


def state_message(offer, serial, *, safe, reason):
    if type(safe) is not bool:
        raise ValueError('safety must be a boolean')
    kind = 'live' if safe else reason
    message = dict({key: offer[key] for key in COMMON - {'type'}}, type='headless_state',
                   serial=serial, state=kind, safe=safe, reason=reason)
    return validate(message)


class HeadlessMediaSession:
    """One revocable headless stream per direction, tied to a live authenticated link."""

    def __init__(self, link, clock):
        self._link, self._clock, self._lock = link, clock, link._media_lock
        self._slots = {}
        self._revoked = False
        self._session = os.urandom(16).hex()
        self._at = clock()

    def _check(self):
        now = self._clock()
        if (self._revoked or self._link._media_revoked or not math.isfinite(now)
                or now < self._at or self._link._media_peer is None):
            self.revoke()
            raise ValueError('headless media session revoked or invalid clock')
        self._at = now
        return now

    def _peers(self, offer, sending):
        own, peer = self._link._media_peer
        source, destination = (own, peer) if sending else (peer, own)
        if (offer['source'], offer['destination']) != (source.hex(), destination.hex()):
            raise ValueError('headless offer names another peer')

    def _replace(self, offer, sending, now):
        old = self._slots.get(sending)
        expected = old['offer']['epoch'] + 1 if old else 1
        if old and (offer['epoch'] != expected or offer['stream'] != old['offer']['stream']):
            raise ValueError('headless epoch or stream does not advance')
        if old:
            previous = old['offer']
            changed_mode = any(offer[key] != previous[key] for key in ('display', 'output', 'mode'))
            if (offer['mode_generation'] < previous['mode_generation']
                    or (changed_mode and offer['mode_generation'] <= previous['mode_generation'])):
                raise ValueError('headless mode generation did not advance')
            if offer['session'] != previous['session']:
                raise ValueError('headless session binding changed')
            if old['handle'] is not None:
                old['handle'].revoke()
        slot = dict(offer=offer.copy(), handle=None, deadline=now + 30., pending=True)
        self._slots[sending] = slot
        return slot

    def offer(self, display, output, mode, visit, generation, port, *, approved=False, safe=False):
        """Trusted source controller only; a peer message cannot approve capture."""
        with self._lock:
            now = self._check()
            if approved is not True or safe is not True:
                raise ValueError('headless media needs local approval and safe source')
            old = self._slots.get(True)
            if old and old['pending'] and now < old['deadline']:
                raise ValueError('headless media offer already pending')
            own, peer = self._link._media_peer
            offer = dict(type='headless_offer', version=1, source=own.hex(), destination=peer.hex(),
                         stream=old['offer']['stream'] if old else os.urandom(16).hex(),
                         grant=os.urandom(16).hex(), config=os.urandom(16).hex(),
                         session=self._session, epoch=old['offer']['epoch'] + 1 if old else 1,
                         visit=visit, output=output, mode_generation=generation, display=display,
                         mode=mode, port=port)
            offer = validate(offer)
            self._replace(offer, True, now)
            return dict(offer, mode=validate_mode(offer['mode']))

    def accept(self, offer, *, peer_host, port):
        from core.audio_wire import endpoint
        with self._lock:
            now = self._check()
            offer = self._link.read_headless_media_control(offer, 'headless_offer')
            if offer['type'] != 'headless_offer':
                raise ValueError('expected headless offer')
            self._peers(offer, False)
            remote = self._slots.get(False)
            if remote and offer['session'] != remote['offer']['session']:
                raise ValueError('headless session replay')
            accepted = validate(dict(offer, type='headless_accept', port=port))
            slot = self._replace(offer, False, now)
            handle = self._link._make_headless_media_channel(
                offer, False, endpoint((peer_host, offer['port'])), self._clock)
            slot.update(handle=handle, pending=False)
            return handle, accepted

    def finish(self, accepted, *, peer_host):
        from core.audio_wire import endpoint
        from core.protocol import ProtocolError
        with self._lock:
            now = self._check()
            slot = self._slots.get(True)
            try:
                accepted = self._link.read_headless_media_control(accepted, 'headless_accept')
            except (TypeError, ValueError, ProtocolError):
                raise ValueError('headless media acceptance mismatch, replay or timeout') from None
            if (slot is None or not slot['pending'] or now >= slot['deadline']
                    or not matches(slot['offer'], accepted)):
                raise ValueError('headless media acceptance mismatch, replay or timeout')
            self._peers(accepted, True)
            handle = self._link._make_headless_media_channel(
                slot['offer'], True, endpoint((peer_host, accepted['port'])), self._clock)
            slot.update(handle=handle, pending=False)
            return handle

    def ready_for(self, visit, output, display, mode, generation, *, decoded_idr,
                  reciprocal_accepted, direction):
        if type(decoded_idr) is not bool or type(reciprocal_accepted) is not bool:
            return False
        if direction != 'receive':
            return False
        try:
            mode = validate_mode(mode)
            display = _display(display)
        except (TypeError, ValueError):
            return False
        with self._lock:
            slot = self._slots.get(False)
            if (slot is None or slot['pending'] or slot['handle'] is None
                    or not decoded_idr or not reciprocal_accepted
                    or not getattr(slot['handle'], 'received_keyframe', False)):
                return False
            offer = slot['offer']
            if (offer['visit'], offer['output'], offer['display'],
                    offer['mode_generation'], offer['mode']) != (
                    visit, output, display, generation, mode):
                return False
            try:
                slot['handle'].check_live()
            except ValueError:
                return False
            return True

    def stop(self):
        with self._lock:
            for slot in self._slots.values():
                if slot['handle'] is not None:
                    slot['handle'].revoke()
                slot.update(pending=False, handle=None)

    def revoke(self):
        with self._lock:
            self._revoked = True
            self.stop()
