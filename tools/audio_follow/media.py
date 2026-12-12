"""AUD1 experimental media primitives; deliberately not imported by Beamer."""

import hashlib
import hmac
import struct

from nacl.bindings import (crypto_aead_chacha20poly1305_ietf_decrypt,
                           crypto_aead_chacha20poly1305_ietf_encrypt)
from nacl.exceptions import CryptoError

RATE = 48000
CHANNELS = 2
SAMPLES = 480
FRAME_BYTES = SAMPLES * CHANNELS * 2
PERIOD = SAMPLES / RATE
HEADER = struct.Struct('!4s16sQQQ')
MAX_PACKET = 1200
MAX_PAYLOAD = MAX_PACKET - HEADER.size - 16


def congestion_bitrate(current, lost, frames):
    """Bounded prototype feedback; recovery requires five seconds without loss."""
    if not 24000 <= current <= 96000 or not 0 <= lost <= frames:
        raise ValueError('invalid congestion feedback')
    if frames >= 100 and lost / frames > .05:
        return max(24000, current // 2)
    if frames >= 500 and lost == 0:
        return min(96000, current + 8000)
    return current


class Cipher:
    """One unidirectional, synthetic session; fresh root and stream per run."""

    def __init__(self, root, stream):
        if len(root) != 32 or len(stream) != 16:
            raise ValueError('root/stream must be 32/16 bytes')
        extracted = hmac.new(stream, root, hashlib.sha256).digest()
        self.key = hmac.new(extracted, b'beamer-audio-prototype-v1/send\x01', hashlib.sha256).digest()
        self.stream = stream
        self.sent = -1
        self.highest = -1
        self.seen = 0

    def seal(self, seq, sample, captured_ns, opus):
        if (not self.sent < seq < 2**64 or not 0 <= sample < 2**64
                or sample != seq * SAMPLES or not 0 <= captured_ns < 2**64
                or not 0 < len(opus) <= MAX_PAYLOAD):
            raise ValueError('invalid frame or reused sequence')
        header = HEADER.pack(b'AUD1', self.stream, seq, sample, captured_ns)
        nonce = b'\0' * 4 + seq.to_bytes(8, 'big')
        packet = header + crypto_aead_chacha20poly1305_ietf_encrypt(opus, header, nonce, self.key)
        self.sent = seq
        return packet

    def open(self, packet):
        if not HEADER.size + 16 < len(packet) <= MAX_PACKET:
            raise ValueError('invalid packet size')
        header = packet[:HEADER.size]
        magic, stream, seq, sample, captured_ns = HEADER.unpack(header)
        if magic != b'AUD1' or stream != self.stream or sample != seq * SAMPLES:
            raise ValueError('wrong stream or sample index')
        age = self.highest - seq
        if age >= 128 or (age >= 0 and self.seen & (1 << age)):
            raise ValueError('replayed or expired packet')
        nonce = b'\0' * 4 + seq.to_bytes(8, 'big')
        try:
            payload = crypto_aead_chacha20poly1305_ietf_decrypt(packet[HEADER.size:], header, nonce, self.key)
        except CryptoError as exc:
            raise ValueError('authentication failed') from exc
        if seq > self.highest:
            shift = seq - self.highest
            self.seen = ((self.seen << shift) if shift < 128 else 0) & ((1 << 128) - 1)
            self.highest = seq
        self.seen |= 1 << (self.highest - seq)
        return seq, sample, captured_ns, payload


class JitterBuffer:
    def __init__(self, delay=0.02, capacity=12):
        if not 0.01 <= delay <= 0.06 or not 8 <= capacity <= 32:
            raise ValueError('jitter bounds exceeded')
        self.delay = delay
        self.capacity = capacity
        self.frames = {}
        self.next = None
        self.deadline = None
        self.last_arrival = None
        self.lost = self.late = self.resets = self.peak = 0

    def push(self, frame, now):
        seq = frame[0]
        if self.next is None:
            self.next = seq
            self.deadline = now + self.delay
        if seq >= self.next + self.capacity and now - self.last_arrival >= self.capacity * PERIOD:
            self.frames.clear()
            self.next = seq
            self.deadline = now + self.delay
            self.resets += 1
        if seq < self.next or seq >= self.next + self.capacity or seq in self.frames:
            self.late += 1
            return False
        self.frames[seq] = frame
        self.last_arrival = now
        self.peak = max(self.peak, len(self.frames))
        return True

    def pop(self, now):
        if self.deadline is None or now < self.deadline:
            return None
        if now - self.deadline > self.capacity * PERIOD:
            if self.frames:
                self.next = max(self.next, max(self.frames) - 2)
                self.frames = {s: f for s, f in self.frames.items() if s >= self.next}
            self.deadline = now
            self.resets += 1
        seq = self.next
        frame = self.frames.pop(seq, None)
        if frame is None:
            frame = (seq, seq * SAMPLES, 0, b'')
            self.lost += 1
        self.next += 1
        self.deadline += PERIOD
        return frame


if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.audio_codec import Opus
