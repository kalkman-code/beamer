"""Read-only mini benchmark of added clean-path native geometry query cost.

No cursor movement, window, keyboard event, injection or Beamer app is started.
This measures receiver processing overhead; physical source-to-display latency
still belongs to the later live feel test.
"""

import json
from pathlib import Path
import statistics
import sys
import time
from types import SimpleNamespace

from core import cursor_motion
from core.tests.responder_harness import Machine
import desktop_mac


def main():
    machine = Machine([])
    server = machine.responder
    server._desktop = desktop_mac
    link = SimpleNamespace(held={}, pointer_gesture=[], cursor_motion=cursor_motion.Motion(),
                           cursor_disabled=False, cursor_unsettled_truth=None)
    server._owner = link
    try:
        desktop_mac.monitors()
    except RuntimeError as error:
        result = dict(status='unavailable', reason=str(error), native_input_sent=False)
        Path(sys.argv[1]).write_text(json.dumps(result, indent=2)+'\n')
        print(json.dumps(result))
        return 2
    read = dict(dx=4, dy=0)
    samples = []
    for index in range(500):
        started = time.perf_counter_ns()
        server._cursor_safe_locked(link, read)
        # These are the before/after reads around the unchanged native injector.
        desktop_mac.cursor_position()
        desktop_mac.cursor_position()
        elapsed = (time.perf_counter_ns()-started)/1e6
        if index >= 20:
            samples.append(elapsed)
    ordered = sorted(samples)
    result = dict(samples=len(samples), median_ms=statistics.median(samples),
                  p95_ms=ordered[int(len(ordered)*.95)], max_ms=max(samples),
                  added_queue_ms=0, native_input_sent=False,
                  limitation='Processing overhead only; no physical source-to-display claim')
    Path(sys.argv[1]).write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result))
    return int(result['p95_ms'] > 8)


if __name__ == '__main__':
    raise SystemExit(main())
