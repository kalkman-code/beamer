"""Private audio wire primitives. Creating a channel never opens a socket or captures sound."""

import base64
import ipaddress
import math
import os
import struct

from nacl.bindings import (crypto_aead_chacha20poly1305_ietf_decrypt,
                           crypto_aead_chacha20poly1305_ietf_encrypt)
from nacl.exceptions import CryptoError


HEADER = struct.Struct('!4s16s16s16sQQQ')
MAX_PACKET = 1200
MAX_PAYLOAD = MAX_PACKET - HEADER.size - 16
SAMPLES = 480
EPOCH_SECONDS = 60.
OVERLAP_SECONDS = 2.
# How long a sender waits for audio_renew_accept. Separate from the receiver's 2 s old-key overlap:
# a receiver starved of CPU for a few seconds must not end a stream whose epoch is still valid.
# Renewal starts at 45 s, so 45 + 8 stays inside the 55 s renewal rule and the 60 s epoch.
RENEW_REPLY_SECONDS = 8.
# A half-second Wi-Fi delivery batch must fit without changing the 200 pps refill.
BURST_PACKETS = 64.
STREAM_KIND_PLAYBACK = 'playback'
STREAM_KIND_MIC = 'mic'
STREAM_KINDS = frozenset((STREAM_KIND_PLAYBACK, STREAM_KIND_MIC))
MIC_STREAM_TAG = b'BMIC'


def make_stream_id(kind=STREAM_KIND_PLAYBACK):
    """Allocate a fresh 16-byte stream ID that encodes playback vs microphone routing."""
    if kind not in STREAM_KINDS:
        raise ValueError(f'unsupported audio stream kind: {kind!r}')
    if kind == STREAM_KIND_MIC:
        while True:
            tail = os.urandom(12)
            if any(tail):
                return MIC_STREAM_TAG + tail
    while True:
        raw = os.urandom(16)
        if any(raw) and not raw.startswith(MIC_STREAM_TAG):
            return raw


def stream_kind(ident):
    """Classify a 16-byte or base64url stream ID as playback or microphone."""
    if isinstance(ident, (bytes, bytearray)):
        raw = bytes(ident)
    elif isinstance(ident, str) and len(ident) == 22:
        try:
            raw = base64.b64decode(ident + '==', altchars=b'-_', validate=True)
        except ValueError:
            return STREAM_KIND_PLAYBACK
    else:
        return STREAM_KIND_PLAYBACK
    return STREAM_KIND_MIC if len(raw) == 16 and raw.startswith(MIC_STREAM_TAG) else STREAM_KIND_PLAYBACK


class AudioRateLimitError(ValueError):
    """A transient packet-budget rejection; the channel remains authorised."""


def endpoint(value):
    if not isinstance(value, tuple) or len(value) != 2:
        raise ValueError('audio requires a literal IP and UDP port')
    host, port = value
    if not isinstance(host, str) or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('invalid audio endpoint')
    address = ipaddress.ip_address(host)
    # is_reserved is 240.0.0.0/4, which holds the limited broadcast 255.255.255.255. A
    # subnet-directed broadcast cannot be told from a unicast host without the netmask; the
    # kernel refuses it because audio sockets never set SO_BROADCAST.
    if address.version != 4 or address.is_multicast or address.is_unspecified or address.is_reserved:
        raise ValueError('prototype audio endpoint must be IPv4 unicast')
    return str(address), port


class AudioChannel:
    """One direction/stream, owned and revoked by a live authenticated LinkSession.

    The endpoint must come from authenticated control negotiation. It is never learnt
    from an incoming datagram. A route change revokes this handle and uses a fresh ID.
    """

    def __init__(self, key, stream, source, destination, sending, address, lock, clock, *, kind=None):
        self._key = key
        self._stream, self._source, self._destination = stream, source, destination
        self.kind = stream_kind(stream) if kind is None else kind
        if self.kind not in STREAM_KINDS:
            raise ValueError(f'unsupported audio stream kind: {self.kind!r}')
        self._sending = sending
        self._endpoint = endpoint(address)
        self._lock, self._clock = lock, clock
        self._created = self._updated = self._observed = clock()
        self._credit = BURST_PACKETS
        self._sent = self._highest = -1
        self._seen = 0
        self.epoch = 1
        self._previous = None
        self._native_sender = None

    @property
    def stream_id(self):
        return self._stream

    def revoke(self):
        with self._lock:
            self._key = None
            self._previous = None
            if self._native_sender is not None:
                self._native_sender.cancel()
                self._native_sender = None

    def bind_native_sender(self, sender):
        with self._lock:
            self.live()
            if not self._sending or self._sent != -1 or self._native_sender is not None:
                raise ValueError('audio channel already has an owner or is not sending')
            self._native_sender = sender
            self._update_native_sender()

    def _update_native_sender(self):
        if self._native_sender is not None:
            try:
                self._native_sender.update(self._key, self._stream, self._source,
                                           self._destination, self._created + EPOCH_SECONDS)
            except BaseException:
                self.revoke()
                raise

    def live(self):
        with self._lock:
            now = self._clock()
            if (self._key is None or not math.isfinite(now) or now - self._created >= EPOCH_SECONDS
                    or now < self._observed):
                self.revoke()
                raise ValueError('audio channel revoked or expired')
            self._observed = now
            if self._previous is not None and now >= self._previous[2]:
                self._previous = None
            return now

    def renew(self, key, stream, epoch):
        with self._lock:
            now = self.live()
            if epoch != self.epoch + 1:
                raise ValueError('audio epoch must increase by one')
            self._previous = ((self._stream, self._key, min(now + OVERLAP_SECONDS,
                               self._created + EPOCH_SECONDS)) if not self._sending else None)
            self._key, self._stream, self.epoch = key, stream, epoch
            self._created = now
            self._update_native_sender()

    def _check(self, sending):
        updated = self._updated
        now = self.live()
        if sending is not self._sending:
            raise ValueError('wrong audio direction')
        self._credit = min(BURST_PACKETS, self._credit + (now - updated) * 200)
        self._updated = now
        if self._credit < 1:
            raise AudioRateLimitError('audio packet rate exceeded')
        self._credit -= 1

    def seal(self, seq, sample, captured_ns, opus):
        with self._lock:
            if self._native_sender is not None:
                raise ValueError('audio channel is owned by the native sender')
            self._check(True)
            if (any(type(n) is not int for n in (seq, sample, captured_ns))
                    or not self._sent < seq < 2**64 or sample != seq * SAMPLES
                    or not 0 <= sample < 2**64 or not 0 <= captured_ns < 2**64
                    or not isinstance(opus, bytes) or not 0 < len(opus) <= MAX_PAYLOAD):
                raise ValueError('invalid audio frame or reused sequence')
            header = HEADER.pack(b'AUD2', self._stream, self._source, self._destination,
                                 seq, sample, captured_ns)
            nonce = bytes(4) + seq.to_bytes(8, 'big')
            packet = header + crypto_aead_chacha20poly1305_ietf_encrypt(opus, header, nonce, self._key)
            self._sent = seq
            return packet

    def open(self, packet, address):
        with self._lock:
            if address != self._endpoint:
                raise ValueError('foreign audio endpoint')
            self._check(False)
            if not HEADER.size + 16 < len(packet) <= MAX_PACKET:
                raise ValueError('invalid audio packet size')
            header = packet[:HEADER.size]
            magic, stream, source, destination, seq, sample, captured_ns = HEADER.unpack(header)
            key = self._key if stream == self._stream else (
                self._previous[1] if self._previous is not None and stream == self._previous[0] else None)
            if (magic != b'AUD2' or key is None or source != self._source
                    or destination != self._destination or sample != seq * SAMPLES):
                raise ValueError('foreign audio stream or peer')
            age = self._highest - seq
            if age >= 128 or (age >= 0 and self._seen & (1 << age)):
                raise ValueError('replayed or expired audio packet')
            nonce = bytes(4) + seq.to_bytes(8, 'big')
            try:
                payload = crypto_aead_chacha20poly1305_ietf_decrypt(packet[HEADER.size:], header, nonce, key)
            except CryptoError:
                raise ValueError('audio authentication failed') from None
            if seq > self._highest:
                shift = seq - self._highest
                self._seen = ((self._seen << shift) if shift < 128 else 0) & ((1 << 128) - 1)
                self._highest = seq
            self._seen |= 1 << (self._highest - seq)
            return seq, sample, captured_ns, payload

    def send(self, sock, seq, sample, captured_ns, opus):
        if sock.gettimeout() != 0:
            raise ValueError('audio transport requires a non-blocking socket')
        with self._lock:
            packet = self.seal(seq, sample, captured_ns, opus)
            return sock.sendto(packet, self._endpoint)

    def receive(self, sock):
        if sock.gettimeout() != 0:
            raise ValueError('audio transport requires a non-blocking socket')
        try:
            packet, address = sock.recvfrom(MAX_PACKET + 1)
        except OSError as exc:
            if getattr(exc, 'winerror', None) == 10040:
                raise ValueError('oversized audio datagram') from None
            raise
        return self.open(packet, address)
