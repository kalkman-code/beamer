"""Bounded multi-source Opus playback mixer for opt-in desktop audio."""

from array import array
from collections import deque
from dataclasses import dataclass, field
import math
import struct
import sys

from core.audio_codec import FRAME_BYTES, PERIOD, SAMPLES, Opus
from core.i18n import N_

CHANNELS = 2
SAMPLE_COUNT = SAMPLES * CHANNELS
MIN_DELAY = 0.020
MAX_DELAY = 0.160
MAX_STALL_DELAY = 0.520
MAX_SOURCES = 4
MAX_QUEUE = 64
MAX_PLC = 3
IDLE_SECONDS = 0.750
# Shrink only after this long with this much unused queue at its lowest point;
# gave the fewest glitches in a 10-minute Mac Wi-Fi trace.
SHRINK_WINDOW = 5.0
STALL_RECOVERY_WINDOW = 1.0
STALL_RECOVERY_PERIOD = .1
SPARE_FRAMES = 3
STALL_SECONDS = MAX_QUEUE * PERIOD
# A tick may play this late at the base output lead; each period the lead grows adds a period.
BASE_LATENESS = .015
MAX_RENDER_LATENESS = .060
# A grown output lead returns one period at a time after this long without a late wake.
LEAD_DECAY_SECONDS = 30.0
LEAD_RECOVERY_PERIOD = .1


@dataclass(frozen=True)
class PlayedFrame:
    source_id: str
    seq: int
    captured_ns: int
    valid: bool
    pcm: bytes


@dataclass
class _Source:
    source_id: str
    delay: float
    gain: float
    decoder: object
    reserve_frames: int = 0
    frames: dict = field(default_factory=dict)
    next_seq: int | None = None
    ready_at: float | None = None
    last_arrival: float | None = None
    last_seq: int | None = None
    observed_seq: int | None = None
    observed_arrival: float | None = None
    jitter: float = 0.0
    phases: deque = field(default_factory=lambda: deque(maxlen=512))
    target_delay: float = MIN_DELAY
    last_impairment: float | None = None
    observed_at: float = 0.0
    transitions: deque = field(default_factory=lambda: deque(maxlen=32))
    stable_since: float | None = None
    stalled_from: float | None = None
    stall_recovery: bool = False
    depths: deque = field(default_factory=deque)
    loss_streak: int = 0
    peak_queue: int = 0
    stats: dict = field(default_factory=lambda: {
        'received': 0, 'played': 0, 'plc': 0, 'silence': 0,
        'lost': 0, 'late': 0, 'shed': 0, 'peak_queue': 0,
        'delay_ms': MIN_DELAY * 1000, 'jitter_ms': 0.0,
        'resets': 0, 'drift_corrections': 0, 'buffer_holds': 0, 'missing': 0,
    })
    finished_at: int | None = None
    started: bool = False
    stopped: bool = False
    skip_pending: bool = False
    skipped_pcm: bytes | None = None
    tail: tuple | None = None


class OutputLead:
    """How far ahead of its tick a rendered frame is scheduled at the native output.

    The mixer queue absorbs network stalls, but not a playback thread that wakes late: queued
    frames are still in this process. A wake later than the lead allows used to shed every queued
    frame whose slot had passed (1,527 of 1,546 sheds in a 600 s playback run).
    The lead now grows by that lateness instead: the output gap has already happened, so no audio
    is lost, and the next wake that late is absorbed. After LEAD_DECAY_SECONDS without one, the
    lead returns a period at a time through a crossfaded skip_slot, so an output whose thread
    wakes on time keeps the base latency.
    """

    def __init__(self, base, cap, *, base_lateness=BASE_LATENESS, decay_seconds=LEAD_DECAY_SECONDS):
        if (not 0 < base_lateness <= MAX_RENDER_LATENESS or not 0 < base <= cap
                or cap - base > MAX_RENDER_LATENESS - base_lateness + 1e-9):
            raise ValueError('output lead exceeds the render lateness limit')
        if not math.isfinite(decay_seconds) or not PERIOD <= decay_seconds <= LEAD_DECAY_SECONDS:
            raise ValueError('output lead decay must be between one period and 30 seconds')
        self.base = self.lead = float(base)
        self.cap = float(cap)
        self.base_lateness = float(base_lateness)
        self.decay_seconds = float(decay_seconds)
        self.grown = self.shrunk = 0
        self._quiet_since = None
        # One observation per output slot, with room for a bounded catch-up burst.
        self._lateness = deque(maxlen=math.ceil(self.decay_seconds / PERIOD) + MAX_QUEUE)

    @property
    def max_lateness(self):
        return round(self.base_lateness + self.lead - self.base, 6)

    def reset(self):
        self.lead = self.base
        self._quiet_since = None
        self._lateness.clear()

    def before_render(self, now, due, mixer):
        """Adjust for the tick due at `due`, which `now` has reached, before it renders."""
        lateness = max(0.0, now - due)
        # A moving maximum preserves protection across recurring wakes. A single
        # expired window must not discard the wake history before the next shrink.
        while self._lateness and self._lateness[-1][1] <= lateness:
            self._lateness.pop()
        self._lateness.append((now, lateness))
        while now - self._lateness[0][0] > self.decay_seconds:
            self._lateness.popleft()
        if self._quiet_since is None:
            self._quiet_since = now
        if lateness > self.max_lateness + 1e-9 and self.lead < self.cap:
            step = math.ceil((lateness - self.max_lateness - 1e-9) / PERIOD) * PERIOD
            self.lead = round(min(self.cap, self.lead + step), 6)
            self.grown += 1
            self._quiet_since = now
            return
        if self.lead <= self.base + 1e-9 or now - self._quiet_since < self.decay_seconds:
            return
        if self._lateness[0][1] + PERIOD > self.max_lateness + 1e-9:
            return
        if mixer.skip_slot():
            self.lead = round(max(self.base, self.lead - PERIOD), 6)
            self.shrunk += 1
            self._quiet_since = now - self.decay_seconds + LEAD_RECOVERY_PERIOD


class AudioMixer:
    def __init__(self, capacity=MAX_QUEUE, decoder_factory=Opus, *, spare_frames=SPARE_FRAMES):
        if not 1 <= capacity <= MAX_QUEUE:
            raise ValueError(f'capacity must be between 1 and {MAX_QUEUE} frames')
        self.capacity = int(capacity)
        if type(spare_frames) is not int or not 0 <= spare_frames < MAX_QUEUE:
            raise ValueError('spare frames must be between zero and 63')
        self.spare_frames = spare_frames
        self._decoder_factory = decoder_factory
        self.sources = {}
        self.master_muted = False
        self.last_render = []
        self.last_deadline = None
        self._next_tick = None
        self._closed = False

    @property
    def source_stats(self):
        return {source_id: self.stats(source_id) for source_id in self.sources}

    def add_source(self, source_id, delay=MIN_DELAY, gain=1.0, *, reserve_frames=0):
        self._ensure_open()
        if not isinstance(source_id, str) or not source_id:
            raise ValueError('source_id must be a non-empty string')
        if source_id in self.sources:
            raise ValueError('source is already registered')
        if len(self.sources) >= MAX_SOURCES:
            raise ValueError('at most four sources may be registered')
        if not MIN_DELAY <= delay <= MAX_DELAY:
            raise ValueError('delay must be between 20 and 160 ms')
        if type(reserve_frames) is not int or not 0 <= reserve_frames <= round(MAX_DELAY / PERIOD):
            raise ValueError('receive reserve exceeds the maximum initial delay')
        delay = max(float(delay), reserve_frames * PERIOD)
        self.sources[source_id] = _Source(source_id, delay, self._gain(gain),
                                          self._decoder_factory(), reserve_frames=reserve_frames)

    def push(self, source_id, frame, now):
        self._ensure_open()
        source = self._source(source_id)
        if not isinstance(frame, tuple) or len(frame) != 4:
            raise ValueError('frame must be (seq, sample_index, captured_ns, opus_payload)')
        seq, sample_index, captured_ns, payload = frame
        if (not isinstance(seq, int) or seq < 0 or sample_index != seq * SAMPLES
                or not isinstance(captured_ns, int) or captured_ns < 0
                or not isinstance(payload, bytes)):
            raise ValueError('invalid authenticated audio frame')
        if source.finished_at is not None and seq >= source.finished_at:
            return False
        now = float(now)
        if (not source.stopped and source.last_arrival is not None
                and now - source.last_arrival > IDLE_SECONDS):
            self._restart(source)
        if source.next_seq is None:
            source.next_seq = seq
            source.ready_at = now + source.delay
            if self._next_tick is None:
                self._next_tick = source.ready_at
        # Even an authenticated frame whose deadline passed is evidence of the
        # link's delay. Measuring only accepted frames hides the worst jitter.
        self._observe_arrival(source, seq, now)
        if seq < source.next_seq or seq in source.frames:
            source.stats['late'] += 1
            source.last_impairment = now
            return False
        if seq >= source.next_seq + self.capacity:
            if source.last_arrival is not None and now - source.last_arrival > STALL_SECONDS:
                self._restart(source)
                source.next_seq = seq
                source.ready_at = now + source.delay
                if self._next_tick is None:
                    self._next_tick = source.ready_at
            else:
                source.stats['late'] += 1
                source.last_impairment = now
                return False
        source.frames[seq] = frame
        source.last_arrival = now
        source.last_seq = seq
        source.stopped = False
        source.stats['received'] += 1
        source.peak_queue = max(source.peak_queue, len(source.frames))
        source.stats['peak_queue'] = source.peak_queue
        if source.reserve_frames and not source.started and now < source.ready_at:
            # A startup burst can fill the reserve long before its nominal wait.
            # Keep the entire contiguous reserve behind the first played frame.
            prefill = round(source.delay / PERIOD) + 1
            if len(source.frames) >= prefill and all(
                    index in source.frames for index in range(source.next_seq, source.next_seq + prefill)):
                source.ready_at = round(now, 9)
                if (self.last_deadline is None or
                        (now >= self.last_deadline + PERIOD
                         and not any(item.started and not item.stopped for item in self.sources.values()))):
                    self._next_tick = min(self._next_tick, source.ready_at)
        return True

    def finish(self, source_id, total_frames):
        source = self._source(source_id)
        if not isinstance(total_frames, int) or total_frames < 0:
            raise ValueError('total_frames must be a non-negative integer')
        if source.finished_at is not None:
            if source.finished_at != total_frames:
                raise ValueError('finished frame count cannot change')
            return
        source.finished_at = total_frames
        source.frames = {seq: frame for seq, frame in source.frames.items() if seq < total_frames}

    def render(self, now, *, max_lateness=0.0):
        self._ensure_open()
        if not math.isfinite(max_lateness) or not 0 <= max_lateness <= MAX_RENDER_LATENESS:
            raise ValueError('render lateness must be between zero and 60 ms')
        now = float(now)
        if self._next_tick is None or now + 1e-9 < self._next_tick:
            return None
        lateness = now - self._next_tick
        # A scheduled native output can still play a late worker tick. Discard
        # only deadlines outside its lead, retaining a bounded catch-up window.
        skipped = (max(0, math.ceil((lateness - max_lateness - 1e-9) / PERIOD))
                   if max_lateness else max(0, int((lateness + 1e-9) / PERIOD)))
        deadline = round(self._next_tick + skipped * PERIOD, 9)
        if now - self._next_tick > STALL_SECONDS:
            self.last_deadline = deadline
            self._next_tick = deadline + PERIOD
            self.last_render = []
            for source in self.sources.values():
                if source.next_seq is not None and not source.stopped:
                    self._restart(source)
            return None
        for source in self.sources.values():
            if (skipped and not source.stopped and source.next_seq is not None and source.ready_at is not None
                    and source.ready_at <= deadline):
                # Skipped output slots follow the same policy as played ones: a queued
                # frame is stale, an empty queue is a stall that keeps its slot.
                for _ in range(skipped):
                    frame = source.frames.pop(source.next_seq, None)
                    if frame is not None:
                        pcm = source.decoder.decode(frame[3])
                        if source.skipped_pcm is None:
                            source.skipped_pcm = pcm
                        source.stats['shed'] += 1
                    elif (not source.frames and source.finished_at is None
                            and source.delay + PERIOD <= MAX_STALL_DELAY + 1e-9):
                        if source.stalled_from is None:
                            source.stalled_from = source.delay
                        source.delay += PERIOD
                        source.stall_recovery = True
                        source.stats['buffer_holds'] += 1
                        source.stable_since = now
                        source.depths.clear()
                        continue
                    else:
                        source.decoder.decode(b'')
                        source.stats['missing'] += 1
                    source.next_seq += 1
                for seq in [seq for seq in source.frames if seq < source.next_seq]:
                    source.frames.pop(seq)
                    source.stats['shed'] += 1
                source.last_impairment = now
        self.last_deadline = deadline
        self._next_tick = deadline + PERIOD

        played = []
        for source in self.sources.values():
            frame = self._pop(source, now, deadline)
            if frame is not None:
                played.append(frame)
        self.last_render = played
        if not played:
            return None
        if self.master_muted:
            return bytes(FRAME_BYTES)
        if len(played) == 1 and self.sources[played[0].source_id].gain == 1.0:
            return played[0].pcm
        accum = [0.0] * SAMPLE_COUNT
        for item in played:
            samples = struct.unpack('<' + 'h' * SAMPLE_COUNT, item.pcm)
            gain = self.sources[item.source_id].gain
            for index, sample in enumerate(samples):
                accum[index] += sample * gain
        values = [max(-32768, min(32767, round(sample))) for sample in accum]
        if sys.byteorder == 'little':
            return struct.pack('<' + 'h' * SAMPLE_COUNT, *values)
        return array('h', values).tobytes()

    def skip_slot(self):
        """Advance the output timeline one period, crossfading over each source's dropped frame.

        Lets the output lead shrink by a period with neither a gap nor an overlap. Only when
        every playing source has its next two frames queued; returns whether it happened.
        """
        playing = [source for source in self.sources.values()
                   if source.started and not source.stopped and source.next_seq is not None]
        if (self._next_tick is None or not playing
                or any(source.skip_pending or source.next_seq not in source.frames
                       or source.next_seq + 1 not in source.frames for source in playing)):
            return False
        for source in playing:
            source.skip_pending = True
        self._next_tick = round(self._next_tick + PERIOD, 9)
        return True

    def remove_source(self, source_id):
        source = self.sources.pop(source_id)
        source.decoder.close()
        if not self.sources:
            self._next_tick = None

    def set_gain(self, source_id, gain):
        self._source(source_id).gain = self._gain(gain)

    def stats(self, source_id):
        source = self._source(source_id)
        stats = dict(source.stats)
        stats['queued'] = len(source.frames)
        stats['active'] = not source.stopped and source.next_seq is not None
        stats['delay_ms'] = round(source.delay * 1000, 3)
        stats['target_delay_ms'] = round(source.target_delay * 1000, 3)
        stats['delay_transitions'] = list(source.transitions)
        stats['quality'] = ('degraded' if source.last_impairment is not None
                            and source.observed_at - source.last_impairment < 2 else 'ok')
        return stats

    def close(self):
        if self._closed:
            return
        for source in self.sources.values():
            close = getattr(source.decoder, 'close', None)
            if close:
                close()
        self._closed = True

    def __enter__(self):
        self._ensure_open()
        return self

    def __exit__(self, *_):
        self.close()

    def _pop(self, source, now, deadline):
        source.observed_at = now
        if source.next_seq is None or source.ready_at is None or deadline < source.ready_at:
            return None
        if source.stopped:
            return None
        if source.last_arrival is not None and now - source.last_arrival > IDLE_SECONDS and not source.frames:
            self._restart(source)
            return None
        if source.finished_at is not None and source.next_seq >= source.finished_at:
            source.stopped = True
            return None

        window = STALL_RECOVERY_WINDOW if source.stall_recovery else SHRINK_WINDOW
        spare_frames = self.spare_frames
        if source.reserve_frames:
            # Queue depth includes the due frame as well as the reserve behind it.
            spare_frames = max(spare_frames, source.reserve_frames + 1)
        source.depths.append((now, len(source.frames)))
        while now - source.depths[0][0] > window:
            source.depths.popleft()
        discarded, source.skipped_pcm = source.skipped_pcm, None
        if source.skip_pending:
            source.skip_pending = False
            if source.next_seq in source.frames:
                skipped = source.decoder.decode(source.frames.pop(source.next_seq)[3])
                if discarded is None:
                    discarded = skipped
                source.next_seq += 1
                source.stats['shed'] += 1
        if (discarded is None and source.stable_since is not None
                and now - source.stable_since >= window
                and min(depth for _, depth in source.depths) > spare_frames
                and source.next_seq in source.frames):
            # The queue never fell below the spare margin for a whole window: drop one
            # frame. It is still decoded so the Opus state stays continuous.
            old_delay = source.delay
            discarded = source.decoder.decode(source.frames.pop(source.next_seq)[3])
            source.next_seq += 1
            source.delay = max(MIN_DELAY, source.reserve_frames * PERIOD, source.delay - PERIOD)
            source.stats['shed'] += 1
            source.stats['drift_corrections'] += 1
            self._transition(source, now, old_delay, N_('spare buffer'))
            # Drain an isolated stall at a bounded 10% catch-up rate after a quiet
            # second. Ordinary clock correction retains its longer measurement window.
            recovery_period = STALL_RECOVERY_PERIOD if source.stall_recovery else 1.
            source.stable_since = now - window + recovery_period
            source.depths = deque((at, depth - 1) for at, depth in source.depths)
        elif (source.stall_recovery and source.stable_since is not None
                and now - source.stable_since >= window
                and min(depth for _, depth in source.depths) <= spare_frames):
            source.stall_recovery = False
            source.stable_since = now
            source.depths.clear()

        seq = source.next_seq
        frame = source.frames.pop(seq, None)
        advance = True
        recovering = bool(source.loss_streak)
        if frame is None:
            if (source.started and not source.frames and source.finished_at is None
                    and source.delay + PERIOD <= MAX_STALL_DELAY + 1e-9):
                # Preserve the delayed sequence during a bounded delivery blackout.
                # Concealment is still counted; no future audio can be reconstructed.
                advance = False
                if source.stalled_from is None:
                    source.stalled_from = source.delay
                source.delay += PERIOD
                source.stall_recovery = True
                source.stats['buffer_holds'] += 1
                source.stable_since = now
                source.depths.clear()
            else:
                # Later frames already queued: this one is lost, which says nothing
                # about spare buffer, so the shrink window keeps running.
                source.stats['missing'] += 1
            source.last_impairment = now
            source.loss_streak += 1
            if source.loss_streak <= MAX_PLC:
                pcm = source.decoder.decode(b'')
                pcm = self._fade(pcm, 1 - (source.loss_streak - 1) / MAX_PLC,
                                 1 - source.loss_streak / MAX_PLC)
                source.stats['plc'] += 1
            else:
                pcm = bytes(FRAME_BYTES)
                source.stats['silence'] += 1
                if advance:
                    source.stats['lost'] += 1
            captured_ns = 0
            valid = False
        else:
            _, _, captured_ns, payload = frame
            pcm = source.decoder.decode(payload)
            if source.loss_streak:
                pcm = self._fade(pcm, max(0, 1 - source.loss_streak / MAX_PLC), 1)
            elif discarded is not None:
                # Crossfade a deliberate recovery skip rather than splice waveforms.
                pcm = self._crossfade(discarded, pcm)
            source.loss_streak = 0
            if source.stalled_from is not None:
                self._transition(source, now, source.stalled_from, N_('link stall'))
                source.stalled_from = None
            source.stats['played'] += 1
            if source.stable_since is None:
                source.stable_since = now
            valid = True
        source.stats['delay_ms'] = round(source.delay * 1000, 3)
        if len(pcm) != FRAME_BYTES:
            raise ValueError('decoder must return one 10 ms stereo s16 frame')
        if source.tail is not None and (frame is None or recovering):
            pcm = self._join_concealment(pcm, source.tail)
        source.tail = struct.unpack_from('<hh', pcm, FRAME_BYTES - 4)
        source.started = True
        if advance:
            source.next_seq += 1
        if source.finished_at is not None and source.next_seq >= source.finished_at:
            source.stopped = True
        return PlayedFrame(source.source_id, seq, captured_ns, valid, pcm)

    @staticmethod
    def _join_concealment(pcm, tail):
        # PLC predicts a waveform whose phase need not match the returning packet.
        # Gain fades alone leave a step. Remove that step over the first millisecond,
        # retaining the packet's remaining samples and adding no playback latency.
        values = list(struct.unpack('<' + 'h' * SAMPLE_COUNT, pcm))
        ramp = 48
        for sample in range(ramp):
            weight = sample / (ramp - 1)
            for channel in range(CHANNELS):
                index = sample * CHANNELS + channel
                # A convex blend cannot add clipping to an unclipped transient.
                values[index] = round(tail[channel] * (1 - weight) + values[index] * weight)
        return struct.pack('<' + 'h' * SAMPLE_COUNT, *values)

    @staticmethod
    def _fade(pcm, start, end):
        samples = struct.unpack('<' + 'h' * SAMPLE_COUNT, pcm)
        return struct.pack('<' + 'h' * SAMPLE_COUNT, *(round(sample *
            (start + (end - start) * (index // CHANNELS) / (SAMPLES - 1)))
            for index, sample in enumerate(samples)))

    @staticmethod
    def _crossfade(previous, current):
        before = struct.unpack('<' + 'h' * SAMPLE_COUNT, previous)
        after = struct.unpack('<' + 'h' * SAMPLE_COUNT, current)
        return struct.pack('<' + 'h' * SAMPLE_COUNT, *(round(left + (right - left)
            * (index // CHANNELS) / (SAMPLES - 1))
            for index, (left, right) in enumerate(zip(before, after))))

    def _observe_arrival(self, source, seq, now):
        source.observed_at = now
        if source.observed_seq is not None and seq <= source.observed_seq:
            return
        if source.observed_arrival is not None:
            deviation = abs(now - source.observed_arrival - (seq - source.observed_seq) * PERIOD)
            source.jitter += (deviation - source.jitter) / 16
            source.stats['jitter_ms'] = round(source.jitter * 1000, 3)
        source.observed_seq, source.observed_arrival = seq, now
        source.phases.append((now, now - seq * PERIOD))
        while source.phases and now - source.phases[0][0] > SHRINK_WINDOW:
            source.phases.popleft()
        phases = [phase for _, phase in source.phases]
        variation = max(phases) - min(phases)
        wanted = (MIN_DELAY if variation <= .002 else
                  max(MIN_DELAY, math.ceil((variation + MIN_DELAY - 1e-9) / PERIOD) * PERIOD))
        if wanted > MAX_DELAY:
            source.last_impairment = now
        # Diagnostic once playing: growth then comes from real stalls and shrinking
        # from measured spare queue, never from this max-min estimate.
        source.target_delay = min(MAX_DELAY, wanted)
        if source.started or source.ready_at is None or source.target_delay <= source.delay:
            return
        # Before the first frame plays, growing costs nothing: start later instead.
        old_delay = source.delay
        source.delay = source.target_delay
        source.ready_at += source.delay - old_delay
        source.stats['delay_ms'] = round(source.delay * 1000, 3)
        self._transition(source, now, old_delay, N_('arrival variation'))

    @staticmethod
    def _transition(source, now, old_delay, reason):
        source.transitions.append(dict(at=now, reason=reason, seq=source.next_seq,
                                       queued=len(source.frames), before_ms=round(old_delay * 1000, 3),
                                       after_ms=round(source.delay * 1000, 3)))

    def _restart(self, source):
        close = getattr(source.decoder, 'close', None)
        if close:
            close()
        source.decoder = self._decoder_factory()
        source.frames.clear()
        source.next_seq = None
        source.ready_at = None
        source.last_arrival = None
        source.last_seq = None
        source.observed_seq = source.observed_arrival = None
        source.delay = max(MIN_DELAY, source.reserve_frames * PERIOD)
        source.jitter = 0.0
        source.phases.clear()
        source.target_delay = source.delay
        source.last_impairment = source.observed_at
        source.stable_since = None
        source.stalled_from = None
        source.stall_recovery = False
        source.depths.clear()
        source.loss_streak = 0
        source.started = False
        source.stopped = True
        source.skip_pending = False
        source.skipped_pcm = None
        source.tail = None
        source.stats['resets'] += 1
        source.stats['delay_ms'] = round(source.delay * 1000, 3)

    @staticmethod
    def _gain(gain):
        if not isinstance(gain, (int, float)) or not math.isfinite(gain) or not 0 <= gain <= 2:
            raise ValueError('gain must be between 0 and 2')
        return float(gain)

    def _source(self, source_id):
        try:
            return self.sources[source_id]
        except KeyError:
            raise KeyError(f'unknown audio source: {source_id}') from None

    def _ensure_open(self):
        if self._closed:
            raise RuntimeError('mixer is closed')
