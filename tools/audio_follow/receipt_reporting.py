"""Opt-in probe reporting; no playout or qualification policy."""
import os
import gc
import json
from pathlib import Path
import subprocess
import threading
import time


def helper_result(player):
    player.process.stdin.close()
    code = player.process.wait(timeout=3)
    player.errors.join(1)
    stderr = bytes(player._stderr).decode('utf-8', 'replace')
    report, error = None, ''
    try:
        report = json.loads(stderr.splitlines()[-1])
        if not isinstance(report, dict):
            raise ValueError('native report is not an object')
    except (IndexError, ValueError) as failure:
        report, error = None, str(failure)
    return dict(helper_exit=code, helper_report=report, helper_stderr=stderr,
                helper_report_error=error)


class ReceiverDiagnostics:
    """Retain stop causes and Python pauses without changing audio policy."""
    def __init__(self):
        import sys
        from core.audio_windows import WindowsPlaybackWorker
        self.events, self.collections = [], {}
        self.began = None
        self.original_run = subprocess.run
        self.original_close = WindowsPlaybackWorker.close
        def event(kind, **details):
            self.events.append(dict(kind=kind, at_ns=time.perf_counter_ns(), **details))
            del self.events[:-128]
        def run(command, *args, **kwargs):
            observed = isinstance(command, (list, tuple)) and len(command) == 2 and command[1] == 'outputs'
            if observed:
                event('enumeration_start')
            try:
                result = self.original_run(command, *args, **kwargs)
            except Exception as error:
                if observed:
                    event('enumeration_error', error=type(error).__name__)
                raise
            if observed:
                event('enumeration_done', returncode=result.returncode,
                      stdout=result.stdout.decode('utf-8', 'replace')[:4096])
            return result
        def close(worker):
            stack, frame = [], sys._getframe(1)
            while frame is not None and len(stack) < 12:
                stack.append(frame.f_code.co_name)
                frame = frame.f_back
            event('player_close', already_closed=worker.closed.is_set(),
                  returncode=worker.process.poll(), error=str(worker._error or ''), stack=stack)
            return self.original_close(worker)
        def collection(phase, info):
            if phase == 'start':
                self.began = time.perf_counter_ns()
            elif self.began is not None:
                elapsed = (time.perf_counter_ns() - self.began) / 1e6
                generation = info['generation']
                self.collections[generation] = self.collections.get(generation, 0) + 1
                if elapsed >= 5:
                    event('gc_pause', generation=generation, elapsed_ms=elapsed)
                self.began = None
        self.callback = collection
        self.worker_class = WindowsPlaybackWorker
        subprocess.run = run
        WindowsPlaybackWorker.close = close
        gc.callbacks.append(collection)

    def close(self):
        gc.callbacks.remove(self.callback)
        subprocess.run = self.original_run
        self.worker_class.close = self.original_close
        return dict(events=self.events, collections=self.collections)


class HostLoad:
    def __init__(self):
        self.samples = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name='audio-host-report')
        self.thread.start()

    def _run(self):
        while not self.stop.is_set():
            sample = dict(at_ns=time.monotonic_ns(), load_average=os.getloadavg())
            try:
                names = subprocess.check_output(['ps', '-axo', 'comm='], text=True).splitlines()
                sample.update(xcodebuild=any(Path(n).name == 'xcodebuild' for n in names),
                              launchd_sim=any(Path(n).name == 'launchd_sim' for n in names))
            except (OSError, subprocess.SubprocessError) as error:
                sample['process_sample_error'] = str(error)
            self.samples.append(sample)
            self.stop.wait(1)

    def close(self):
        self.stop.set()
        self.thread.join(2)
        return self.samples


class HoldCounters(dict):
    def __init__(self, stats):
        super().__init__(stats)
        self.events = self.run = self.longest = 0

    def __setitem__(self, key, value):
        delta = value - self.get(key, 0)
        if key == 'buffer_holds' and delta > 0:
            if not self.run:
                self.events += 1
            self.run += delta
            self.longest = max(self.longest, self.run)
        elif key in ('played', 'missing', 'shed', 'resets') and delta > 0:
            self.run = 0
        super().__setitem__(key, value)

    def report(self):
        return dict(events=self.events, longest_ms=self.longest * 10,
                    hold_frames=self['buffer_holds'], sheds=self['shed'])


def track_holds():
    from core.audio_engine import AudioMixer
    original = AudioMixer.add_source
    def add(mixer, source_id, *args, **kwargs):
        result = original(mixer, source_id, *args, **kwargs)
        source = mixer.sources[source_id]
        source.stats = HoldCounters(source.stats)
        return result
    AudioMixer.add_source = add
