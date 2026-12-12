"""Exercise only an owned synthetic playback node through the Linux PCM adapter."""

import argparse
from array import array
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import resource
import select
import subprocess
import sys
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.audio_linux import FRAME_BYTES, PipeWireAdapter, _stop_process


def percentile(values, fraction):
    values = sorted(values)
    return round(values[min(len(values) - 1, math.ceil(len(values) * fraction) - 1)], 3) if values else None


def cpu_seconds():
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.process_time() + children.ru_utime + children.ru_stime


class OwnedTone:
    def __init__(self, seconds):
        if sys.platform != 'linux' or not 1 <= seconds <= 1810:
            raise ValueError('The synthetic tone requires Linux and a bounded duration')
        self.node_name = 'beamer.audwire.synthetic.' + uuid.uuid4().hex
        props = json.dumps({'node.name': self.node_name,
                            'node.description': 'Beamer synthetic 997 Hz tone',
                            'node.always-process': True, 'node.dont-fallback': True})
        self.process = subprocess.Popen(['pw-play', '--target=0', '--properties', props,
                             '--raw', '--rate=48000', '--channels=2', '--format=s16',
                             '--latency=480', '-'], stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.stop = threading.Event()
        self.errors = []
        self.writer = None
        self._end = time.monotonic() + seconds + 15
        adapter = PipeWireAdapter()
        try:
            deadline = time.monotonic() + 3
            source = None
            while time.monotonic() < deadline and self.process.poll() is None:
                source = next((item for item in adapter.enumerate_sources()
                               if item['id'].endswith(':' + self.node_name)), None)
                if source:
                    break
                time.sleep(.025)
            if source is None:
                raise RuntimeError('Owned synthetic playback node was not published')
            self.identity = source['id']
            self.writer = threading.Thread(target=self._feed, name='audwire-synthetic-tone', daemon=True)
            self.writer.start()
        except BaseException:
            self.close()
            raise
        finally:
            adapter.close()

    def _feed(self):
        os.set_blocking(self.process.stdin.fileno(), False)
        sequence = 0
        try:
            while not self.stop.is_set() and time.monotonic() < self._end:
                pcm = array('h', (int(4000 * math.sin(2 * math.pi * 997 *
                                  (sequence * 480 + index) / 48000))
                                  for index in range(480) for _ in range(2)))
                if sys.byteorder != 'little':
                    pcm.byteswap()
                pending = memoryview(pcm.tobytes())
                deadline = time.monotonic() + 2
                while pending and not self.stop.is_set():
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Synthetic tone pipe stalled')
                    if select.select([], [self.process.stdin], [], .05)[1]:
                        pending = pending[os.write(self.process.stdin.fileno(), pending):]
                sequence += 1
        except (OSError, ValueError, TimeoutError) as exc:
            if not self.stop.is_set():
                self.errors.append(str(exc))

    def close(self):
        self.stop.set()
        _stop_process(self.process)
        if self.writer:
            self.writer.join(timeout=.5)
        self.process.stdin.close()


def run(seconds):
    if sys.platform != 'linux':
        raise RuntimeError('The native PipeWire adapter proof requires Linux')
    cpu_start, wall_start = cpu_seconds(), time.monotonic()
    with ExitStack() as cleanup:
        adapter = PipeWireAdapter()
        cleanup.callback(adapter.close)
        tone = OwnedTone(seconds)
        cleanup.callback(tone.close)
        worker = adapter.capture((tone.identity,))
        cleanup.callback(worker.close)
        stamps, durations, frequencies, peaks = [], [], [], []
        started = time.monotonic()
        deadline = started + seconds * 1.5 + 2
        while len(stamps) < round(seconds * 100) and time.monotonic() < deadline:
            before = time.monotonic_ns()
            stamp, pcm = worker.read_frame(.5)
            if len(pcm) != FRAME_BYTES:
                raise RuntimeError('The native adapter returned a partial frame')
            durations.append((time.monotonic_ns() - before) / 1e6)
            stamps.append(stamp)
            values = array('h', pcm)
            if sys.byteorder != 'little':
                values.byteswap()
            left = values[::2]
            peaks.append(max(abs(value) for value in left))
            crossings = sum((a < 0) != (b < 0) for a, b in zip(left, left[1:]))
            frequencies.append(crossings * 48000 / (2 * (len(left) - 1)))
        elapsed = time.monotonic() - started
        worker.close()
        tone.close()
        adapter.close()
        total_wall = time.monotonic() - wall_start
        frames = len(stamps)
        drift_ms = ((stamps[-1] - stamps[0]) / 1e6 - (frames - 1) * 10) if frames > 1 else None
        return dict(status='ok' if frames == round(seconds * 100) and elapsed < seconds * 1.15
                    and peaks and min(peaks) > 0 and not tone.errors else 'slow-or-failed',
                    seconds=seconds, frames=frames, elapsed_seconds=round(elapsed, 3),
                    frames_per_second=round(frames / elapsed, 3),
                    cpu_percent_one_core=round((cpu_seconds() - cpu_start) / total_wall * 100, 3),
                    cpu_scope='probe Python plus reaped pw-dump, pw-record and synthetic pw-play children; includes startup',
                    read_call_ms=dict(p50=percentile(durations, .5), p95=percentile(durations, .95)),
                    frequency_hz=dict(p50=percentile(frequencies, .5), p95=percentile(frequencies, .95)),
                    silence_frames=sum(peak == 0 for peak in peaks), peak_pcm=max(peaks, default=0),
                    pcm_clock_drift_ms=round(drift_ms, 3) if drift_ms is not None else None,
                    source_identity=tone.identity, source_node=tone.node_name, sink_monitor=False,
                    timestamp_origin='monotonic immediately after full raw PCM frame read; excludes previous PipeWire and pipe buffering',
                    errors=tone.errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=float, default=2)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 60:
        parser.error('--seconds must be between 1 and 60')
    result = run(args.seconds)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result['status'] == 'ok' else 1


if __name__ == '__main__':
    raise SystemExit(main())
