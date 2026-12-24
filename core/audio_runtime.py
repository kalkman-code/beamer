"""Bounded native workers. Only authenticated, consented control creates these."""

import ctypes
from collections import deque
import json
import logging
import queue
import select
import sys
import threading
import time

from core import feature_flags
from core.audio_codec import Opus, FRAME_BYTES, PERIOD, SAMPLES
from core.audio_devices import without_frames
from core.audio_engine import (
    AudioMixer,
    MAX_PROGRAMME_QUEUE,
    MAX_STALL_DELAY,
    OutputLead,
    SPARE_FRAMES,
    SourceBusMixer,
    _mix_pcm_frames,
    pcm_level,
    smooth_level,
)
from core.audio_wire import AudioRateLimitError, STREAM_KIND_MIC, STREAM_KIND_PLAYBACK
from core.audio_windows import OutputInvalidatedError, WindowsAudioTask

_SILENCE = bytes(FRAME_BYTES)
STARTUP_SECONDS = 6.0
STARVATION_REPORT_SECONDS = 1.0
WINDOWS_PLAYBACK_LEAD = .040
MAC_PLAYBACK_LEAD = .080
# Windows sends at 10 ms cadence, but the Mac receiver can see delivery pause
# for over 130 ms. Keep that reserve when recovering from a burst as well.
MAC_RECEIVE_RESERVE_FRAMES = 14
# Retain 60 ms late ticks while preserving 50 ms native render-ahead reserve.
# The native render clock can already be 25 ms ahead of wall time on a 44.1 kHz output.
MAC_MAX_PLAYBACK_LEAD = .110
LOGGER = logging.getLogger(__name__)
SOURCE_COUNTERS = ('received', 'played', 'plc', 'silence', 'lost', 'late', 'shed',
                   'peak_queue', 'delay_ms', 'jitter_ms', 'resets', 'drift_corrections',
                   'buffer_holds', 'missing', 'stalled')
ARRIVAL_COUNTERS = ('sequence_gaps', 'rejected')


def _output_lead():
    if sys.platform == 'win32':
        return OutputLead(WINDOWS_PLAYBACK_LEAD, WINDOWS_PLAYBACK_LEAD)
    if sys.platform == 'darwin':
        return OutputLead(MAC_PLAYBACK_LEAD, MAC_MAX_PLAYBACK_LEAD,
                          base_lateness=.030, decay_seconds=5.)
    return OutputLead(.020, .050)


def _request_mac_audio_qos():
    try:
        library = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        request = library.pthread_set_qos_class_self_np
        request.argtypes = [ctypes.c_uint, ctypes.c_int]
        request.restype = ctypes.c_int
        error = request(0x21, 0)  # QOS_CLASS_USER_INTERACTIVE
    except (OSError, AttributeError) as error:
        return False, str(error)
    return error == 0, f'pthread_set_qos_class_self_np returned {error}' if error else ''


class _MachTimebase(ctypes.Structure):
    _fields_ = [('numer', ctypes.c_uint32), ('denom', ctypes.c_uint32)]


def _mac_audio_activity():
    # Node roles and standalone services can bypass the legacy app's activity token.
    from Foundation import (NSProcessInfo, NSActivityLatencyCritical,
                            NSActivityUserInitiatedAllowingIdleSystemSleep)
    info = NSProcessInfo.processInfo()
    token = info.beginActivityWithOptions_reason_(
        NSActivityLatencyCritical | NSActivityUserInitiatedAllowingIdleSystemSleep,
        'Beamer audio playback')
    if token is None:
        raise OSError('Mac audio activity was not granted')
    return lambda: info.endActivity_(token)


def _request_mac_audio_realtime():
    # QoS alone left this 10 ms worker descheduled for 269 ms under load.
    # Match the native sender's bounded 10/2/5 ms Mach policy on this thread only.
    try:
        library = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        library.mach_timebase_info.argtypes = [ctypes.POINTER(_MachTimebase)]
        library.mach_timebase_info.restype = ctypes.c_int
        library.pthread_self.restype = ctypes.c_void_p
        library.pthread_mach_thread_np.argtypes = [ctypes.c_void_p]
        library.pthread_mach_thread_np.restype = ctypes.c_uint
        library.thread_policy_set.argtypes = [ctypes.c_uint, ctypes.c_int,
                                             ctypes.POINTER(ctypes.c_int), ctypes.c_uint]
        library.thread_policy_set.restype = ctypes.c_int
        base = _MachTimebase()
        error = library.mach_timebase_info(ctypes.byref(base))
        if error or not base.numer or not base.denom:
            return False, f'mach_timebase_info returned {error} ({base.numer}/{base.denom})'
        policy = (ctypes.c_int * 4)(*(ns * base.denom // base.numer
                                      for ns in (10_000_000, 2_000_000, 5_000_000)), 1)
        # pthread owns this borrowed port; unlike mach_thread_self it needs no deallocation.
        thread = library.pthread_mach_thread_np(library.pthread_self())
        error = library.thread_policy_set(thread, 2, policy, 4)
    except (OSError, AttributeError) as error:
        return False, str(error)
    return error == 0, f'thread_policy_set returned {error}' if error else ''


def _mac_audio_wait(stop):
    # A 2 ms Event.wait took 693 ms with real-time scheduling active. Use an
    # absolute deadline on the same Mach clock as native playback.
    library = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
    library.mach_timebase_info.argtypes = [ctypes.POINTER(_MachTimebase)]
    library.mach_timebase_info.restype = ctypes.c_int
    library.mach_absolute_time.restype = ctypes.c_uint64
    library.mach_wait_until.argtypes = [ctypes.c_uint64]
    library.mach_wait_until.restype = ctypes.c_int
    base = _MachTimebase()
    error = library.mach_timebase_info(ctypes.byref(base))
    if error or not base.numer or not base.denom:
        raise OSError(f'mach_timebase_info returned {error} ({base.numer}/{base.denom})')
    def wait(seconds):
        if stop.is_set():
            return True
        if seconds > 0:
            ticks = round(seconds * 1e9) * base.denom // base.numer
            error = library.mach_wait_until(library.mach_absolute_time() + ticks)
            if error not in (0, 14):  # KERN_ABORTED is an interrupted wake, not an audio failure.
                raise OSError(f'mach_wait_until returned {error}')
        return stop.is_set()
    return wait


class SendStream:
    def __init__(self, channel, sock, capture, failed, *, start=True, kind=None, gain=1.0, muted=False,
                 live_gain=False):
        self.channel, self.sock, self.capture = channel, sock, capture
        self.kind = kind or getattr(channel, 'kind', STREAM_KIND_PLAYBACK)
        self.stop = threading.Event()
        self._gain = AudioMixer._gain(gain)
        self._muted = bool(muted)
        self.level = 0.0
        self.native_sender = None
        # The native sender reads the capture pipe directly, bypassing gain and metering.
        if sys.platform == 'darwin' and not live_gain and self._gain == 1.0 and not self._muted:
            from core.audio_macos import NativeAudioWorker
            from core.audio_wire import AudioChannel
            if (isinstance(capture, NativeAudioWorker) and getattr(capture, 'capture_gated', False)
                    and isinstance(channel, AudioChannel)):
                from core.audio_native_sender import NativeMacSender
                self.native_sender = NativeMacSender(channel, sock, capture)
        self.codec = None if self.native_sender is not None else Opus()
        self.sent = 0
        self.dropped = 0
        self.socket_blocked = self.rate_limited = 0
        self._reported = False
        self.error = ''
        self.error_cause = None
        self.audio_scheduling = False
        self.audio_scheduling_error = ''
        thread_name = 'audio-mic-send' if self.kind == STREAM_KIND_MIC else 'audio-send'
        self.thread = threading.Thread(target=self._run, args=(failed,), daemon=True,
                                       name=thread_name)
        if start:
            self.start()

    def counters(self):
        counts = dict(sent=self.sent, dropped=self.dropped)
        if self.native_sender is None:
            counts.update(socket_blocked=self.socket_blocked, rate_limited=self.rate_limited)
        else:
            metrics = getattr(self, 'native_metrics', {})
            counts.update(late_sends=metrics.get('late_frames', 0),
                          max_capture_to_send_ms=metrics.get('max_capture_to_send_ns', 0) // 1_000_000)
        queue_drops = getattr(self.capture, 'queue_drops', None)
        if callable(queue_drops):
            counts.update(queue_drops())
        return counts

    def set_gain(self, gain: float):
        self._gain = AudioMixer._gain(gain)

    def set_muted(self, muted: bool):
        self._muted = bool(muted)

    def start(self):
        if not self.stop.is_set() and self.thread.ident is None:
            self.thread.start()

    def _run(self, failed):
        if self.native_sender is not None:
            try:
                self.native_sender.run(self)
            except Exception as error:
                self.error = str(error)
                self.error_cause = without_frames(error)
                if not self.stop.is_set():
                    failed()
            return
        scheduling = None
        if sys.platform == 'darwin':
            # QoS belongs to the calling thread, so request it here before capture.
            self.audio_scheduling, self.audio_scheduling_error = _request_mac_audio_qos()
        elif sys.platform == 'win32':
            try:
                scheduling = WindowsAudioTask()
                self.audio_scheduling = scheduling.active
            except OSError as error:
                self.audio_scheduling_error = str(error)
        try:
            while not self.stop.is_set():
                timeout = min(max(float(STARTUP_SECONDS), .25), 5.0) if not self.sent else .25
                captured_ns, pcm = self.capture.read_frame(timeout)
                if self.stop.is_set():
                    break
                if len(pcm) != FRAME_BYTES:
                    raise ValueError('native capture returned a partial frame')
                gain = 0.0 if self._muted else self._gain
                if gain == 0.0:
                    pcm = bytes(FRAME_BYTES)
                    self.level = smooth_level(self.level, 0.0)
                else:
                    if gain != 1.0:
                        pcm = _mix_pcm_frames([(pcm, gain)])
                    self.level = smooth_level(self.level, pcm_level(pcm))
                payload = self.codec.encode(pcm)
                try:
                    self.channel.send(self.sock, self.sent, self.sent * SAMPLES, captured_ns, payload)
                except BlockingIOError:
                    self.dropped += 1
                    self.socket_blocked += 1
                except AudioRateLimitError:
                    self.dropped += 1
                    self.rate_limited += 1
                self.sent += 1
        except Exception as error:
            self.error = str(error)
            self.error_cause = without_frames(error)
            if not self.stop.is_set():
                failed()
        finally:
            if scheduling is not None:
                try:
                    scheduling.close()
                except OSError:
                    pass

    def cancel(self):
        self.stop.set()
        try:
            self.channel.revoke()
        finally:
            try:
                if self.native_sender is not None:
                    self.native_sender.cancel()
            finally:
                self.sock.close()

    def close(self):
        try:
            self.cancel()
        finally:
            self.capture.close()
        if self.thread.ident is not None and threading.current_thread() is not self.thread:
            self.thread.join(2 if self.native_sender is not None else 1)
            if self.native_sender is not None and self.thread.is_alive():
                raise OSError('Native audio sender status did not drain')
        # The native adapter must interrupt read_frame on close. Keep codec memory alive
        # if an external adapter violates that contract, rather than freeing under a read.
        if not self.thread.is_alive() and self.codec is not None:
            self.codec.close()
        if self.sent and not self._reported:
            self._reported = True
            LOGGER.info('Audio send ended: %s', json.dumps(self.counters(), sort_keys=True))


class ReceiveStream:
    def __init__(self, hub, peer, channel, sock):
        self.hub, self.peer, self.channel, self.sock = hub, peer, channel, sock
        self.last_packet = None
        self.starvation_reported = float('-inf')
        self.delivered = False
        self.startup_deadline = time.monotonic() + STARTUP_SECONDS
        self.received = self.rejected = 0
        self.last_sequence = None
        self.first_sequence = self.highest_sequence = None
        self.last_rejection = ''

    def arrived(self, sequence):
        self.received += 1
        self.last_sequence = sequence
        if self.first_sequence is None:
            self.first_sequence = self.highest_sequence = sequence
        else:
            self.first_sequence = min(self.first_sequence, sequence)
            self.highest_sequence = max(self.highest_sequence, sequence)

    def arrival_counts(self):
        gaps = 0 if self.first_sequence is None else (
            self.highest_sequence - self.first_sequence + 1 - self.received)
        return gaps, self.rejected

    def cancel(self):
        self.channel.revoke()
        self.hub.remove(self.peer)
        self.sock.close()

    close = cancel


class PlaybackHub:
    """One mixer and one pinned native output for up to four authenticated senders."""

    def __init__(self, player, failed, *, start=True, kind=STREAM_KIND_PLAYBACK):
        self.player, self.failed = player, failed
        self.output_id = ''
        self.kind = kind
        self.lock = threading.RLock()
        self.mixer = AudioMixer(spare_frames=4 if sys.platform == 'darwin' else SPARE_FRAMES)
        self.streams = {}
        self.stop = threading.Event()
        self.latencies = deque(maxlen=6000)
        self._wait_for_audio = self.stop.wait
        self.latency_count = 0
        self.submissions = deque(maxlen=6000)
        self.submission_count = 0
        self.submitted = 0
        self.dropped = 0
        self.native_deadline_trims = 0
        self.native_trimmed_frames = 0
        self.native_resyncs = 0
        self.native_resync_reasons = {}
        self.native_detail = {}
        self.render_late_ms = deque(maxlen=6000)
        self._measurement_version = 0
        self._source_snapshot = ()
        self._source_levels = {}
        self._master_level = 0.0
        self._gains = {}
        self._muted = {}
        self._snapshot_at = float('-inf')
        self._prune_at = float('-inf')
        self.max_iteration_ms = 0.0
        self.received_at = {}
        self.rendered = 0
        self.output_lead = _output_lead()
        thread_name = 'audio-mic-playback' if kind == STREAM_KIND_MIC else 'audio-playback'
        self.thread = threading.Thread(target=self._run, daemon=True, name=thread_name)
        if start:
            self.start()

    def start(self):
        if not self.stop.is_set() and self.thread.ident is None:
            self.thread.start()

    def add(self, peer, channel, sock, *, wifi_with_awdl=False, gain=None, muted=None):
        with self.lock:
            if gain is not None:
                self._gains[peer] = AudioMixer._gain(gain)
            if muted is not None:
                self._muted[peer] = bool(muted)
            # Prebuffer at least two capture quanta before starting playout.
            reserve = MAC_RECEIVE_RESERVE_FRAMES if wifi_with_awdl and sys.platform == 'darwin' else 0
            self.mixer.add_source(peer, delay=.040, gain=self._effective_gain(peer), reserve_frames=reserve)
            stream = ReceiveStream(self, peer, channel, sock)
            self.streams[peer] = stream
            self._publish_sources()
            return stream

    def _effective_gain(self, peer):
        return 0.0 if self._muted.get(peer, False) else self._gains.get(peer, 1.0)

    def _apply_gain(self, peer):
        if peer not in self.mixer.sources:
            return False
        self.mixer.set_gain(peer, self._effective_gain(peer))
        return True

    def set_gain(self, peer, gain: float) -> bool:
        value = AudioMixer._gain(gain)
        with self.lock:
            self._gains[peer] = value
            return self._apply_gain(peer)

    def set_muted(self, peer, muted: bool) -> bool:
        flag = bool(muted)
        with self.lock:
            self._muted[peer] = flag
            return self._apply_gain(peer)

    def set_master(self, *, gain: float, muted: bool):
        self.set_mix(gain=gain, muted=muted, sources={})

    def set_mix(self, *, gain: float, muted: bool, sources: dict[str, tuple[float, bool]]):
        """Apply the output fader and active peers' gain and mute together between renders."""
        if self.kind == STREAM_KIND_MIC:
            return
        master_muted = bool(muted)
        with self.lock:
            # Validate the whole change before switching solos on a live output.
            updates = []
            for peer in self.streams:
                if peer in sources:
                    value, flag = sources[peer]
                    updates.append((peer, AudioMixer._gain(value), bool(flag)))
            self.mixer.master_gain = gain
            self.mixer.master_muted = master_muted
            for peer, value, flag in updates:
                self._gains[peer] = value
                self._muted[peer] = flag
                self._apply_gain(peer)

    def remove(self, peer):
        with self.lock:
            if self.streams.pop(peer, None) is not None:
                self.mixer.remove_source(peer)
            for key in [key for key in self.received_at if key[0] == peer]:
                self.received_at.pop(key)
            self._publish_sources()

    def _publish_sources(self):
        # Four sources and 32 transition references per source, independent of run length.
        self._source_snapshot = tuple((peer, tuple(source.stats.get(key, 0) for key in SOURCE_COUNTERS)
            + (self.streams[peer].arrival_counts() if peer in self.streams else (0, 0)),
            len(source.frames), not source.stopped and source.next_seq is not None,
            source.delay, source.target_delay, tuple(source.transitions),
            source.last_impairment is not None and source.observed_at - source.last_impairment < 2)
            for peer, source in self.mixer.sources.items())
        self._source_levels = self.mixer.source_levels()
        self._master_level = round(self.mixer.master_level, 3)

    def playing_sources(self):
        return tuple(peer for peer, _, _, active, *_ in self._source_snapshot if active)

    def source_levels(self):
        return dict(self._source_levels)

    def master_level(self):
        return self._master_level

    def observation(self, *, measurements=False):
        """Copy owner publications without making playback wait for an observer."""
        while True:
            version = self._measurement_version
            if version % 2:
                time.sleep(0)
                continue
            latencies = self.latencies.copy() if measurements else ()
            submissions = self.submissions.copy() if measurements else ()
            counts = self.latency_count, self.submission_count
            rendered, submitted, dropped = self.rendered, self.submitted, self.dropped
            native_trims = self.native_deadline_trims
            native_trimmed = self.native_trimmed_frames
            native_resyncs = self.native_resyncs
            native_resync_reasons = self.native_resync_reasons
            native_detail = self.native_detail
            late, max_iteration = self.render_late_ms.copy(), self.max_iteration_ms
            published = self._source_snapshot
            if version == self._measurement_version:
                break
        sources = {}
        for peer, values, queued, active, delay, target, transitions, degraded in published:
            state = dict(zip(SOURCE_COUNTERS + ARRIVAL_COUNTERS, values))
            state.update(queued=queued, active=active, delay_ms=round(delay * 1000, 3),
                         target_delay_ms=round(target * 1000, 3),
                         delay_transitions=[dict(row) for row in transitions],
                         quality='degraded' if degraded else 'ok')
            sources[peer] = state
        return dict(sources=sources, latencies=list(latencies), submissions=list(submissions),
                    latency_count=counts[0], submission_count=counts[1], rendered=rendered,
                    submitted=submitted, dropped=dropped,
                    native_deadline_trims=native_trims,
                    native_trimmed_frames=native_trimmed,
                    native_resyncs=native_resyncs,
                    native_resync_reasons=dict(native_resync_reasons),
                    native_detail=dict(native_detail),
                    render_late_ms=list(late), max_iteration_ms=max_iteration,
                    output_lead_ms=round(self.output_lead.lead * 1000, 3),
                    output_lead_changes=dict(grown=self.output_lead.grown, shrunk=self.output_lead.shrunk))

    def _refresh_native_counters(self):
        reader = getattr(self.player, 'playback_counters', None)
        if not callable(reader):
            return
        counters = reader()
        if not isinstance(counters, dict):
            return
        trims = counters.get('deadline_trims', 0)
        trimmed = counters.get('trimmed_frames', 0)
        resyncs = counters.get('resyncs', 0)
        reasons = counters.get('resync_reasons')
        clean_reasons = (
            {str(key): value for key, value in reasons.items()
             if isinstance(key, str) and type(value) is int and value >= 0}
            if isinstance(reasons, dict) else self.native_resync_reasons
        )
        detail = counters.get('detail')
        clean_detail = (
            {key: value for key, value in detail.items()
             if isinstance(key, str) and type(value) is int and value >= 0}
            if isinstance(detail, dict) else self.native_detail
        )
        next_trims = max(self.native_deadline_trims, trims) if type(trims) is int and trims >= 0 else self.native_deadline_trims
        next_trimmed = max(self.native_trimmed_frames, trimmed) if type(trimmed) is int and trimmed >= 0 else self.native_trimmed_frames
        next_resyncs = max(self.native_resyncs, resyncs) if type(resyncs) is int and resyncs >= 0 else self.native_resyncs
        if (next_trims == self.native_deadline_trims
                and next_trimmed == self.native_trimmed_frames
                and next_resyncs == self.native_resyncs
                and clean_reasons == self.native_resync_reasons
                and clean_detail == self.native_detail):
            return
        self._measurement_version += 1
        self.native_deadline_trims = next_trims
        self.native_trimmed_frames = next_trimmed
        self.native_resyncs = next_resyncs
        self.native_resync_reasons = clean_reasons
        self.native_detail = clean_detail
        self._measurement_version += 1

    def _wait(self, seconds):
        return self._wait_for_audio(seconds)

    def _run(self):
        timer = None
        scheduling = None
        activity_end = None
        try:
            if sys.platform == 'win32':
                # Timer resolution belongs to this process; the WASAPI child's
                # request cannot keep this 2 ms mixer poll ahead of 10 ms audio.
                requested = ctypes.WinDLL('winmm')
                if requested.timeBeginPeriod(1) != 0:
                    raise OSError('Windows audio timer request failed')
                timer = requested
            scheduling = WindowsAudioTask()
            self.audio_scheduling = scheduling.active
            self.output_lead = _output_lead()
            self._wait_for_audio = self.stop.wait
            if sys.platform == 'darwin':
                activity_error = ''
                try:
                    activity_end = _mac_audio_activity()
                except (ImportError, AttributeError, OSError, RuntimeError) as error:
                    activity_error = str(error)
                # Default QoS let a loaded MacBook wake this 2 ms poll up to 54 ms late.
                self.audio_scheduling, self.audio_scheduling_error = _request_mac_audio_qos()
                realtime, error = _request_mac_audio_realtime()
                self.audio_scheduling = self.audio_scheduling and realtime and activity_end is not None
                self.audio_scheduling_error = '; '.join(filter(None, (self.audio_scheduling_error, error, activity_error)))
                try:
                    self._wait_for_audio = _mac_audio_wait(self.stop)
                except (OSError, AttributeError) as error:
                    self.audio_scheduling = False
                    self.audio_scheduling_error = '; '.join(filter(None, (self.audio_scheduling_error, str(error))))
            wait_seconds = .002
            while not self._wait(wait_seconds):
                iteration_began = time.perf_counter()
                failed = []
                with self.lock:
                    now = time.monotonic()
                    for peer, stream in list(self.streams.items()):
                        # Invalid traffic consumes only a fixed per-tick budget and cannot
                        # postpone the starvation deadline for authenticated media.
                        for _ in range(4):
                            try:
                                frame = stream.channel.receive(stream.sock)
                            except BlockingIOError:
                                break
                            except ValueError as error:
                                stream.rejected += 1
                                stream.last_rejection = str(error)
                                continue
                            stream.last_packet = now
                            stream.arrived(frame[0])
                            self.mixer.push(peer, frame, now)
                            self.received_at[(peer, frame[0])] = now
                        # A short media gap needs rebuffering, not permanent consent revocation.
                        if (((stream.last_packet is None and now >= stream.startup_deadline)
                                or (stream.last_packet is not None and now - stream.last_packet > STARTUP_SECONDS))
                                and now - stream.starvation_reported >= STARVATION_REPORT_SECONDS):
                            stream.starvation_reported = now
                            failed.append(peer)
                            LOGGER.error('Audio starvation: age=%s received=%d rejected=%d seq=%s epoch=%d last_rejection=%s',
                                         None if stream.last_packet is None else now - stream.last_packet,
                                         stream.received, stream.rejected, stream.last_sequence,
                                         stream.channel.epoch, stream.last_rejection)
                    now = time.monotonic()
                    due = self.mixer._next_tick
                    if due is None:
                        self.output_lead.reset()
                    elif now + 1e-9 >= due:
                        self.render_late_ms.append(max(0.0, (now - due) * 1000))
                        self.output_lead.before_render(now, due, self.mixer)
                    pcm = self.mixer.render(now, max_lateness=self.output_lead.max_lateness)
                    if pcm is not None and not self.stop.is_set():
                        # Keep the native render-ahead reserve in addition to the
                        # mixer's allowance for a late worker tick.
                        self.pre_admission_clock = time.monotonic()
                        deadline = round((self.mixer.last_deadline + self.output_lead.lead) * 1e9)
                        accepted = self.player.write_frame(pcm, deadline)
                        self._measurement_version += 1
                        self.rendered += 1
                        if accepted is False:
                            self.dropped += 1
                        else:
                            self.submitted += 1
                            submitted_ns = time.monotonic_ns()
                            self.submissions.extend((submitted_ns, frame.captured_ns)
                                                    for frame in self.mixer.last_render if frame.valid)
                            self.submission_count += sum(frame.valid for frame in self.mixer.last_render)
                            for frame in self.mixer.last_render:
                                stream = self.streams.get(frame.source_id)
                                if frame.valid and stream is not None:
                                    stream.delivered = True
                        for frame in self.mixer.last_render:
                            arrived = self.received_at.pop((frame.source_id, frame.seq), None)
                            if arrived is not None and accepted is not False:
                                self.latencies.append((submitted_ns / 1e9 - arrived) * 1000)
                                self.latency_count += 1
                        self._measurement_version += 1
                        self._refresh_native_counters()
                    if now - self._snapshot_at >= .05:
                        self._publish_sources()
                        self._refresh_native_counters()
                        self._snapshot_at = now
                    # Tracking is bounded even when the mixer sheds old packets.
                    if now - self._prune_at >= .1:
                        for key, stamp in tuple(self.received_at.items()):
                            if now - stamp >= MAX_STALL_DELAY + .2:
                                self.received_at.pop(key)
                        self._prune_at = now
                    # A coarse wake can leave several ticks within the native lead.
                    # Drain those immediately; another timed wait can expire them.
                    due = self.mixer._next_tick
                    wait_seconds = (.002 if due is None else
                                    min(.002, max(0.0, due - time.monotonic())))
                for peer in failed:
                    self.failed(peer)
                self.max_iteration_ms = max(self.max_iteration_ms,
                                            (time.perf_counter() - iteration_began) * 1000)
        except OutputInvalidatedError as error:
            if not self.stop.is_set():
                LOGGER.warning('%s', error)
                self.failed(None)
        except Exception:
            if not self.stop.is_set():
                LOGGER.exception('Audio playback loop failed')
                self.failed(None)
        finally:
            self._measurement_version += self._measurement_version % 2
            with self.lock:
                self._publish_sources()
                self._refresh_native_counters()
            try:
                if activity_end is not None:
                    try:
                        activity_end()
                    except Exception:
                        LOGGER.exception('Mac audio activity release failed')
                        self.failed(None)
                if scheduling is not None:
                    try:
                        scheduling.close()
                        self.audio_scheduling_released = True
                    except OSError:
                        self.audio_scheduling_released = False
                        LOGGER.exception('Windows audio scheduling release failed')
                        self.failed(None)
            finally:
                if timer is not None:
                    timer.timeEndPeriod(1)

    def close(self):
        self.stop.set()
        self.player.close()
        if self.thread.ident is not None and threading.current_thread() is not self.thread:
            self.thread.join(1)
        elif self.thread.ident is None:
            self.thread = threading.Thread(name=self.thread.name, daemon=True)
        with self.lock:
            for stream in list(self.streams.values()):
                stream.channel.revoke()
                stream.sock.close()
            self.streams.clear()
            self.mixer.close()


class BusCapture:
    """Capture-compatible reader consuming one destination stereo bus from SourceBusPump."""

    def __init__(self, destination: str, *, maxsize: int = 8):
        self.destination = destination
        self._queue: queue.Queue = queue.Queue(maxsize=maxsize)
        self._closed = threading.Event()
        self._started = False
        self._dropped = 0

    def queue_drops(self):
        return dict(bus_queue_drops=self._dropped)

    def push_frame(self, captured_ns: int, pcm: bytes):
        if self._closed.is_set():
            return
        try:
            self._queue.put_nowait((captured_ns, pcm))
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._dropped += 1
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait((captured_ns, pcm))
            except queue.Full:
                pass

    def flush(self):
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def read_frame(self, timeout: float = 0.25):
        if self._closed.is_set():
            raise OSError('Bus capture is closed')
        self._started = True
        try:
            item = self._queue.get(timeout=max(0.01, float(timeout)))
        except queue.Empty:
            if self._closed.is_set():
                raise OSError('Bus capture is closed') from None
            return time.monotonic_ns(), bytes(FRAME_BYTES)
        if item is None:
            raise OSError('Bus capture is closed')
        return item

    def close(self):
        if not self._closed.is_set():
            self._closed.set()
            self.flush()
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass


class SourceBusPump:
    """Reads per-programme capture workers into SourceBusMixer and feeds per-destination buses."""

    def __init__(self, *, master_gain: float = 1.0, master_muted: bool = False,
                 local_player=None, on_input_error=None):
        if not feature_flags.audio_mixer_enabled():
            raise OSError('Per-programme audio mixing is disabled')
        self.lock = threading.RLock()
        self.mixer = SourceBusMixer()
        self._master_gain = AudioMixer._gain(master_gain)
        self._master_muted = bool(master_muted)
        self._local_player = local_player
        self._on_input_error = on_input_error
        self._workers: dict[str, tuple] = {}
        self._buses: dict[str, BusCapture] = {}
        self._input_levels: dict[str, float] = {}
        self._bus_levels: dict[str, float] = {}
        self._stop = threading.Event()
        self._pump_thread = threading.Thread(target=self._run_pump, daemon=True, name='audio-source-bus')
        self._pump_thread.start()

    def set_master(self, *, gain: float | None = None, muted: bool | None = None):
        with self.lock:
            if gain is not None:
                self._master_gain = AudioMixer._gain(gain)
            if muted is not None:
                self._master_muted = bool(muted)

    def bus_capture(self, destination: str) -> BusCapture:
        with self.lock:
            bus = self._buses.get(destination)
            if bus is None or bus._closed.is_set():
                bus = BusCapture(destination)
                self._buses[destination] = bus
            return bus

    def add_programme(self, app_id: str, capture, destination: str, *,
                      gain: float = 1.0, muted: bool = False):
        stop_event = threading.Event()
        with self.lock:
            old = self._remove_locked(app_id)
            self.mixer.add_input(app_id, destination, gain=gain, muted=muted)
            reader = threading.Thread(
                target=self._read_worker, args=(app_id, capture, stop_event),
                daemon=True, name=f'audio-app-{app_id[:16]}',
            )
            self._workers[app_id] = (capture, stop_event, reader)
            reader.start()
        if old is not None:
            self._close_worker(old)

    def update_programme(self, app_id: str, *, destination: str | None = None,
                         gain: float | None = None, muted: bool | None = None):
        with self.lock:
            if app_id in self._workers:
                self.mixer.set_route(app_id, destination=destination, gain=gain, muted=muted)

    @staticmethod
    def _close_worker(old):
        capture, stop_event, reader = old
        stop_event.set()
        try:
            capture.close()
        except Exception:
            pass
        if reader.ident is not None and threading.current_thread() is not reader:
            reader.join(0.5)

    def remove_programme(self, app_id: str):
        with self.lock:
            old = self._remove_locked(app_id)
        if old is not None:
            self._close_worker(old)

    def _remove_locked(self, app_id: str):
        old = self._workers.pop(app_id, None)
        if old is not None:
            old[1].set()
        self.mixer.remove_input(app_id)
        return old

    def _read_worker(self, app_id: str, capture, stop_event: threading.Event):
        try:
            while not self._stop.is_set() and not stop_event.is_set():
                try:
                    _captured_ns, pcm = capture.read_frame(0.1)
                except TimeoutError:
                    continue
                if self._stop.is_set() or stop_event.is_set():
                    break
                if len(pcm) != FRAME_BYTES:
                    raise ValueError('programme capture returned a partial frame')
                with self.lock:
                    if not stop_event.is_set() and app_id in self._workers:
                        self.mixer.push(app_id, pcm)
        except Exception as error:
            if not self._stop.is_set() and not stop_event.is_set() and self._on_input_error is not None:
                self._on_input_error(app_id, error)

    @staticmethod
    def _pump_ticks(now: float, next_tick: float, *, max_catchup: int = MAX_PROGRAMME_QUEUE) -> tuple[int, float]:
        """Return (due_ticks, next_tick) preserving 10 ms phase across OS timer overshoots."""
        # Apply the same clock tolerance to every due frame, including exact multiples of 10 ms.
        elapsed = now - next_tick + 1e-4
        if elapsed < 0:
            return 0, next_tick
        due = int(elapsed / PERIOD) + 1
        if due > max_catchup:
            return 1, now + PERIOD
        return due, next_tick + due * PERIOD

    def _render_tick(self):
        captured_ns = time.monotonic_ns()
        with self.lock:
            buses = self.mixer.render_buses(
                master_gain=self._master_gain,
                master_muted=self._master_muted,
            )
            self._input_levels = self.mixer.input_levels()
            self._bus_levels = self.mixer.bus_levels()
            # Publish under the same lock as route changes and queue flushes.
            for dest, bus in self._buses.items():
                if dest != 'local' or self._local_player is None:
                    frame = buses.get(dest)
                    if frame is not None:
                        bus.push_frame(captured_ns, frame)
                    elif bus._started:
                        bus.push_frame(captured_ns, _SILENCE)
            local_player = self._local_player
        if local_player is not None and 'local' in buses:
            try:
                local_player.write_frame(buses['local'], captured_ns + int(PERIOD * 2e9))
            except Exception:
                pass

    def _run_pump(self):
        timer = None
        scheduling = None
        wait = self._stop.wait
        try:
            if sys.platform == 'win32':
                # Without a 1 ms timer, Event.wait(0.010) wakes on 15.6 ms ticks and starves receivers.
                try:
                    requested = ctypes.WinDLL('winmm')
                    if requested.timeBeginPeriod(1) == 0:
                        timer = requested
                except OSError:
                    pass
                try:
                    scheduling = WindowsAudioTask()
                except OSError:
                    pass
            elif sys.platform == 'darwin':
                _request_mac_audio_qos()
                try:
                    wait = _mac_audio_wait(self._stop)
                except (OSError, AttributeError):
                    pass
            next_tick = time.monotonic() + PERIOD
            while not self._stop.is_set():
                remaining = next_tick - time.monotonic()
                if remaining > 0.0 and wait(remaining):
                    break
                due, next_tick = self._pump_ticks(time.monotonic(), next_tick)
                for _ in range(due):
                    if self._stop.is_set():
                        return
                    self._render_tick()
        finally:
            if scheduling is not None:
                try:
                    scheduling.close()
                except OSError:
                    pass
            if timer is not None:
                try:
                    timer.timeEndPeriod(1)
                except OSError:
                    pass

    def programme_levels(self) -> dict[str, float]:
        return dict(self._input_levels)

    def bus_levels(self) -> dict[str, float]:
        return dict(self._bus_levels)

    def close(self):
        self._stop.set()
        with self.lock:
            workers = list(self._workers.values())
            self._workers.clear()
            buses = list(self._buses.values())
            self._buses.clear()
            self.mixer.clear()
        for capture, stop_event, _reader in workers:
            stop_event.set()
            try:
                capture.close()
            except Exception:
                pass
        for bus in buses:
            bus.close()
        if self._pump_thread.ident is not None and threading.current_thread() is not self._pump_thread:
            self._pump_thread.join(0.5)
        for _capture, _stop_event, reader in workers:
            if reader.ident is not None and threading.current_thread() is not reader:
                reader.join(0.5)
