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
MAX_SHRINK_WINDOW = 30.0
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
MAX_PROGRAMME_INPUTS = 16
MAX_DESTINATION_BUSES = 8
MAX_PROGRAMME_QUEUE = 8
_METER_ATTACK = 0.65
_METER_RELEASE = 0.85
_SILENCE_FRAME = bytes(FRAME_BYTES)


def pcm_level(pcm: bytes) -> float:
    """Return a bounded 0.0..1.0 perceptual level for one 48 kHz 10 ms stereo PCM frame."""
    if not pcm or len(pcm) < 4:
        return 0.0
    samples = array('h')
    samples.frombytes(pcm)
    if sys.byteorder != 'little':
        samples.byteswap()
    # Sample both channels every four stereo frames, including right-only sources.
    total = 0.0
    count = 0
    for left, right in zip(samples[::8], samples[1::8]):
        total += left * left + right * right
        count += 2
    if not count or total <= 0.0:
        return 0.0
    rms = math.sqrt(total / count) / 32768.0
    if rms <= 1e-4:
        return 0.0
    # Log-shaped perceptual meter (-54 dB .. 0 dB mapped cleanly to 0.0 .. 1.0).
    db = 20.0 * math.log10(min(1.0, rms))
    return max(0.0, min(1.0, (db + 54.0) / 54.0))


def smooth_level(previous: float, current: float) -> float:
    """Apply fast attack and gentle release smoothing for UI level meters."""
    if current >= previous:
        return previous + (current - previous) * _METER_ATTACK
    value = previous * _METER_RELEASE
    return 0.0 if value < 0.005 else value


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
    recovery_window: float = STALL_RECOVERY_WINDOW
    last_shed_at: float | None = None
    depths: deque = field(default_factory=deque)
    loss_streak: int = 0
    peak_queue: int = 0
    stats: dict = field(default_factory=lambda: {
        'received': 0, 'played': 0, 'plc': 0, 'silence': 0,
        'lost': 0, 'late': 0, 'shed': 0, 'peak_queue': 0,
        'delay_ms': MIN_DELAY * 1000, 'jitter_ms': 0.0,
        'resets': 0, 'drift_corrections': 0, 'buffer_holds': 0, 'missing': 0, 'stalled': 0,
    })
    finished_at: int | None = None
    started: bool = False
    stopped: bool = False
    level: float = 0.0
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
        self._master_gain = 1.0
        self.master_muted = False
        self.master_level = 0.0
        self.last_render = []
        self.last_deadline = None
        self._next_tick = None
        self._closed = False

    @property
    def source_stats(self):
        return {source_id: self.stats(source_id) for source_id in self.sources}

    @property
    def master_gain(self):
        return self._master_gain

    @master_gain.setter
    def master_gain(self, gain):
        if type(gain) not in (int, float) or not 0 <= gain <= 1:
            raise ValueError('master gain must be between 0 and 1')
        self._master_gain = float(gain)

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
                        self._hold_buffer(source, now)
                        continue
                    else:
                        source.decoder.decode(b'')
                        source.stats['missing'] += 1
                        if not source.frames:
                            source.stats['stalled'] += 1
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
        played_ids = {item.source_id for item in played}
        for source_id, source in self.sources.items():
            if source_id not in played_ids:
                source.level = smooth_level(source.level, 0.0)
        if not played:
            self.master_level = smooth_level(self.master_level, 0.0)
            return None
        for item in played:
            source = self.sources[item.source_id]
            raw_level = pcm_level(item.pcm) if source.gain > 0.0 else 0.0
            source.level = smooth_level(source.level, min(1.0, raw_level * min(1.0, source.gain)))
        # The output fader leaves source meters and decoder timelines running.
        master_gain = self._master_gain
        if self.master_muted or master_gain == 0.0:
            self.master_level = smooth_level(self.master_level, 0.0)
            return _SILENCE_FRAME
        if len(played) == 1 and self.sources[played[0].source_id].gain == 1.0:
            result = played[0].pcm
            if master_gain == 1.0:
                self.master_level = smooth_level(self.master_level, self.sources[played[0].source_id].level)
                return result
            values = struct.unpack('<' + 'h' * SAMPLE_COUNT, result)
        else:
            accum = [0.0] * SAMPLE_COUNT
            for item in played:
                samples = struct.unpack('<' + 'h' * SAMPLE_COUNT, item.pcm)
                gain = self.sources[item.source_id].gain
                for index, sample in enumerate(samples):
                    accum[index] += sample * gain
            values = [max(-32768, min(32767, round(sample))) for sample in accum]
        if master_gain != 1.0:
            # Scale the final clipped mix so even fully saturated sums obey the fader.
            values = [round(sample * master_gain) for sample in values]
        if sys.byteorder == 'little':
            result = struct.pack('<' + 'h' * SAMPLE_COUNT, *values)
        else:
            result = array('h', values).tobytes()
        self.master_level = smooth_level(self.master_level, pcm_level(result))
        return result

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

    def source_levels(self):
        return {source_id: round(source.level, 3) for source_id, source in self.sources.items()}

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

        if (source.last_shed_at is not None
                and now - source.last_shed_at > max(SHRINK_WINDOW, source.recovery_window)):
            source.recovery_window = STALL_RECOVERY_WINDOW
            source.last_shed_at = None
        window = (STALL_RECOVERY_WINDOW if source.stall_recovery
                  else max(SHRINK_WINDOW, source.recovery_window))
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
            source.last_shed_at = now
            self._transition(source, now, old_delay, N_('spare buffer'))
            if (source.stall_recovery and source.delay <= MAX_DELAY
                    and source.recovery_window >= SHRINK_WINDOW):
                source.stall_recovery = False
                source.stable_since = now
                source.depths.clear()
            else:
                recovery_period = STALL_RECOVERY_PERIOD if source.stall_recovery else 1.
                source.stable_since = now - window + recovery_period
                source.depths = deque((at, depth - 1) for at, depth in source.depths)
        elif (source.stall_recovery and source.stable_since is not None
                and now - source.stable_since >= window
                and min(depth for _, depth in source.depths) <= spare_frames):
            # Slow clocks consume the extra delay without leaving a frame to shed.
            peak = max(depth for _, depth in source.depths)
            measured = max(MIN_DELAY, source.reserve_frames * PERIOD, peak * PERIOD)
            if measured < source.delay - 1e-9:
                old_delay = source.delay
                source.delay = measured
                source.stats['drift_corrections'] += 1
                self._transition(source, now, old_delay, N_('arrival variation'))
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
                self._hold_buffer(source, now)
            else:
                # Later frames already queued: this one is lost, which says nothing
                # about spare buffer, so the shrink window keeps running.
                source.stats['missing'] += 1
                if not source.frames:
                    source.stats['stalled'] += 1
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
    def _hold_buffer(source, now):
        if source.stalled_from is None:
            source.stalled_from = source.delay
        source.delay += PERIOD
        guard = max(SHRINK_WINDOW, source.recovery_window)
        if source.last_shed_at is not None and now - source.last_shed_at <= guard:
            source.recovery_window = (
                SHRINK_WINDOW if source.recovery_window < SHRINK_WINDOW
                else min(MAX_SHRINK_WINDOW, source.recovery_window * 2)
            )
            source.last_shed_at = None
        source.stall_recovery = (source.delay > MAX_DELAY
                                 or source.recovery_window < SHRINK_WINDOW)
        source.stats['buffer_holds'] += 1
        source.stable_since = now
        source.depths.clear()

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
        source.recovery_window = STALL_RECOVERY_WINDOW
        source.last_shed_at = None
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


@dataclass
class _ProgrammeInput:
    input_id: str
    destination: str
    gain: float = 1.0
    muted: bool = False
    queue: deque = field(default_factory=lambda: deque(maxlen=MAX_PROGRAMME_QUEUE))
    helper_queues: dict = field(default_factory=dict)
    level: float = 0.0
    dropped: int = 0


def _mix_pcm_frames(frames_with_gains):
    """Mix (pcm, gain) pairs into one clipped 48 kHz stereo 10 ms PCM frame."""
    active = [(pcm, gain) for pcm, gain in frames_with_gains
              if pcm and gain > 0.0 and pcm != _SILENCE_FRAME]
    if not active:
        return _SILENCE_FRAME
    if len(active) == 1 and active[0][1] == 1.0:
        return active[0][0]
    accum = [0.0] * SAMPLE_COUNT
    for pcm, gain in active:
        samples = struct.unpack('<' + 'h' * SAMPLE_COUNT, pcm)
        for index, sample in enumerate(samples):
            accum[index] += sample * gain
    values = [max(-32768, min(32767, round(sample))) for sample in accum]
    if sys.byteorder == 'little':
        return struct.pack('<' + 'h' * SAMPLE_COUNT, *values)
    return array('h', values).tobytes()


class SourceBusMixer:
    """Source-side per-programme PCM mixer that builds one stereo bus per destination.

    Each programme (and optional 'other' background feed) owns a bounded input queue.
    Sibling helper processes for one programme are merged before applying the programme's
    mute and gain, and programme gain/mute are applied before summing into the destination's
    stereo bus. Changing a programme's destination immediately discards queued frames so audio
    never leaks to its old destination.
    """

    def __init__(self, *, max_inputs=MAX_PROGRAMME_INPUTS, max_buses=MAX_DESTINATION_BUSES,
                 queue_limit=MAX_PROGRAMME_QUEUE):
        if not 1 <= max_inputs <= 64:
            raise ValueError('max_inputs must be between 1 and 64')
        if not 1 <= max_buses <= 32:
            raise ValueError('max_buses must be between 1 and 32')
        if not 1 <= queue_limit <= MAX_QUEUE:
            raise ValueError('queue_limit must be between 1 and 64')
        self.max_inputs = int(max_inputs)
        self.max_buses = int(max_buses)
        self.queue_limit = int(queue_limit)
        self._inputs: dict[str, _ProgrammeInput] = {}
        self._bus_levels: dict[str, float] = {}
        self.dropped = 0

    def add_input(self, input_id: str, destination: str, *, gain: float = 1.0, muted: bool = False):
        if not isinstance(input_id, str) or not input_id:
            raise ValueError('input_id must be a non-empty string')
        if not isinstance(destination, str) or not destination:
            raise ValueError('destination must be a non-empty string')
        gain = AudioMixer._gain(gain)
        existing = self._inputs.get(input_id)
        destinations = {item.destination for item in self._inputs.values()}
        if existing is None:
            if len(self._inputs) >= self.max_inputs:
                raise ValueError(f'at most {self.max_inputs} programme inputs may be registered')
            if destination not in destinations and len(destinations) >= self.max_buses:
                raise ValueError(f'at most {self.max_buses} destination buses may be active')
            self._inputs[input_id] = _ProgrammeInput(
                input_id=input_id,
                destination=destination,
                gain=gain,
                muted=bool(muted),
                queue=deque(maxlen=self.queue_limit),
            )
            return
        self.set_route(input_id, destination=destination, gain=gain, muted=muted)

    def set_route(self, input_id: str, *, destination: str | None = None,
                  gain: float | None = None, muted: bool | None = None):
        entry = self._input(input_id)
        if destination is not None:
            if not isinstance(destination, str) or not destination:
                raise ValueError('destination must be a non-empty string')
            if destination != entry.destination:
                destinations = {item.destination for item in self._inputs.values() if item.input_id != input_id}
                if destination not in destinations and len(destinations) >= self.max_buses:
                    raise ValueError(f'at most {self.max_buses} destination buses may be active')
                entry.destination = destination
                # Discard queued frames on destination change so stale audio never leaks.
                entry.queue.clear()
                entry.helper_queues.clear()
                entry.level = 0.0
        if gain is not None:
            entry.gain = AudioMixer._gain(gain)
        if muted is not None:
            entry.muted = bool(muted)

    def remove_input(self, input_id: str):
        entry = self._inputs.pop(input_id, None)
        if entry is not None:
            entry.queue.clear()
            entry.helper_queues.clear()
        active_buses = {item.destination for item in self._inputs.values()}
        for bus in list(self._bus_levels):
            if bus not in active_buses:
                self._bus_levels.pop(bus, None)

    def clear(self):
        for entry in self._inputs.values():
            entry.queue.clear()
            entry.helper_queues.clear()
        self._inputs.clear()
        self._bus_levels.clear()

    def push(self, input_id: str, pcm: bytes, *, helper_id: str | None = None):
        entry = self._input(input_id)
        if not isinstance(pcm, (bytes, bytearray)) or len(pcm) != FRAME_BYTES:
            raise ValueError(f'PCM frame must be exactly {FRAME_BYTES} bytes')
        frame = bytes(pcm)
        if helper_id is None:
            if len(entry.queue) >= self.queue_limit:
                entry.dropped += 1
                self.dropped += 1
            entry.queue.append(frame)
            return
        if not isinstance(helper_id, str) or not helper_id:
            raise ValueError('helper_id must be a non-empty string')
        queue = entry.helper_queues.get(helper_id)
        if queue is None:
            if len(entry.helper_queues) >= 8:
                raise ValueError('at most 8 helper processes may feed one programme input')
            queue = deque(maxlen=self.queue_limit)
            entry.helper_queues[helper_id] = queue
        if len(queue) >= self.queue_limit:
            entry.dropped += 1
            self.dropped += 1
        queue.append(frame)

    def _pop_programme_frame(self, entry: _ProgrammeInput) -> bytes | None:
        parts = []
        if entry.queue:
            parts.append((entry.queue.popleft(), 1.0))
        for helper_id in list(entry.helper_queues):
            queue = entry.helper_queues[helper_id]
            if queue:
                parts.append((queue.popleft(), 1.0))
        if not parts:
            return None
        return _mix_pcm_frames(parts)

    def render_buses(self, *, master_gain: float = 1.0, master_muted: bool = False,
                     local_destination: str = 'local') -> dict[str, bytes]:
        """Pop one tick from each active programme input and return {destination: pcm}."""
        master_gain = AudioMixer._gain(master_gain)
        by_bus: dict[str, list[tuple[bytes, float]]] = {}
        for entry in self._inputs.values():
            raw_pcm = self._pop_programme_frame(entry)
            if raw_pcm is None:
                entry.level = smooth_level(entry.level, 0.0)
                continue
            raw_level = 0.0 if raw_pcm == _SILENCE_FRAME else pcm_level(raw_pcm)
            effective_gain = 0.0 if entry.muted else entry.gain
            if entry.destination != local_destination:
                effective_gain = 0.0 if master_muted else effective_gain * master_gain
            entry.level = smooth_level(entry.level, min(1.0, raw_level * min(1.0, 0.0 if entry.muted else entry.gain)))
            by_bus.setdefault(entry.destination, []).append((raw_pcm, effective_gain))
        rendered: dict[str, bytes] = {}
        for bus, frames in by_bus.items():
            mixed = _mix_pcm_frames(frames)
            rendered[bus] = mixed
            self._bus_levels[bus] = smooth_level(
                self._bus_levels.get(bus, 0.0),
                0.0 if mixed == _SILENCE_FRAME else pcm_level(mixed),
            )
        for bus in list(self._bus_levels):
            if bus not in rendered:
                self._bus_levels[bus] = smooth_level(self._bus_levels[bus], 0.0)
        return rendered

    def input_levels(self) -> dict[str, float]:
        return {input_id: round(entry.level, 3) for input_id, entry in self._inputs.items()}

    def bus_levels(self) -> dict[str, float]:
        return {bus: round(level, 3) for bus, level in self._bus_levels.items()}

    def destinations(self) -> set[str]:
        return {entry.destination for entry in self._inputs.values()}

    def _input(self, input_id: str) -> _ProgrammeInput:
        try:
            return self._inputs[input_id]
        except KeyError:
            raise KeyError(f'unknown programme input: {input_id}') from None
