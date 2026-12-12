"""Opt-in native 240 Hz elapsed-work gate; run on controlled reference hardware."""

import json
import math
import time
from types import SimpleNamespace

from core import effects


# Re-measure these values with this probe on the same host class before updating the release gate.
MAC_RELEASE_P95_MS = 11.3
MAC_RELEASE_WORST_MS = 12.6


def viewport(pen):
    a, b, c, d = pen.bounds
    left, top = max(0, math.floor(a)-2), max(0, math.floor(b)-2)
    return left, top, max(1, min(1728, math.ceil(c)+2)-left), max(1, min(1080, math.ceil(d)+2)-top)


def result_for(costs, backend, style):
    p95_ms = sorted(costs)[37] * 1000
    worst_ms = max(costs) * 1000
    target_ms = 1000 / 240
    result = dict(backend=backend, style=style, rate=240, scale=2, clock='perf_counter',
                  p95_ms=p95_ms, worst_ms=worst_ms, budget_ms=target_ms,
                  p95_target_distance_ms=p95_ms-target_ms,
                  worst_target_distance_ms=worst_ms-target_ms)
    if backend == 'mac':
        result.update(release_p95_ms=MAC_RELEASE_P95_MS, release_worst_ms=MAC_RELEASE_WORST_MS)
    return result


def assert_gate(test, result):
    if result['backend'] == 'mac':
        test.assertLessEqual(result['p95_ms'], result['release_p95_ms'], result)
        test.assertLessEqual(result['worst_ms'], result['release_worst_ms'], result)
    else:
        test.assertLessEqual(result['worst_ms'], result['budget_ms'], result)


def check(test, backend, render):
    style, kind, since = ('rupture', 'depart', .04) if backend == 'mac' else ('jacquard', 'arrive', .24)
    fx = effects.effect(style)
    s = effects.state(1728, 1080, backend, 'corner', ['#4dba27'],
        region=SimpleNamespace(kind='corner', edge='left', corner='top_left', x=0, y=0, w=1, h=1080),
        point=effects.point(2, 2), edge='left', along=.5, pressure=.8, tick=None, since=since,
        reduced=False, dark=True)
    costs = []
    for index in range(50):
        start = time.perf_counter()
        pen = effects.draw(fx, kind, s)
        pen.clip = (0, 0, 1728, 1080)
        render(pen)
        elapsed = time.perf_counter()-start
        if index >= 10:
            costs.append(elapsed)
    result = result_for(costs, backend, style)
    print(json.dumps(result), flush=True)
    assert_gate(test, result)
