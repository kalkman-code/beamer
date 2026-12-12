"""Primitive, bounded timing for the owned silent fixture; no audio policy changes."""

from array import array
import base64
import gc
import struct
import sys
import threading
import time
import zlib


# Arguments are numeric only. Event decoding and receipt construction happen after stop.
EVENTS = {
    1: ('lock_entry', 'lock', 'owner_ident', 'depth'),
    2: ('lock_acquired', 'lock', 'owner_ident', 'depth'),
    3: ('lock_release_entry', 'lock', 'owner_ident', 'depth'),
    4: ('gc_start', 'generation', 'collected', 'uncollectable'),
    5: ('gc_stop', 'generation', 'collected', 'uncollectable'),
    6: ('wait_pause', 'began_mono_ns', 'began_qpc_ns', 'began_cpu_ns'),
    7: ('lock_refused', 'lock', 'owner_ident', 'depth'),
    8: ('lock_released', 'lock', 'owner_ident', 'remaining_depth'),
    10: ('capture_entry', 'sequence', 'unused', 'unused'),
    11: ('capture_return', 'sequence', 'captured_ns', 'bytes'),
    12: ('encode_entry', 'sequence', 'unused', 'unused'),
    13: ('encode_return', 'sequence', 'unused', 'bytes'),
    14: ('send_entry', 'sequence', 'captured_ns', 'unused'),
    15: ('send_return', 'sequence', 'captured_ns', 'unused'),
    20: ('udp_receipt', 'sequence', 'captured_ns', 'bytes'),
    21: ('authenticated', 'sequence', 'captured_ns', 'unused'),
    22: ('authentication_rejected', 'unused', 'unused', 'unused'),
    23: ('source_push', 'sequence', 'captured_ns', 'accepted'),
    24: ('render_entry', 'supplied_mono_ns', 'due_mono_ns', 'queued_frames'),
    25: ('render_return', 'deadline_mono_ns', 'has_pcm', 'rendered_sources'),
    26: ('admission_entry', 'deadline_mono_ns', 'owner_pre_admission_mono_ns', 'unused'),
    27: ('admission_return', 'deadline_mono_ns', 'accepted', 'queued_records'),
    30: ('writer_get', 'deadline_mono_ns', 'unused', 'unused'),
    31: ('pipe_entry', 'native_deadline_qpc_ns', 'bytes', 'unused'),
    32: ('pipe_return', 'native_deadline_qpc_ns', 'bytes_written', 'unused'),
}
COLUMNS = ('event', 'mono_ns', 'qpc_ns', 'thread_cpu_ns', 'arg0', 'arg1', 'arg2')


class _Ring:
    def __init__(self, capacity):
        self.capacity = capacity
        self.columns = tuple(array('q', [0]) * capacity for _ in COLUMNS)
        self.archive = tuple(array('q') for _ in COLUMNS)
        self.written = self.read = self.lost = 0
        self.identity = None

    def append(self, code, mono, qpc, cpu, a, b, c):
        position = self.written
        if position - self.read >= self.capacity:
            self.lost += 1
            return
        index = position % self.capacity
        columns = self.columns
        columns[0][index] = code
        columns[1][index] = mono
        columns[2][index] = qpc
        columns[3][index] = cpu
        columns[4][index] = a
        columns[5][index] = b
        columns[6][index] = c
        # The consumer never sees a partially written record.
        self.written = position + 1

    def drain(self, remaining):
        end = self.written
        count = end - self.read
        take = min(count, remaining)
        begin = self.read % self.capacity
        first = min(take, self.capacity - begin)
        for column, destination in zip(self.columns, self.archive):
            destination.extend(column[begin:begin + first])
            if take > first:
                destination.extend(column[:take - first])
        self.lost += count - take
        self.read = end
        return take


class PauseLedger:
    def __init__(self, *, capacity=8192, slots=12, limit=3_000_000, collect=True):
        if capacity < 1 or slots < 1 or limit < 1:
            raise ValueError('ledger bounds must be positive')
        self.rings = tuple(_Ring(capacity) for _ in range(slots))
        self.limit = limit
        self.retained = 0
        self.unregistered = 0
        self.local = threading.local()
        self.registration = threading.Lock()
        self.next_slot = 0
        self.next_lock = 0
        self.locks = {}
        self.patches = []
        self.owned_threads = []
        self.native_senders = []
        self.collector_error = ''
        self.origin_mono = time.monotonic_ns()
        self.origin_qpc = time.perf_counter_ns()
        self.stop = threading.Event()
        self.closed = False
        self._result = None
        self.register()
        self.callback = self._gc
        gc.callbacks.append(self.callback)
        self.collector = threading.Thread(target=self._collect, daemon=True,
                                          name='audio-pause-ledger')
        if collect:
            self.collector.start()

    def register(self):
        if getattr(self.local, 'ring', None) is not None:
            return self.local.ring
        with self.registration:
            if self.next_slot == len(self.rings):
                self.unregistered += 1
                return None
            ring = self.rings[self.next_slot]
            self.next_slot += 1
            self.local.ring = ring
            thread = threading.current_thread()
            ring.identity = dict(ident=threading.get_ident(), native_id=threading.get_native_id(),
                                 name=thread.name)
            return ring

    def emit(self, code, a=0, b=0, c=0):
        if self.closed:
            return
        ring = getattr(self.local, 'ring', None)
        if ring is None:
            ring = self.register()
        if ring is not None and not self.closed:
            ring.append(code, time.monotonic_ns(), time.perf_counter_ns(),
                        time.thread_time_ns(), a, b, c)

    def _gc(self, phase, info):
        self.emit(4 if phase == 'start' else 5, info['generation'],
                  info.get('collected', 0), info.get('uncollectable', 0))

    def drain(self):
        for ring in self.rings:
            self.retained += ring.drain(max(0, self.limit - self.retained))

    def _collect(self):
        self.register()
        try:
            while not self.stop.wait(.05):
                self.drain()
        except Exception as error:
            self.collector_error = type(error).__name__ + ': ' + str(error)
            self.stop.set()

    def patch(self, owner, name, replacement):
        self.patches.append((owner, name, getattr(owner, name)))
        setattr(owner, name, replacement)

    def own_thread(self, thread):
        self.owned_threads.append(thread)
        run = thread.run
        ledger = self
        def registered_run():
            ledger.register()
            return run()
        self.patch(thread, 'run', registered_run)

    def wrap_lock(self, lock):
        if isinstance(lock, self.TimedLock) and lock.ledger is self:
            return lock
        self.register()
        with self.registration:
            wrapped = self.locks.get(id(lock))
            if wrapped is None:
                wrapped = self.TimedLock(lock, self)
                self.locks[id(lock)] = wrapped
            return wrapped

    def trace_lock(self, owner, name):
        original = getattr(owner, name)
        wrapped = self.wrap_lock(original)
        # A channel inherits its session's wrapper. Restore both aliases to the raw lock.
        self.patches.append((owner, name, wrapped.lock))
        setattr(owner, name, wrapped)
        return wrapped

    class TimedLock:
        def __init__(self, lock, ledger):
            self.lock, self.ledger = lock, ledger
            ledger.next_lock += 1
            self.identity = ledger.next_lock
            self._owners = {}
            self._last_owner = 0

        @property
        def owner(self):
            return self._last_owner if self.depth else 0

        @property
        def depth(self):
            return self._owners.get(self._last_owner, 0)

        def acquire(self, *args, **kwargs):
            self.ledger.emit(1, self.identity, self.owner, self.depth)
            acquired = self.lock.acquire(*args, **kwargs)
            if acquired:
                owner = threading.get_ident()
                self._owners[owner] = self._owners.get(owner, 0) + 1
                self._last_owner = owner
                self.ledger.emit(2, self.identity, self.owner, self.depth)
            else:
                self.ledger.emit(7, self.identity, self.owner, self.depth)
            return acquired

        def release(self):
            owner = threading.get_ident()
            depth = self._owners.get(owner, 0)
            if depth < 1:
                return self.lock.release()
            self.ledger.emit(3, self.identity, owner, depth)
            result = self.lock.release()
            # Removing only this owner's entry cannot erase a new owner's acquisition.
            if depth == 1:
                self._owners.pop(owner, None)
            else:
                self._owners[owner] = depth - 1
            self.ledger.emit(8, self.identity, owner, depth - 1)
            return result

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *args):
            self.release()

    def trace_socket(self, sock):
        from core.audio_wire import HEADER
        ledger = self
        class TracedSocket:
            def recvfrom(self, size):
                packet, address = sock.recvfrom(size)
                if len(packet) >= HEADER.size and packet[:4] == b'AUD2':
                    values = HEADER.unpack_from(packet)
                    ledger.emit(20, values[4] if values[4] < 2**63 else -1,
                                values[6] if values[6] < 2**63 else -1, len(packet))
                return packet, address
            def __getattr__(self, name):
                return getattr(sock, name)
        return TracedSocket()

    def install(self, probe_module=None):
        from core import audio_service, protocol
        from core.audio_wire import AudioChannel
        from core.audio_windows import WindowsPlaybackWorker
        ledger = self
        session_init = protocol.LinkSession.__init__
        def registered_session(session, *args, **kwargs):
            session_init(session, *args, **kwargs)
            ledger.trace_lock(session, '_media_lock')
        self.patch(protocol.LinkSession, '__init__', registered_session)
        channel_init = AudioChannel.__init__
        def registered_channel(channel, *args, **kwargs):
            channel_init(channel, *args, **kwargs)
            ledger.trace_lock(channel, '_lock')
        self.patch(AudioChannel, '__init__', registered_channel)
        writer_run = WindowsPlaybackWorker._write
        def registered_writer(worker):
            ledger.register()
            ledger.owned_threads.append(threading.current_thread())
            return writer_run(worker)
        self.patch(WindowsPlaybackWorker, '_write', registered_writer)
        parent = audio_service.PlaybackHub
        class TracedHub(parent):
            def __init__(self, *args, **kwargs):
                kwargs['start'] = False
                super().__init__(*args, **kwargs)
                ledger.own_thread(self.thread)
                ledger.trace_lock(self, 'lock')
                wait = self.stop.wait
                def waited(timeout):
                    mono, qpc, cpu = time.monotonic_ns(), time.perf_counter_ns(), time.thread_time_ns()
                    result = wait(timeout)
                    if timeout == .002 and time.perf_counter_ns() - qpc >= 5_000_000:
                        ledger.emit(6, mono, qpc, cpu)
                    return result
                ledger.patch(self.stop, 'wait', waited)
                push = self.mixer.push
                def pushed(peer, frame, now):
                    result = push(peer, frame, now)
                    ledger.emit(23, frame[0], frame[2], int(bool(result)))
                    return result
                ledger.patch(self.mixer, 'push', pushed)
                render = self.mixer.render
                def rendered(now, **options):
                    due = self.mixer._next_tick
                    due_now = due is not None and time.monotonic() + 1e-9 >= due
                    if due_now:
                        queued = 0
                        for source in self.mixer.sources.values():
                            queued += len(source.frames)
                        ledger.emit(24, round(now * 1e9), round(due * 1e9), queued)
                    result = render(now, **options)
                    if due_now:
                        ledger.emit(25, round((self.mixer.last_deadline or 0) * 1e9),
                                    int(result is not None), len(self.mixer.last_render))
                    return result
                ledger.patch(self.mixer, 'render', rendered)
                write = self.player.write_frame
                def admitted(pcm, deadline):
                    ledger.emit(26, deadline, round(self.pre_admission_clock * 1e9))
                    result = write(pcm, deadline)
                    ledger.emit(27, deadline, int(result is not False),
                                len(self.player.records.queue) if hasattr(self.player, 'records') else 0)
                    return result
                ledger.patch(self.player, 'write_frame', admitted)
                if hasattr(self.player, 'records'):
                    get = self.player.records.get
                    def got(*args, **kwargs):
                        result = get(*args, **kwargs)
                        ledger.emit(30, result[0])
                        return result
                    ledger.patch(self.player.records, 'get', got)
                    pipe = self.player.process.stdin
                    class TracedPipe:
                        def write(_self, data):
                            target = struct.unpack_from('<Q', data)[0] if len(data) >= 8 else 0
                            ledger.emit(31, target, len(data))
                            result = pipe.write(data)
                            ledger.emit(32, target, result if result is not None else -1)
                            return result
                        def __getattr__(_self, name):
                            return getattr(pipe, name)
                    ledger.patch(self.player.process, 'stdin', TracedPipe())

            def add(self, peer, channel, sock, **options):
                receive = channel.receive
                def received(transport):
                    try:
                        frame = receive(transport)
                    except ValueError:
                        ledger.emit(22)
                        raise
                    ledger.emit(21, frame[0], frame[2])
                    return frame
                ledger.patch(channel, 'receive', received)
                if hasattr(channel, '_lock'):
                    ledger.trace_lock(channel, '_lock')
                return super().add(peer, channel, ledger.trace_socket(sock), **options)
        self.patch(audio_service, 'PlaybackHub', TracedHub)
        parent_send = audio_service.SendStream
        class TracedSend(parent_send):
            def __init__(self, *args, **kwargs):
                kwargs['start'] = False
                super().__init__(*args, **kwargs)
                ledger.own_thread(self.thread)
                if getattr(self, 'native_sender', None) is not None:
                    # Native stages publish their own numeric timing; Python wraps only control.
                    ledger.native_senders.append(self)
                    return
                capture = self.capture.read_frame
                def captured(timeout):
                    ledger.emit(10, self.sent)
                    result = capture(timeout)
                    ledger.emit(11, self.sent, result[0], len(result[1]))
                    return result
                ledger.patch(self.capture, 'read_frame', captured)
                encode = self.codec.encode
                def encoded(pcm):
                    ledger.emit(12, self.sent)
                    result = encode(pcm)
                    ledger.emit(13, self.sent, 0, len(result))
                    return result
                ledger.patch(self.codec, 'encode', encoded)
                send = self.channel.send
                def sent(sock, seq, sample, captured_ns, payload):
                    ledger.emit(14, seq, captured_ns)
                    result = send(sock, seq, sample, captured_ns, payload)
                    ledger.emit(15, seq, captured_ns)
                    return result
                ledger.patch(self.channel, 'send', sent)
                if hasattr(self.channel, '_lock'):
                    ledger.trace_lock(self.channel, '_lock')
        self.patch(audio_service, 'SendStream', TracedSend)

    def report(self):
        if self._result is not None:
            return self._result
        if any(thread.is_alive() for thread in self.owned_threads):
            raise RuntimeError('pause ledger producers must stop before reporting')
        self.closed = True
        if self.callback in gc.callbacks:
            gc.callbacks.remove(self.callback)
        self.stop.set()
        if self.collector.ident is not None and threading.current_thread() is not self.collector:
            self.collector.join(2)
        if self.collector.is_alive():
            raise RuntimeError('pause ledger collector did not stop')
        self.drain()
        for owner, name, original in reversed(self.patches):
            setattr(owner, name, original)
        self.patches.clear()
        if self.collector_error:
            raise RuntimeError('pause ledger collector failed: ' + self.collector_error)
        streams = []
        for ring in self.rings:
            if ring.identity is not None:
                streams.append(dict(thread=ring.identity, written=ring.written, lost=ring.lost,
                    row_count=len(ring.archive[0]),
                    columns=[base64.b64encode(zlib.compress(column.tobytes(), 1)).decode('ascii')
                             for column in ring.archive]))
        self._result = dict(columns=COLUMNS, events=EVENTS, streams=streams,
            sender_stage_mode='native_aggregate' if self.native_senders else 'python_ledger',
            native_sender_timing=[dict(getattr(worker, 'native_metrics', {}))
                                  for worker in self.native_senders],
            origin_mono_ns=self.origin_mono, origin_qpc_ns=self.origin_qpc,
            retained=self.retained, limit=self.limit,
            lost=sum(ring.lost for ring in self.rings), unregistered_threads=self.unregistered,
            encoding='zlib+base64 per column', element_type='signed int64', byteorder=sys.byteorder,
            wait_pause_threshold_ms=5,
            clock='mono_ns uses Python monotonic; qpc_ns uses perf_counter and joins native trace')
        return self._result
