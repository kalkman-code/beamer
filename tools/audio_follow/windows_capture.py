"""Synthetic-only WASAPI process-loopback proof; never opens endpoint capture."""

from array import array
from collections import deque
from contextlib import contextmanager
import math
import queue
import struct
import subprocess
import sys
import threading


@contextmanager
def precise_windows_timers():
    import ctypes
    timer = ctypes.WinDLL('winmm')
    if timer.timeBeginPeriod(1):
        raise RuntimeError('Windows 1 ms timer request failed')
    try:
        yield
    finally:
        timer.timeEndPeriod(1)


class PCMResampler:
    """Stateful linear interpolation to stereo s16/48 kHz for the prototype codec."""

    def __init__(self, rate):
        if type(rate) is not int or rate not in (8000, 16000, 22050, 32000, 44100, 48000, 96000):
            raise ValueError('unsupported input sample rate')
        self.rate = rate
        self.samples = array('h')
        self.position = 0

    def feed(self, pcm):
        if len(pcm) % 4:
            raise ValueError('partial stereo PCM frame')
        self.samples.extend(array('h', pcm))
        result = array('h')
        frames = len(self.samples) // 2
        while self.position // 48000 + 1 < frames:
            index, fraction = divmod(self.position, 48000)
            for channel in range(2):
                a, b = self.samples[index * 2 + channel], self.samples[(index + 1) * 2 + channel]
                result.append(round(a + (b - a) * fraction / 48000))
            self.position += self.rate
        consumed = min(self.position // 48000, frames)
        del self.samples[:consumed * 2]
        self.position -= consumed * 48000
        return result.tobytes()


def tone_amplitude(pcm, hz):
    samples = array('h', pcm)[::2]
    if not samples:
        return 0
    omega = 2 * math.pi * hz / 48000
    real = sum(value * math.cos(omega * n) for n, value in enumerate(samples))
    imag = sum(value * math.sin(omega * n) for n, value in enumerate(samples))
    return 2 * math.hypot(real, imag) / len(samples)


def verify_isolation(pcm):
    target = tone_amplitude(pcm, 997)
    interferer = tone_amplitude(pcm, 1499)
    if target < 1000:
        raise RuntimeError('synthetic target tone is absent')
    if interferer > 10 or interferer / target > .003:
        raise RuntimeError('unrelated synthetic interferer leaked into process capture')
    return {'target_amplitude': round(target, 3), 'interferer_amplitude': round(interferer, 3)}


def validate_packet_time(ns, flags, expected):
    if flags & 4 or not ns:
        raise RuntimeError('WASAPI timestamp error')
    if expected is not None:
        if flags & 1:
            raise RuntimeError('WASAPI capture discontinuity')
        if abs(ns - expected) > 1_000_000:
            raise RuntimeError('WASAPI capture timestamp gap exceeds 1 ms')


def _records(child, rate):
    records = queue.Queue(maxsize=32)
    closing = threading.Event()

    def publish(value):
        while not closing.is_set():
            try:
                records.put(value, timeout=.1)
                return
            except queue.Full:
                continue

    def exact(size):
        data = bytearray()
        while len(data) < size:
            chunk = child.stdout.read(size - len(data))
            if not chunk:
                raise RuntimeError('native capture ended: ' + child.stderr.read().decode('utf-8', 'replace'))
            data.extend(chunk)
        return bytes(data)

    def reader():
        try:
            expected = None
            while not closing.is_set():
                ns, count, flags = struct.unpack('<QII', exact(16))
                if not 0 < count <= rate or not ns:
                    raise RuntimeError('invalid native capture record')
                validate_packet_time(ns, flags, expected)
                expected = ns + count * 1_000_000_000 // rate
                publish((ns, exact(count * 4)))
        except Exception as exc:
            publish(exc)

    worker = threading.Thread(target=reader, name='audwin-native-reader', daemon=True)
    worker.start()
    resampler = PCMResampler(rate)
    pending = bytearray()
    origin = None
    output_samples = 0
    try:
        while True:
            try:
                record = records.get(timeout=6)
            except queue.Empty:
                raise RuntimeError('native process capture read timeout') from None
            if isinstance(record, Exception):
                raise record
            ns, pcm = record
            if origin is None:
                origin = ns
            pending.extend(resampler.feed(pcm))
            while len(pending) >= 1920:
                block = bytes(pending[:1920])
                del pending[:1920]
                yield origin + output_samples * 1_000_000_000 // 48000, block
                output_samples += 480
    finally:
        closing.set()
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=2)
        worker.join(timeout=2)


def windows_synthetic_frames(args, children, stop, total):
    if sys.platform != 'win32':
        raise RuntimeError('process loopback requires Windows')
    if not args.windows_helper:
        raise ValueError('--windows-helper is required; endpoint capture has no fallback')
    rate = args.windows_rate
    owned = []
    streams = []

    def start(mode, value):
        child = subprocess.Popen([args.windows_helper, mode, str(value), str(rate), '40'],
                                 stdin=subprocess.PIPE if mode == 'tone' else subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        owned.append(child)
        children.append(child)
        return child

    def arm(hz):
        child = start('tone', hz)
        # Tone readiness also has a deadline; pipes cannot be selected on Windows.
        ready = queue.Queue()
        threading.Thread(target=lambda: ready.put(child.stdout.readline()), daemon=True).start()
        try:
            line = ready.get(timeout=6)
        except queue.Empty:
            raise RuntimeError('synthetic render readiness timeout') from None
        if line != b'ready\n':
            raise RuntimeError('synthetic render failed: ' + child.stderr.read().decode('utf-8', 'replace'))
        return child

    def trigger(child):
        child.stdin.write(b's\n')
        child.stdin.flush()

    try:
        target = arm(997)
        interferer = arm(1499)
        trigger(interferer)
        # A separate positive control proves that the unrelated process really renders audio.
        control = _records(start('capture', interferer.pid), rate)
        streams.append(control)
        control_pcm = b''.join(next(control)[1] for _ in range(100))
        control.close()
        control_amplitude = tone_amplitude(control_pcm, 1499)
        if control_amplitude < 1000:
            raise RuntimeError('synthetic interferer positive control is silent')
        frames = _records(start('capture', target.pid), rate)
        streams.append(frames)
        silence = b''.join(next(frames)[1] for _ in range(100))
        silence_peak = max(abs(value) for value in array('h', silence))
        if silence_peak > 2:
            raise RuntimeError('process capture is non-silent with the target stopped')
        trigger(target)
        evidence = deque(maxlen=100)
        for index in range(total):
            if stop.is_set():
                return
            ns, pcm = next(frames)
            if index >= min(100, total // 2):
                evidence.append(pcm)
            yield ns, pcm
        isolation = verify_isolation(b''.join(evidence))
        args.windows_capture = dict(
            activation='AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK', mode='include-tree',
            target_pid=target.pid, interferer_pid=interferer.pid,
            input_rate=rate, output_rate=48000, target_hz=997, interferer_hz=1499,
            stopped_target_peak=silence_peak, interferer_control_amplitude=round(control_amplitude, 3),
            timestamp_origin='WASAPI QPC first-sample timestamp (100 ns), resampled sample timeline',
            isolation_verified=True, **isolation)
    finally:
        for stream in streams:
            stream.close()
        for child in owned:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=2)
