"""Opt-in bounded timing of synthetic service probes; never retains PCM or keys."""

from collections import deque
import ctypes
import functools
import sys
import threading
import time


class RuntimeTrace:
    def __init__(self, *, windows_capture=False):
        self.capture_clock_ns = time.perf_counter_ns if windows_capture else time.monotonic_ns
        self.origin = time.monotonic_ns()
        self.recent = deque(maxlen=32)
        self.slow = deque(maxlen=128)
        self.maxima = {}
        self.counts = {}
        self.active = {}
        self.stacks = deque(maxlen=64)
        self.arrivals = deque(maxlen=6000)
        self.sends = deque(maxlen=6000)
        self.events = deque(maxlen=256)
        self.rejections = deque(maxlen=128)
        self.rejection_counts = {}
        self.extra_counts = {}
        self.extra_maxima = {}
        self.headroom_min = {}
        self.epoch_transitions = deque(maxlen=32)
        self.write_fd_deadlines = {}
        self.write_errors = {}
        self.failure_windows = deque(maxlen=96)
        self.failure_counts = {}
        self.failure_anchors = {}
        self.all_arrivals = deque(maxlen=61000)
        self.all_sends = deque(maxlen=61000)
        self.raw_arrivals = deque(maxlen=61000)
        self.send_completed = deque(maxlen=61000)
        self.native_senders = []
        self.last_raw = {}
        self.load = deque(maxlen=64)
        self.system_times = None
        if sys.platform == 'win32':
            self.system_times = ctypes.WinDLL('kernel32').GetSystemTimes
            self.system_times.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)] * 3
            self.system_times.restype = ctypes.c_int
        self.stop = threading.Event()
        self.watcher = threading.Thread(target=self._watch, daemon=True)
        self.watcher.start()

    def wrap(self, obj, name, label):
        original = getattr(obj, name)
        @functools.wraps(original)
        def measured(*args, **kwargs):
            if label == 'receiver.wait' and (not args or args[0] != .002):
                return original(*args, **kwargs)
            ident = threading.get_ident()
            if label == 'receive.authenticate':
                self.last_raw.pop(ident, None)
            began, cpu = time.monotonic_ns(), time.thread_time_ns()
            previous = self.active.get(ident)
            self.active[ident] = (began, label)
            try:
                return original(*args, **kwargs)
            except ValueError as error:
                if label == 'receive.authenticate':
                    self.reject(str(error), raw=self.last_raw.get(ident))
                raise
            finally:
                end, used = time.monotonic_ns(), time.thread_time_ns() - cpu
                self.active[ident] = previous
                row = dict(stage=label, at_ms=(began - self.origin) / 1e6,
                           wall_ms=(end - began) / 1e6, cpu_ms=used / 1e6)
                self.counts[label] = self.counts.get(label, 0) + 1
                self.mark(dict(stage=label, at_ns=began, wall_ms=row['wall_ms'],
                               cpu_ms=row['cpu_ms']))
                if label == 'receiver.wait' and args and args[0] == .002:
                    due = getattr(getattr(self, 'mixer', None), '_next_tick', None)
                    self.mark(dict(stage='receiver.wake', at_ns=end,
                                   scheduled_deadline_ns=(round(due * 1e9) if due is not None else None)))
                if row['wall_ms'] > self.maxima.get(label, {}).get('wall_ms', -1):
                    self.maxima[label] = row
                if row['wall_ms'] >= 10:
                    self.slow.append(dict(event=row, preceding=list(self.recent)[-4:]))
                self.recent.append(row)
        setattr(obj, name, measured)

    def record(self, stage, began_ns, cpu_ns, **details):
        now = time.monotonic_ns()
        event = dict(stage=stage, at_ns=began_ns, wall_ms=(now - began_ns) / 1e6,
                     cpu_ms=(time.thread_time_ns() - cpu_ns) / 1e6, **details)
        return self.mark(event)

    def mark(self, event):
        stage = event['stage']
        self.extra_counts[stage] = self.extra_counts.get(stage, 0) + 1
        if event.get('wall_ms', 0) > self.extra_maxima.get(stage, {}).get('wall_ms', -1):
            self.extra_maxima[stage] = event
        for key, value in event.items():
            if key.startswith('deadline_headroom') and isinstance(value, (int, float)):
                self.headroom_min[stage] = min(self.headroom_min.get(stage, value), value)
        if stage == 'epoch.renewal' and event.get('before') != event.get('after'):
            self.epoch_transitions.append(event)
        self.events.append(event)
        return event

    def reject(self, reason, **details):
        self.rejection_counts[reason] = self.rejection_counts.get(reason, 0) + 1
        self.rejections.append(dict(reason=reason, at_ns=time.monotonic_ns(),
                                    details=details, preceding=list(self.events)[-8:]))

    def trigger(self, reason, **details):
        self.failure_counts[reason] = self.failure_counts.get(reason, 0) + 1
        window = dict(reason=reason, at_ns=time.monotonic_ns(),
            details=details, preceding=list(self.events), arrivals=list(self.arrivals)[-32:],
            load=list(self.load)[-8:])
        self.failure_windows.append(window)
        score = details.get('late_ms', details.get('gap_ms', 0))
        anchors = self.failure_anchors.setdefault(reason, dict(first=window, worst=window, score=score))
        if score > anchors['score']:
            anchors.update(worst=window, score=score)

    def track_native_write(self, worker, deadline):
        fd = worker.process.stdin.fileno()
        self.write_fd_deadlines[fd] = deadline
        return fd

    def untrack_native_write(self, fd):
        self.write_fd_deadlines.pop(fd, None)

    @staticmethod
    def rejection_reason(deadline_ns, now_ns, pipe_blocked=False):
        if pipe_blocked:
            return 'pipe_pressure'
        return 'expired_deadline' if now_ns >= deadline_ns else 'pipe_pressure'

    class TimedLock:
        def __init__(self, lock, trace, stage='hub.lock_wait'):
            self.lock, self.trace, self.stage = lock, trace, stage

        def acquire(self, *args, **kwargs):
            began, cpu = time.monotonic_ns(), time.thread_time_ns()
            result = self.lock.acquire(*args, **kwargs)
            self.trace.record(self.stage, began, cpu, acquired=result)
            return result

        def release(self):
            return self.lock.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *args):
            self.release()

    def track_arrivals(self, mixer):
        original = mixer.push
        def push(peer, frame, now):
            if self.arrivals and now - self.arrivals[-1][1] > .030:
                self.trigger('arrival_gap', gap_ms=(now - self.arrivals[-1][1]) * 1000,
                             sequence=frame[0], captured_ns=frame[2])
            self.arrivals.append((frame[0], now, frame[2]))
            self.all_arrivals.append((frame[0], now, frame[2]))
            return original(peer, frame, now)
        mixer.push = push

    def trace_socket(self, sock):
        from core.audio_wire import HEADER
        trace = self
        class TracedSocket:
            def recvfrom(self, size):
                try:
                    packet, address = sock.recvfrom(size)
                except BlockingIOError:
                    trace.mark(dict(stage='udp.empty', at_ns=time.monotonic_ns()))
                    raise
                now = time.monotonic_ns()
                seq = captured = None
                if len(packet) >= HEADER.size:
                    header = HEADER.unpack(packet[:HEADER.size])
                    if header[0] == b'AUD2':
                        seq, captured = header[4], header[6]
                row = dict(at_ns=now, sequence=seq, captured_ns=captured,
                           size=len(packet), address=address)
                trace.raw_arrivals.append(row)
                trace.last_raw[threading.get_ident()] = row
                trace.mark(dict(stage='udp.recvfrom', **row))
                return packet, address
            def __getattr__(self, name):
                return getattr(sock, name)
        return TracedSocket()

    def _watch(self):
        sampled = 0
        while not self.stop.wait(.005):
            now = time.monotonic_ns()
            if now - sampled >= 50_000_000:
                load = dict(at_ns=now, process_cpu_ns=time.process_time_ns(),
                            threads=threading.active_count())
                if self.system_times:
                    idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
                    if self.system_times(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                        load['system_100ns'] = [idle.value, kernel.value, user.value]
                self.load.append(load)
                sampled = now
            for ident, active in list(self.active.items()):
                if not active or now - active[0] < 10_000_000:
                    continue
                frame = sys._current_frames().get(ident)
                stack = []
                while frame is not None and len(stack) < 10:
                    stack.append((frame.f_code.co_filename, frame.f_code.co_name, frame.f_lineno))
                    frame = frame.f_back
                self.stacks.append(dict(stage=active[1], elapsed_ms=(now - active[0]) / 1e6,
                                        stack=stack))

    def install(self, probe_module=None):
        from core import audio_service
        from core.audio_windows import WindowsAudioAdapter
        self.wrap(WindowsAudioAdapter, 'snapshot', 'windows.output_snapshot')
        self.wrap(WindowsAudioAdapter, 'enumerate_outputs', 'windows.output_enumerate')
        trace = self
        parent = audio_service.PlaybackHub
        class TracedHub(parent):
            def __init__(self, *args, **kwargs):
                kwargs['start'] = False
                super().__init__(*args, **kwargs)
                trace.mixer = self.mixer
                trace.wrap(self.mixer, 'push', 'mixer.push')
                trace.track_arrivals(self.mixer)
                trace.wrap(self.mixer, 'render', 'mixer.render')
                trace.wrap(self.player, 'write_frame', 'native.write_and_attenuate')
                render = self.mixer.render
                def triggered_render(now, **options):
                    due = self.mixer._next_tick
                    entered = time.monotonic()
                    if due is not None and entered - due > .015:
                        trace.trigger('render_late', late_ms=(entered - due) * 1000,
                            supplied_now_age_ms=(entered - now) * 1000,
                            sources={key: dict(next_seq=value.next_seq, queued=len(value.frames),
                                oldest_capture_ns=min((item[2] for item in value.frames.values()), default=None),
                                last_arrival=value.last_arrival) for key, value in self.mixer.sources.items()})
                    return render(now, **options)
                self.mixer.render = triggered_render
                write = self.player.write_frame
                def triggered_write(pcm, deadline):
                    began = time.monotonic_ns()
                    accepted = write(pcm, deadline)
                    trace.mark(dict(stage='windows.admission', at_ns=began,
                        deadline_ns=deadline, headroom_ms=(deadline - began) / 1e6,
                        accepted=accepted, queued=self.player.records.qsize()))
                    if accepted is False:
                        trace.trigger('admission_rejected', deadline_ns=deadline)
                    return accepted
                if hasattr(self.player, 'records'):
                    self.player.write_frame = triggered_write
                    get = self.player.records.get
                    pending = {}
                    pipe = self.player.process.stdin
                    class TracedPipe:
                        def write(_self, data):
                            began, cpu = time.monotonic_ns(), time.thread_time_ns()
                            try:
                                return pipe.write(data)
                            finally:
                                trace.record('windows.pipe_write', began, cpu,
                                    deadline_ns=pending.pop('deadline', None))
                        def __getattr__(_self, name):
                            return getattr(pipe, name)
                    self.player.process.stdin = TracedPipe()
                    def traced_get(*args, **kwargs):
                        if 'deadline' in pending:
                            trace.trigger('writer_expired', deadline_ns=pending.pop('deadline'))
                        began, cpu = time.monotonic_ns(), time.thread_time_ns()
                        value = get(*args, **kwargs)
                        pending['deadline'] = value[0]
                        trace.record('windows.queue_get', began, cpu, deadline_ns=value[0],
                            headroom_ms=(value[0] - time.monotonic_ns()) / 1e6)
                        return value
                    self.player.records.get = traced_get
                trace.wrap(self, '_wait', 'receiver.wait')
                self.lock = trace.TimedLock(self.lock, trace)

            def add(self, peer, channel, sock, **options):
                trace.wrap(channel, 'receive', 'receive.authenticate')
                if hasattr(channel, '_lock'):
                    channel._lock = trace.TimedLock(channel._lock, trace, 'channel.lock_wait')
                return super().add(peer, channel, trace.trace_socket(sock), **options)
        audio_service.PlaybackHub = TracedHub
        parent_send = audio_service.SendStream
        class TracedSend(parent_send):
            def __init__(self, *args, **kwargs):
                kwargs['start'] = False
                super().__init__(*args, **kwargs)
                if getattr(self, 'native_sender', None) is not None:
                    trace.native_senders.append(self)
                    return
                trace.wrap(self.capture, 'read_frame', 'capture.read')
                trace.wrap(self.codec, 'encode', 'opus.encode')
                trace.wrap(self.channel, 'send', 'udp.send')
                self.channel.send = trace.track_send(self.channel.send)
        audio_service.SendStream = TracedSend

        if probe_module is None:
            probe_module = sys.modules.get('__main__')
        if not hasattr(probe_module, 'MacProbeAdapter'):
            raise RuntimeError('runtime trace needs the active service_probe module')
        original_snapshot = probe_module.MacProbeAdapter.snapshot
        # AudioService passes active= on macOS; a wrapper without it made every refresh raise,
        # leaving the receiver with an empty device state that refused every offer.
        def traced_snapshot(adapter, **options):
            began, cpu = time.monotonic_ns(), time.thread_time_ns()
            try:
                return original_snapshot(adapter, **options)
            finally:
                trace.record('output.snapshot', began, cpu)
        probe_module.MacProbeAdapter.snapshot = traced_snapshot
        original_outputs = probe_module.MacProbeAdapter.enumerate_outputs
        def traced_outputs(adapter):
            began, cpu = time.monotonic_ns(), time.thread_time_ns()
            try:
                return original_outputs(adapter)
            finally:
                trace.record('output.enumerate', began, cpu)
        probe_module.MacProbeAdapter.enumerate_outputs = traced_outputs

        original_renew = probe_module.AudioService._renew_control
        def traced_renew(service, link, message):
            began, cpu = time.monotonic_ns(), time.thread_time_ns()
            before = {ident: channel.epoch for item in service.links.values()
                      for ident, channel in item.handles.items()}
            try:
                return original_renew(service, link, message)
            finally:
                after = {ident: channel.epoch for item in service.links.values()
                         for ident, channel in item.handles.items()}
                trace.record('epoch.renewal', began, cpu, message_type=message.get('type'),
                             before=before, after=after)
        probe_module.AudioService._renew_control = traced_renew

        from core.audio_macos import NativeAudioWorker
        original_write_frame = NativeAudioWorker.write_frame
        audio_macos = __import__('core.audio_macos', fromlist=['os'])
        original_init = NativeAudioWorker.__init__
        original_os_write = audio_macos.os.write

        def traced_init(worker, *args, **kwargs):
            original_init(worker, *args, **kwargs)
            worker._runtime_trace = trace

        NativeAudioWorker.__init__ = traced_init

        def traced_write_frame(worker, pcm, deadline):
            entered = time.monotonic_ns()
            cpu = time.thread_time_ns()
            fd = trace.track_native_write(worker, deadline)
            poll = worker.process.poll
            def measured_poll():
                began, used = time.monotonic_ns(), time.thread_time_ns()
                try:
                    return poll()
                finally:
                    trace.record('native.process_poll', began, used)
            worker.process.poll = measured_poll
            headroom = (deadline - entered) / 1e6
            trace.mark(dict(stage='native.entry', at_ns=entered,
                            deadline_headroom_ms=headroom))
            try:
                result = original_write_frame(worker, pcm, deadline)
            finally:
                worker.process.poll = poll
                trace.untrack_native_write(fd)
                trace.record('native.write_frame', entered, cpu,
                             deadline_headroom_ms=headroom)
            if result is False:
                reason = trace.rejection_reason(deadline, time.monotonic_ns(),
                                                trace.write_errors.pop(fd, None) == 'pipe_pressure')
                trace.reject(reason, deadline_headroom_ms=(deadline - time.monotonic_ns()) / 1e6)
            return result

        def traced_os_write(fd, data):
            deadline = trace.write_fd_deadlines.get(fd)
            if deadline is None:
                return original_os_write(fd, data)
            began, cpu = time.monotonic_ns(), time.thread_time_ns()
            trace.mark(dict(stage='native.os_write.entry', at_ns=began,
                            deadline_headroom_ms=(deadline - began) / 1e6))
            try:
                return original_os_write(fd, data)
            except BlockingIOError:
                trace.write_errors[fd] = 'pipe_pressure'
                raise
            finally:
                trace.record('native.os_write', began, cpu,
                             deadline_headroom_ms=(deadline - time.monotonic_ns()) / 1e6)

        NativeAudioWorker.write_frame = traced_write_frame
        audio_macos.os.write = traced_os_write

    def track_send(self, send):
        def tracked(sock, seq, sample, captured_ns, payload):
            row = (seq, self.capture_clock_ns(), captured_ns)
            self.sends.append(row)
            self.all_sends.append(row)
            result = send(sock, seq, sample, captured_ns, payload)
            self.send_completed.append((seq, self.capture_clock_ns(), captured_ns))
            return result
        return tracked

    def report(self):
        self.stop.set()
        self.watcher.join(1)
        send_gaps = [(b[1] - a[1]) / 1e6 for a, b in zip(self.sends, list(self.sends)[1:])]
        ready_delays = [(sent - captured) / 1e6 for _, sent, captured in self.sends]
        native = [dict(getattr(worker, 'native_metrics', {})) for worker in self.native_senders]
        self.maxima['source_timing'] = dict(packets=len(self.sends) + sum(s.get('sent', 0) for s in native),
            max_send_gap_ms=max([*send_gaps, *(s.get('max_inter_send_ns', 0) / 1e6 for s in native)], default=0),
            max_capture_to_send_ms=max([*ready_delays,
                *(s.get('max_capture_to_send_ns', 0) / 1e6 for s in native)], default=0),
            timing_mode='native_aggregate' if native else 'python_ledger')
        return dict(origin_monotonic_ns=self.origin, counts=self.counts,
                    maxima=self.maxima, slow=list(self.slow), stacks=list(self.stacks),
                    arrivals=list(self.arrivals), events=list(self.events),
                    extra_counts=self.extra_counts, extra_maxima=self.extra_maxima,
                    deadline_headroom_min_ms=self.headroom_min,
                    epoch_transitions=list(self.epoch_transitions),
                    rejection_counts=self.rejection_counts,
                    rejections=list(self.rejections), failure_counts=self.failure_counts,
                    failure_windows=list(self.failure_windows), failure_anchors=self.failure_anchors,
                    all_arrivals=list(self.all_arrivals), all_sends=list(self.all_sends),
                    raw_arrivals=list(self.raw_arrivals), send_completed=list(self.send_completed))
