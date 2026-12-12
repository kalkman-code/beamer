"""Synthetic silence through the production mixer; never captures app audio."""

import argparse
import ctypes
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.audio_codec import Opus
from core.audio_runtime import PlaybackHub


def run(seconds, helper=None, timer=False):
    class Player:
        def write_frame(self, pcm, deadline):
            return True
        def close(self):
            pass

    codec = Opus()
    payload = codec.encode(bytes(1920))
    codec.close()

    class Channel:
        epoch = 1
        sequence = 0
        def receive(self, sock):
            captured = start + self.sequence * .01
            if time.monotonic() < captured or self.sequence >= seconds * 100:
                raise BlockingIOError()
            seq = self.sequence
            self.sequence += 1
            return seq, seq * 480, round(captured * 1e9), payload
        def revoke(self):
            pass

    class Socket:
        def close(self):
            pass

    with ExitStack() as cleanup:
        player = Player()
        if helper:
            from core.audio_windows import WindowsAudioAdapter
            adapter = WindowsAudioAdapter(helper)
            cleanup.callback(adapter.close)
            outputs = adapter.enumerate_outputs()
            if not outputs:
                raise RuntimeError('No active native output; no fallback attempted')
            player = adapter.playback(outputs[0]['id'])
        start = time.monotonic() + .05
        failures = []
        winmm = ctypes.WinDLL('winmm') if timer else None
        if winmm:
            if winmm.timeBeginPeriod(1):
                raise OSError('Timer request failed')
            cleanup.callback(winmm.timeEndPeriod, 1)
        hub = PlaybackHub(player, failures.append, start=False)
        cleanup.callback(hub.close)
        channel = Channel()
        hub.add('synthetic-silence', channel, Socket())
        delays = []
        hub.start()
        while time.monotonic() < start + seconds:
            time.sleep(.02)
            observed = hub.observation(measurements=True)
            count = observed['submission_count']
            if count > len(delays):
                delta = count - len(delays)
                if delta > len(observed['submissions']):
                    raise RuntimeError('bounded playback measurement coverage was lost')
                delays.extend((at - captured) / 1e6 for at, captured in
                              observed['submissions'][-delta:])
        hub.stop.set()
        hub.thread.join(2)
        with hub.lock:
            result = dict(seconds=seconds, native=bool(helper), external_timer=timer,
                generated=channel.sequence, rendered=hub.rendered,
                native_admission_drops=hub.dropped, failures=failures,
                sources=hub.mixer.source_stats,
                max_iteration_ms=hub.max_iteration_ms,
                monotonic_clock=time.get_clock_info('monotonic').implementation)
        def p95(values):
            return sorted(values)[min(len(values) - 1, int(len(values) * .95))] if values else None
        result['capture_to_admission_p95_ms'] = p95(delays)
        result['tail_p95_ms'] = p95(delays[-1000:])
        if helper:
            time.sleep(.08)
            player.process.stdin.close()
            result['helper_exit'] = player.process.wait(timeout=3)
            player.errors.join(1)
            result['helper_report'] = json.loads(bytes(player._stderr).splitlines()[-1])
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=30, choices=range(1, 601))
    parser.add_argument('--helper')
    parser.add_argument('--timer', action='store_true')
    args = parser.parse_args()
    print(json.dumps(run(args.seconds, args.helper, args.timer), sort_keys=True))
