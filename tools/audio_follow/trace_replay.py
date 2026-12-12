#!/usr/bin/env python3
"""Replay a measured UDP arrival trace (seq, sender_mono, receiver_mono) through AudioMixer.

Traces come from udp_jitter.py at 100 pps. Render polls every 2 ms on the receiver clock,
like the runtime, so real source/receiver skew is kept. Usage: trace_replay.py <trace.json[.gz]> [seconds]
"""
import gzip, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import audio_engine
from core.audio_codec import FRAME_BYTES, SAMPLES


class Silent:
    def decode(self, payload):
        return bytes(FRAME_BYTES)

    def close(self):
        pass


def run(rows, seconds=None):
    rows = sorted(rows, key=lambda r: r[2])
    t0 = rows[0][2]
    if seconds:
        rows = [r for r in rows if r[2] - t0 <= seconds]
    mixer = audio_engine.AudioMixer(decoder_factory=Silent)
    mixer.add_source('s', delay=.040)
    arrived, residence, series = {}, [], []
    i, now, end = 0, t0, rows[-1][2] + .5
    while now < end:
        while i < len(rows) and rows[i][2] <= now:
            seq, sent, at = rows[i]
            mixer.push('s', (seq, seq * SAMPLES, int(sent * 1e9), b'x'), at)
            arrived[seq] = at
            i += 1
            if i == len(rows):
                mixer.finish('s', max(r[0] for r in rows) + 1)
        if mixer.render(now, max_lateness=.015) is not None:
            for frame in mixer.last_render:
                if frame.valid:
                    r = (mixer.last_deadline - arrived.pop(frame.seq)) * 1000
                    residence.append(r)
                    series.append((mixer.last_deadline - t0, r, frame.seq))
        now += .002
    stats = mixer.stats('s')
    residence.sort()
    q = lambda p: round(residence[min(len(residence) - 1, int(p * len(residence)))], 1)
    # Residence trend includes buffer steps; it does not measure native clock drift.
    tail = [(t, r) for t, r, _ in series if t > 5]
    slope = None
    if len(tail) > 1:
        mx = sum(t for t, _ in tail) / len(tail)
        my = sum(r for _, r in tail) / len(tail)
        slope = sum((t - mx) * (r - my) for t, r in tail) / sum((t - mx) ** 2 for t, _ in tail)
    minute = {}
    for t, r, _ in series:
        minute.setdefault(int(t // 30), []).append(r)
    return dict(frames=len(rows), played=stats['played'], missing=stats['missing'], plc=stats['plc'],
                lost=stats['lost'], late=stats['late'], shed=stats['shed'], holds=stats['buffer_holds'],
                resets=stats['resets'], delay_ms=stats['delay_ms'],
                residence_p50=q(.5), residence_p95=q(.95), residence_max=q(1),
                residence_slope_ms_per_min=round(slope * 60, 3) if slope is not None else None,
                per_30s_min_residence=[round(min(v), 1) for _, v in sorted(minute.items())],
                transitions=[(round(x['at'] - t0, 2), x['reason'], x['before_ms'], x['after_ms'])
                             for x in stats['delay_transitions']])


if __name__ == '__main__':
    path = sys.argv[1]
    rows = json.load(gzip.open(path) if path.endswith('.gz') else open(path))
    out = run(rows, float(sys.argv[2]) if len(sys.argv) > 2 else None)
    print(json.dumps(out, indent=1))
