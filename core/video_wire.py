"""Session-owned, private video transport. No capture, decode or capability advertisement."""

from dataclasses import dataclass
from functools import wraps
import math
import os
import struct

from nacl.bindings import (crypto_aead_chacha20poly1305_ietf_encrypt,
                           crypto_aead_chacha20poly1305_ietf_decrypt)
from nacl.exceptions import CryptoError

from core.audio_wire import endpoint
from core import video_contract as v

HEADER = struct.Struct('!4s16s16s16s16s16sQQQQIHHB')
MAX_PACKET = 1200
MAX_PAYLOAD = MAX_PACKET - HEADER.size - 16
MAX_FRAME = 256 * 1024
MAX_FRAGMENTS = 256
ASSEMBLY_SECONDS = .15
REPLAY_BITS = 4096


def _locked(method):
    """Worker state shares the channel lock with synchronous link revocation."""
    @wraps(method)
    def run(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return run


class _Bucket:
    def __init__(self, rate, burst, now):
        self.rate, self.burst, self.credit, self.at = rate, burst, float(burst), now

    def charge(self, amount, now):
        self.credit = min(self.burst, self.credit + (now - self.at) * self.rate)
        self.at = now
        if amount > self.credit:
            raise ValueError('video rate exceeded')
        self.credit -= amount


@dataclass(frozen=True)
class EncodedFrame:
    epoch: int
    frame: int
    captured_ns: int
    keyframe: bool
    payload: bytes
    arrived_at: float = 0.


class _VideoSession:
    """Two bounded stream slots, retaining epoch high-water marks after local Stop."""

    def __init__(self, link, clock):
        self._link, self._clock, self._lock = link, clock, link._media_lock
        self._slots = {}
        self._revoked = False
        self._at = clock()

    def _check(self):
        now = self._clock()
        if self._revoked or self._link._media_revoked or not math.isfinite(now) or now < self._at:
            self.revoke()
            raise ValueError('video session revoked or invalid clock')
        self._at = now
        return now

    def _peers(self, offer, sending):
        own, peer = self._link._media_peer
        source, destination = (own, peer) if sending else (peer, own)
        if (offer['source'], offer['destination']) != (source.hex(), destination.hex()):
            raise ValueError('video offer names another peer')

    def _replace(self, offer, sending, now):
        old = self._slots.get(sending)
        expected = old['offer']['epoch'] + 1 if old else 1
        if ((offer['epoch'] != expected if sending else offer['epoch'] < expected)
                or (old and offer['stream'] != old['offer']['stream'])):
            raise ValueError('video epoch or stream does not advance')
        safe_at = None
        ceiling = offer['profile']
        if old:
            previous = old['offer']
            if offer['grant'] == previous['grant']:
                if old['handle'] is None:
                    raise ValueError('cannot renew unaccepted offer')
                old['handle']._check(live=True)
                ceiling = old['ceiling']
                changed = offer['profile'] != previous['profile']
                if (offer['epoch'] != expected
                        or any(offer[k] != previous[k] for k in
                               v.OFFER - {'type', 'port', 'epoch', 'profile', 'config'})
                        or not all(a <= b for a, b in zip(v.PROFILES[offer['profile']], v.PROFILES[ceiling]))
                        or (offer['config'] == previous['config']) == changed):
                    raise ValueError('renewal changed video authority or profile')
                safe_at = old['handle']._safe_at
            if old['handle']:
                old['handle'].revoke()
        deadline = min(now + 30., safe_at + 1.) if safe_at is not None else now + 30.
        slot = dict(offer=offer.copy(), handle=None, deadline=deadline, pending=True,
                    safe_at=safe_at, ceiling=ceiling)
        self._slots[sending] = slot
        return slot

    def offer(self, display, profile, port, *, approved=False, safe=False):
        """Source's local consent controller only; never dispatch from a peer request."""
        with self._lock:
            now = self._check()
            if approved is not True or safe is not True:
                raise ValueError('video needs fresh local approval and safe source')
            old = self._slots.get(True)
            if old and old['pending'] and now < old['deadline']:
                raise ValueError('video offer already pending')
            own, peer = self._link._media_peer
            offer = dict(type='video_offer', version=1, source=own.hex(), destination=peer.hex(),
                         stream=old['offer']['stream'] if old else os.urandom(16).hex(),
                         grant=os.urandom(16).hex(), config=os.urandom(16).hex(),
                         epoch=old['offer']['epoch'] + 1 if old else 1,
                         display=display, profile=profile, codec=v.CODEC, port=port)
            v.validate(offer)
            self._replace(offer, True, now)
            return offer.copy()

    def renew(self, port):
        with self._lock:
            now = self._check()
            old = self._slots.get(True)
            if old is None or old['pending'] or old['handle'] is None:
                raise ValueError('no accepted video stream to renew')
            offer = dict(old['offer'], epoch=old['offer']['epoch'] + 1, port=port)
            v.validate(offer)
            self._replace(offer, True, now)
            return offer.copy()

    def reconfigure(self, profile, port):
        """Trusted local controller: remain within the initial grant's profile envelope."""
        with self._lock:
            now = self._check()
            old = self._slots.get(True)
            if (old is None or old['pending'] or old['handle'] is None
                    or not isinstance(profile, str) or profile not in v.PROFILES
                    or profile == old['offer']['profile']):
                raise ValueError('no live video tier change')
            offer = dict(old['offer'], epoch=old['offer']['epoch'] + 1, port=port,
                         profile=profile, config=os.urandom(16).hex())
            v.validate(offer)
            self._replace(offer, True, now)
            return offer.copy()

    def accept(self, offer, *, peer_host, port):
        with self._lock:
            now = self._check()
            offer = v.validate(offer)
            if offer['type'] != 'video_offer':
                raise ValueError('expected video offer')
            self._peers(offer, False)
            address = endpoint((peer_host, offer['port']))
            accepted = v.validate(dict(offer, type='video_accept', port=port))
            slot = self._replace(offer, False, now)
            handle = self._link._make_video_channel(offer, False, address, self._clock)
            handle._safe_at = slot['safe_at']
            handle.ceiling_profile = slot['ceiling']
            slot.update(handle=handle, pending=False)
            return handle, accepted

    def finish(self, accepted, *, peer_host):
        with self._lock:
            now = self._check()
            slot = self._slots.get(True)
            if (slot is None or not slot['pending'] or now >= slot['deadline']
                    or not v.matches(slot['offer'], accepted)):
                raise ValueError('video acceptance mismatch, replay or timeout')
            self._peers(accepted, True)
            address = endpoint((peer_host, accepted['port']))
            handle = self._link._make_video_channel(slot['offer'], True, address, self._clock)
            handle._safe_at = slot['safe_at']
            handle.ceiling_profile = slot['ceiling']
            slot.update(handle=handle, pending=False)
            return handle

    def stop(self):
        with self._lock:
            for slot in self._slots.values():
                if slot['handle']:
                    slot['handle'].revoke()
                slot.update(pending=False, handle=None)

    def revoke(self):
        with self._lock:
            self._revoked = True
            self.stop()


class _VideoChannel:
    def __init__(self, key, offer, sending, address, lock, clock, *, policy=None):
        self._key, self._offer, self._sending = key, offer.copy(), sending
        self._endpoint, self._lock, self._clock = endpoint(address), lock, clock
        policy = policy or {}
        self._magic = policy.get('magic', b'VID1')
        self._max_packet = policy.get('max_packet', MAX_PACKET)
        self._max_payload = policy.get('max_payload', MAX_PAYLOAD)
        self._max_frame = min(policy.get('max_frame', MAX_FRAME),
                              offer['mode']['max_access_unit']) if policy else MAX_FRAME
        self._max_fragments = ((self._max_frame + self._max_payload - 1) // self._max_payload
                               if policy else MAX_FRAGMENTS)
        self._assembly_seconds = policy.get('assembly_seconds', ASSEMBLY_SECONDS)
        self._replay_bits = policy.get('replay_bits', REPLAY_BITS)
        self._contract = policy.get('contract', v)
        self._state_kind = policy.get('state_kind', 'video_state')
        self._feedback_kind = policy.get('feedback_kind', 'video_feedback')
        now = clock()
        self._created = self._at = now
        self._safe_at = None
        self._seq = self._highest = self._frame = self._floor = -1
        self._last_frame_at = -math.inf
        self._seen = self._state_serial = self._feedback_serial = 0
        self._assemblies = {}
        self._received_keyframe = False
        self._revoker = None
        self.assembly_losses = 0
        if policy:
            self._fps = offer['mode']['cadence']
            rate = offer['mode']['rate_bps'] / 8
            packet_rate = max(1200, math.ceil(rate * 1.2 / self._max_payload))
            self.ceiling_profile = offer['mode'].copy()
        else:
            self._fps = v.PROFILES[offer['profile']][2]
            self.ceiling_profile = offer['profile']
            rate = v.PROFILES[offer['profile']][3] / 8
            packet_rate = 1200
        self._packets = _Bucket(packet_rate, policy.get('packet_burst', 256), now)
        self._bytes = _Bucket(rate * 1.2 + 100000,
                              self._max_frame + self._max_fragments * (HEADER.size + 16), now)
        self._payload = _Bucket(rate, self._max_frame, now)
        self._states = _Bucket(8, 8, now)
        self._feedback = _Bucket(4, 4, now)

    @property
    def buffered_bytes(self):
        with self._lock:
            return sum(sum(map(len, item[2].values())) for item in self._assemblies.values())

    @property
    def inflight(self):
        with self._lock:
            return len(self._assemblies)

    @property
    def received_keyframe(self):
        with self._lock:
            return self._received_keyframe

    def revoke(self):
        with self._lock:
            self._key = None
            self._safe_at = None
            self._assemblies.clear()
            if self._revoker is not None:
                callback, self._revoker = self._revoker, None
                callback()

    @property
    def binding(self):
        return self._offer.copy()

    def attach_worker(self, on_revoke, *, sending):
        """One local worker owner; callback only clears Python state, never native code."""
        with self._lock:
            self._check(live=True, sending=sending)
            if self._revoker is not None:
                raise ValueError('video already has a playout owner')
            self._revoker = on_revoke

    def check_live(self):
        with self._lock:
            return self._check(live=True)

    def check_pending(self):
        """Bounded initial control-message grace, without granting capture or input readiness."""
        with self._lock:
            return self._check()

    def send_packet(self, sock, packet):
        """Paced worker path; safety and epoch are checked again at each datagram."""
        if sock.gettimeout() != 0:
            raise ValueError('video requires non-blocking UDP')
        with self._lock:
            self._check(live=True, sending=True)
            return sock.sendto(packet, self._endpoint)

    def _check(self, live=False, sending=None):
        now = self._clock()
        if (self._key is None or not math.isfinite(now) or now < self._at
                or now - self._created >= 60
                or now - (self._safe_at if self._safe_at is not None else self._created) >= 1):
            self.revoke()
            raise ValueError('video revoked, expired or stale safety')
        self._at = now
        if sending is not None and sending is not self._sending:
            raise ValueError('wrong video direction')
        if live and self._safe_at is None:
            raise ValueError('video has no safe heartbeat')
        return now

    def _control(self, message, kind):
        message = self._contract.validate(message)
        if (message['type'] != kind
                or any(message[k] != self._offer[k] for k in self._contract.COMMON - {'type'})):
            raise ValueError('foreign video control epoch or grant')
        return message

    def observe(self, message):
        """Trusted local safety on sender; authenticated ordered source state on viewer."""
        with self._lock:
            now = self._check()
            message = self._control(message, self._state_kind)
            if message['serial'] <= self._state_serial:
                raise ValueError('replayed video safety state')
            # Unsafe state always revokes, including when safe updates exhausted their quota.
            if not message['safe']:
                self.revoke()
                return
            self._states.charge(1, now)
            self._state_serial = message['serial']
            self._safe_at = now

    def feedback(self, message):
        with self._lock:
            now = self._check(live=True, sending=True)
            message = self._control(message, self._feedback_kind)
            if message['serial'] <= self._feedback_serial:
                raise ValueError('replayed video feedback')
            self._feedback.charge(1, now)
            self._feedback_serial = message['serial']
            return message

    def seal_frame(self, frame, captured_ns, payload, *, keyframe):
        with self._lock:
            now = self._check(live=True, sending=True)
            if (not v.integer(frame, 0, 2**64-1) or frame <= self._frame
                    or not v.integer(captured_ns, 0, 2**64-1) or type(keyframe) is not bool
                    or not isinstance(payload, bytes) or not 0 < len(payload) <= self._max_frame):
                raise ValueError('invalid video access unit')
            if now - self._last_frame_at < 1 / self._fps:
                raise ValueError('video frame rate exceeded')
            count = (len(payload) + self._max_payload - 1) // self._max_payload
            if count > self._max_fragments or self._seq + count >= 2**64:
                raise ValueError('video fragment or sequence exhausted')
            self._payload.charge(len(payload), now)
            self._packets.charge(count, now)
            self._bytes.charge(len(payload) + count * (HEADER.size + 16), now)
            packets = []
            for index in range(count):
                self._seq += 1
                header = HEADER.pack(self._magic, *(bytes.fromhex(self._offer[k]) for k in
                                     ('stream', 'source', 'destination', 'grant', 'config')),
                                     self._offer['epoch'], self._seq, frame, captured_ns,
                                     len(payload), index, count, int(keyframe))
                fragment = payload[index * self._max_payload:(index + 1) * self._max_payload]
                nonce = bytes(4) + self._seq.to_bytes(8, 'big')
                packets.append(header + crypto_aead_chacha20poly1305_ietf_encrypt(fragment, header, nonce, self._key))
            self._frame, self._last_frame_at = frame, now
            return tuple(packets)

    def _expire(self, now):
        before = len(self._assemblies)
        for frame, item in tuple(self._assemblies.items()):
            if now - item[0] >= self._assembly_seconds:
                self._floor = max(self._floor, frame)
        self._assemblies = {f: item for f, item in self._assemblies.items() if f > self._floor}
        self.assembly_losses += before - len(self._assemblies)

    def expire(self):
        with self._lock:
            self._expire(self._check(live=True))

    def open(self, packet, address, *, ordered=False, admit=None):
        with self._lock:
            now = self._check(live=True, sending=False)
            # Only the bound endpoint spends the budget: charging first let any host on the
            # network drain the real peer's credit with datagrams that were then refused.
            if address != self._endpoint:
                raise ValueError('foreign video endpoint')
            self._packets.charge(1, now)
            self._bytes.charge(min(len(packet), self._max_packet + 1), now)
            if not isinstance(packet, bytes) or not HEADER.size + 16 < len(packet) <= self._max_packet:
                raise ValueError('invalid video packet size')
            header = packet[:HEADER.size]
            magic, stream, source, destination, grant, config, epoch, seq, frame, captured, total, index, count, flag = HEADER.unpack(header)
            if (magic != self._magic or (stream, source, destination, grant, config) != tuple(bytes.fromhex(self._offer[k]) for k in
                    ('stream', 'source', 'destination', 'grant', 'config')) or epoch != self._offer['epoch']):
                raise ValueError('foreign video epoch, grant or configuration')
            age = self._highest - seq
            if age >= self._replay_bits or (age >= 0 and self._seen & (1 << age)):
                raise ValueError('replayed video packet')
            nonce = bytes(4) + seq.to_bytes(8, 'big')
            try:
                payload = crypto_aead_chacha20poly1305_ietf_decrypt(packet[HEADER.size:], header, nonce, self._key)
            except CryptoError:
                raise ValueError('video authentication failed') from None
            if (not 0 < total <= self._max_frame or count != (total + self._max_payload - 1) // self._max_payload
                    or not 0 <= index < count <= self._max_fragments or flag not in (0, 1)
                    or len(payload) != min(self._max_payload, total - index * self._max_payload)):
                raise ValueError('invalid authenticated video fragment')
            self._expire(now)
            if frame <= self._floor:
                raise ValueError('expired or delivered video frame')
            if admit is not None and not admit(len(payload), len(packet), now):
                self._floor = max(self._floor, frame)
                self._assemblies = {f: old for f, old in self._assemblies.items() if f > self._floor}
                self.assembly_losses += 1
                raise ValueError('aggregate video receive budget exceeded')
            metadata = total, count, captured, flag
            item = self._assemblies.get(frame)
            if item and (item[1] != metadata or index in item[2]):
                raise ValueError('inconsistent or duplicate video fragment')
            if seq > self._highest:
                shift = seq - self._highest
                self._seen = ((self._seen << shift) if shift < self._replay_bits else 0) & ((1 << self._replay_bits) - 1)
                self._highest = seq
            self._seen |= 1 << (self._highest - seq)
            if item is None:
                if len(self._assemblies) >= 2:
                    self._floor = max(self._floor, min(self._assemblies))
                    self._assemblies = {f: old for f, old in self._assemblies.items() if f > self._floor}
                    self.assembly_losses += 1
                    if frame <= self._floor:
                        raise ValueError('video frame outside assembly window')
                item = now, metadata, {}
                self._assemblies[frame] = item
            item[2][index] = payload
            if ordered:
                return None
            if len(item[2]) != count:
                return None
            unit = b''.join(item[2][i] for i in range(count))
            self._floor = max(self._floor, frame)
            self._assemblies = {f: old for f, old in self._assemblies.items() if f > self._floor}
            self._received_keyframe = self._received_keyframe or bool(flag)
            return EncodedFrame(epoch, frame, captured, bool(flag), unit, item[0])

    def pop_frame(self, expected=None):
        """Ordered playout only: preserve a later complete delta until its reference arrives."""
        with self._lock:
            now = self._check(live=True, sending=False)
            self._expire(now)
            ready = [f for f, item in self._assemblies.items()
                     if len(item[2]) == item[1][1]]
            keys = [f for f in ready if self._assemblies[f][1][3]]
            frame = expected if expected in ready else (max(keys) if keys else None)
            if frame is None:
                return None
            item = self._assemblies[frame]
            _, count, captured, flag = item[1]
            unit = b''.join(item[2][i] for i in range(count))
            self._floor = max(self._floor, frame)
            self._assemblies = {f: old for f, old in self._assemblies.items() if f > self._floor}
            self._received_keyframe = self._received_keyframe or bool(flag)
            return EncodedFrame(self._offer['epoch'], frame, captured, bool(flag), unit, item[0])

    def send_frame(self, sock, frame, captured_ns, payload, *, keyframe):
        if sock.gettimeout() != 0:
            raise ValueError('video requires non-blocking UDP')
        with self._lock:
            packets = self.seal_frame(frame, captured_ns, payload, keyframe=keyframe)
            sent = 0
            for packet in packets:
                self._check(live=True, sending=True)
                sent += sock.sendto(packet, self._endpoint)
            return sent

    def receive(self, sock):
        if sock.gettimeout() != 0:
            raise ValueError('video requires non-blocking UDP')
        try:
            packet, address = sock.recvfrom(self._max_packet + 1)
        except OSError as exc:
            if getattr(exc, 'winerror', None) == 10040:
                raise ValueError('oversized video datagram') from None
            raise
        return self.open(packet, address)
