"""Process-wide video admission and packet pacing, below local input/audio work.

One media event-loop owns these objects. Priority signals are local observations,
never remote permission. No native calls, sleeping or input/audio queue writes.
"""

from dataclasses import dataclass
import math
import time
import threading

from core import video_contract as v
from core.video_wire import MAX_FRAME, MAX_PACKET, MAX_PAYLOAD, HEADER, _locked


def _number(value, low=0.):
    return type(value) in (int, float) and math.isfinite(value) and value >= low


class VideoBudget:
    def __init__(self):
        self._lock = threading.RLock()
        self._routes = {}
        self._at = None
        self._wire_credit = float(MAX_PACKET)
        self._payload_credit = float(MAX_PAYLOAD)
        self._blocked = False
        self._receive_at = None
        self._receive_payload = float(2 * MAX_FRAME)
        self._receive_wire = float(2 * MAX_FRAME * 1.2)

    @_locked
    def add(self, stream, source, destination, profile):
        if (any(not v.identity(i) for i in (stream, source, destination))
                or source == destination or stream in self._routes
                or not isinstance(profile, str) or profile not in v.PROFILES
                or len(self._routes) >= 6
                or sum(r['source'] == source for r in self._routes.values()) >= 3
                or sum(r['destination'] == destination for r in self._routes.values()) >= 3):
            raise ValueError('video route or view budget exceeded')
        reached = {destination}
        for _ in range(6):
            reached |= {r['destination'] for r in self._routes.values() if r['source'] in reached}
        if source in reached:
            raise ValueError('video viewing cycle')
        self._routes[stream] = dict(source=source, destination=destination, profile=profile,
                                    rate=v.PROFILES[profile][3], credit=float(MAX_PAYLOAD), at=None)

    @_locked
    def remove(self, stream):
        self._routes.pop(stream, None)

    @_locked
    def update(self, stream, profile, bitrate):
        if (not isinstance(profile, str) or profile not in v.PROFILES
                or not _number(bitrate, 1) or bitrate > v.PROFILES[profile][3]):
            raise ValueError('invalid video rate')
        self._routes[stream].update(profile=profile, rate=bitrate)

    @_locked
    def allocations(self):
        total = sum(r['rate'] for r in self._routes.values())
        scale = min(1., 10_000_000 / total) if total else 1.
        # This process-wide cap is stricter than each source/viewer cap alone.
        return {s: r['rate'] * scale for s, r in self._routes.items()}

    @_locked
    def priority(self, *, input_pending=False, audio_pending=False, input_delay_ms=0., audio_ok=True):
        self._blocked = (type(input_pending) is not bool or type(audio_pending) is not bool
                         or type(audio_ok) is not bool or not _number(input_delay_ms)
                         or input_pending or audio_pending or input_delay_ms > 5 or not audio_ok)

    @_locked
    def allow(self, stream, payload_bytes, wire_bytes, now):
        if (stream not in self._routes or not _number(now)
                or not v.integer(payload_bytes, 1, MAX_PAYLOAD)
                or not v.integer(wire_bytes, payload_bytes + HEADER.size + 16, MAX_PACKET)):
            return False
        if self._at is not None and now < self._at:
            self._blocked = True
            return False
        elapsed = 0. if self._at is None else now - self._at
        self._at = now
        self._wire_credit = min(MAX_PACKET, self._wire_credit + elapsed * 12_000_000 / 8)
        self._payload_credit = min(MAX_PAYLOAD, self._payload_credit + elapsed * 10_000_000 / 8)
        route = self._routes[stream]
        elapsed = 0. if route['at'] is None else now - route['at']
        route['at'] = now
        route['credit'] = min(MAX_PAYLOAD, route['credit'] + elapsed * self.allocations()[stream] / 8)
        if (self._blocked or payload_bytes > min(self._payload_credit, route['credit'])
                or wire_bytes > self._wire_credit):
            return False
        self._payload_credit -= payload_bytes
        self._wire_credit -= wire_bytes
        route['credit'] -= payload_bytes
        return True

    @_locked
    def receive(self, stream, payload_bytes, wire_bytes, now):
        """Authenticated ingress; allow a bounded radio burst, never unbounded storage."""
        if (stream not in self._routes or not _number(now)
                or (self._receive_at is not None and now < self._receive_at)):
            return False
        elapsed = 0. if self._receive_at is None else now - self._receive_at
        self._receive_at = now
        self._receive_payload = min(2 * MAX_FRAME, self._receive_payload + elapsed * 10_000_000 / 8)
        self._receive_wire = min(2 * MAX_FRAME * 1.2, self._receive_wire + elapsed * 12_000_000 / 8)
        if payload_bytes > self._receive_payload or wire_bytes > self._receive_wire:
            return False
        self._receive_payload -= payload_bytes
        self._receive_wire -= wire_bytes
        return True


@dataclass(frozen=True)
class VideoTarget:
    profile: str
    bitrate: int


class VideoRate:
    def __init__(self, ceiling, initial=None):
        if ceiling not in v.PROFILES:
            raise ValueError('invalid video profile')
        self.ceiling = ceiling
        initial = initial or ceiling
        if initial not in v.PROFILES or not all(a <= b for a, b in zip(v.PROFILES[initial], v.PROFILES[ceiling])):
            raise ValueError('invalid initial video tier')
        self.target = VideoTarget(initial, v.PROFILES[initial][3])
        self._at = None
        self._healthy_since = None

    def observe(self, now, *, received, lost, delay_ms):
        if (not _number(now) or (self._at is not None and now < self._at)
                or not v.integer(received, 0, 1000) or not v.integer(lost, 0, 1000)
                or received + lost > 1000 or not v.integer(delay_ms, 0, 1000)):
            raise ValueError('invalid congestion observation')
        if self._at is not None and now - self._at < .25:
            return self.target
        continuous = self._at is not None and now - self._at <= 1.
        self._at = now
        profile, bitrate = self.target.profile, self.target.bitrate
        tiers = ('low', 'small', 'expanded', 'maximised')
        pressure = lost > .02 * (received + lost) or delay_ms >= 80 or received + lost == 0
        if pressure:
            self._healthy_since = None
            if bitrate > v.PROFILES[profile][3] * .5:
                bitrate = max(int(v.PROFILES[profile][3] * .5), int(bitrate * .75))
            elif profile != 'low':
                profile = tiers[tiers.index(profile) - 1]
                bitrate = v.PROFILES[profile][3]
        else:
            if self._healthy_since is None or not continuous:
                self._healthy_since = now
            if now - self._healthy_since >= 10:
                if bitrate < v.PROFILES[profile][3]:
                    bitrate = min(v.PROFILES[profile][3], int(bitrate * 1.1))
                elif profile != self.ceiling:
                    profile = tiers[tiers.index(profile) + 1]
                    bitrate = v.PROFILES[profile][3] // 2
                self._healthy_since = now
        self.target = VideoTarget(profile, bitrate)
        return self.target


class VideoSender:
    def __init__(self, channel, budget, *, clock=time.monotonic, rate=None):
        self._lock = channel._lock
        self.channel, self.budget, self.clock = channel, budget, clock
        self.binding = channel.binding
        self.stream = self.binding['stream']
        self._packets = ()
        self._index = 0
        self._closed = False
        self._deadline = 0.
        self._keyframe = False
        self.needs_keyframe = True
        self.rate = rate or VideoRate(channel.ceiling_profile, self.binding['profile'])
        if self.rate.ceiling != channel.ceiling_profile:
            raise ValueError('video rate belongs to a different grant ceiling')
        self._feedback_at = self.clock()
        self._keyframe_at = -math.inf
        budget.add(self.stream, self.binding['source'], self.binding['destination'], self.binding['profile'])
        with self._lock:
            try:
                channel.attach_worker(self._close, sending=True)
                if self._closed:
                    raise ValueError('video revoked during worker attachment')
                self._apply_rate(self.rate.target)
            except ValueError:
                budget.remove(self.stream)
                raise

    @property
    @_locked
    def pending_bytes(self):
        return sum(map(len, self._packets[self._index:]))

    def _drop(self):
        self._packets = ()
        self._index = 0
        self.needs_keyframe = True

    @_locked
    def _close(self):
        self._closed = True
        self._drop()
        self.budget.remove(self.stream)

    @property
    def target(self):
        return self.rate.target

    def _apply_rate(self, target):
        # A different native envelope needs reconfigure/accept/new IDR first.
        # Until then only lower the old envelope's packet rate.
        self.budget.update(self.stream, self.binding['profile'],
                           min(target.bitrate, v.PROFILES[self.binding['profile']][3]))

    @_locked
    def feedback(self, message):
        """Dispatcher must supply this only from the authenticated control link."""
        message = self.channel.feedback(message)
        self._feedback_at = self.clock()
        target = self.rate.observe(self._feedback_at, received=message['received'],
                                   lost=message['lost'], delay_ms=message['delay_ms'])
        self._apply_rate(target)
        if message['keyframe'] and not (self._packets and self._keyframe):
            self._drop()
        return target

    @_locked
    def keyframe_due(self):
        self.tick()
        now = self.clock()
        if self._closed or not self.needs_keyframe or now - self._keyframe_at < .5:
            return False
        self._keyframe_at = now
        return True

    @_locked
    def queue(self, frame, captured_ns, payload, *, keyframe):
        self.tick()
        if self._closed:
            return False
        if self._packets:
            self._drop()
        if self.needs_keyframe and keyframe is not True:
            return False
        if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_FRAME:
            raise ValueError('invalid access unit')
        rate = self.budget.allocations()[self.stream]
        if len(payload) * 8 / rate > .12:
            self._drop()
            return False
        try:
            packets = self.channel.seal_frame(frame, captured_ns, payload, keyframe=keyframe)
        except ValueError:
            if self._closed:
                return False
            raise
        if self._closed:
            return False
        self._packets = packets
        self._index, self._keyframe = 0, keyframe
        self._deadline = self.clock() + .15
        return True

    @_locked
    def tick(self):
        if self._closed:
            return
        try:
            self.channel.check_live()
        except ValueError:
            self._close()
            return
        if self._packets and self.clock() >= self._deadline:
            self._drop()
        if self.clock() - self._feedback_at >= 1.:
            self._feedback_at = self.clock()
            self._apply_rate(self.rate.observe(self.clock(), received=0, lost=0, delay_ms=0))

    @_locked
    def step(self, sock):
        self.tick()
        if self._closed or not self._packets:
            return False
        packet = self._packets[self._index]
        if not self.budget.allow(self.stream, len(packet) - HEADER.size - 16, len(packet), self.clock()):
            return False
        try:
            sent = self.channel.send_packet(sock, packet)
        except BlockingIOError:
            return False
        except ValueError:
            self._close()
            return False
        except OSError:
            self._drop()
            return False
        if sent != len(packet):
            self._drop()
            return False
        self._index += 1
        if self._index == len(self._packets):
            self._packets = ()
            self._index = 0
            self.needs_keyframe = False
        return True


class VideoPump:
    """Bounded work per turn. Call from a media loop, at least every 50 ms idle.

    Busy senders need packet-cadence ticks (normally 1 ms), independent of native
    decode. Input/audio queues and ACK measurements supply priority on every turn.
    """

    def __init__(self, budget):
        self.budget = budget
        self._senders = []
        self._receivers = []
        self._turn = 0

    def add_sender(self, sender, sock):
        if (sender.budget is not self.budget or len(self._senders) >= 3
                or any(s is sender for s, _ in self._senders) or sock.gettimeout() != 0):
            raise ValueError('invalid video pump sender')
        self._senders.append((sender, sock))

    def add_receiver(self, receiver):
        if receiver.budget is not self.budget or receiver in self._receivers or len(self._receivers) >= 3:
            raise ValueError('invalid video pump receiver')
        self._receivers.append(receiver)

    def tick(self, **priority):
        self.budget.priority(**priority)
        for receiver in self._receivers:
            receiver.tick()
        self._receivers = [r for r in self._receivers if not r._closed]
        for sender, _ in self._senders:
            sender.tick()
        self._senders = [(s, sock) for s, sock in self._senders if not s._closed]
        count = len(self._senders)
        for offset in range(count):
            index = (self._turn + offset) % count
            sender, sock = self._senders[index]
            if sender.step(sock):
                self._turn = (index + 1) % count
                return True
        return False
