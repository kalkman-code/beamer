"""60 s native product sender under an owned CPU hog; authenticated local UDP only."""

import argparse
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.audio_follow.test_mac_sender import NativeLoopback


def run(args):
    cpus = os.cpu_count()
    if not cpus:
        raise RuntimeError('Host CPU count is unavailable')
    load_before = list(os.getloadavg())
    began = time.monotonic()
    hog = subprocess.Popen([args.hog, str(cpus), str(args.seconds + 10)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    fixture = None
    try:
        if not select.select([hog.stdout], [], [], 5)[0] or hog.stdout.readline().strip() != 'ready':
            raise RuntimeError('CPU hog did not start')
        fixture = NativeLoopback(args.helper, source_seconds=args.seconds + 10)
        startup_deadline = time.monotonic() + 5
        measured_start = None
        until = None
        received = 0
        previous = None
        missing = 0
        first_capture = last_capture = None
        renew_at = time.monotonic() + 40
        hog_early_exit = False
        def consume(frame):
            nonlocal previous, missing, received, first_capture, last_capture, measured_start, until
            missing += max(0, frame[0] - previous - 1) if previous is not None else frame[0]
            previous = frame[0]
            received += 1
            first_capture = first_capture if first_capture is not None else frame[2]
            last_capture = frame[2]
            if measured_start is None:
                measured_start = time.monotonic()
                until = measured_start + args.seconds

        while True:
            now = time.monotonic()
            span = (last_capture - first_capture) / 1e9 if received else 0
            if until is not None and now >= until and span >= args.seconds:
                break
            if (until is None and now >= startup_deadline) or (until is not None and now > until + .5):
                raise RuntimeError('Native sender did not supply the complete 60 s interval')
            if hog.poll() is not None:
                hog_early_exit = True
                break
            if select.select([fixture.rx_socket], [], [], .05)[0]:
                consume(fixture.rx.receive(fixture.rx_socket))
            if time.monotonic() >= renew_at:
                fixture.renew()
                renew_at = float('inf')
            if fixture.failures:
                raise RuntimeError(fixture.failures[0])
        hog_early_exit = hog_early_exit or hog.poll() is not None
        fixture.worker.close()
        while select.select([fixture.rx_socket], [], [], 0)[0]:
            consume(fixture.rx.receive(fixture.rx_socket))
        metrics = fixture.worker.native_metrics
        hog_out, hog_err = hog.communicate(timeout=max(1, args.seconds + 15 - (time.monotonic() - began)))
        hog_report = json.loads(hog_out.strip().splitlines()[-1])
        captured_span = (last_capture - first_capture) / 1e9 if received else 0
        success = (not fixture.failures and not fixture.worker.error and not hog_early_exit
                   and hog.returncode == 0 and hog_report['threads'] >= cpus
                   and hog_report['minimum_worker_iterations'] > 0 and hog_report['cpu_seconds'] > 0
                   and hog_report['seconds'] >= args.seconds
                   and captured_span >= args.seconds
                   and received >= args.seconds * 100 + 1 and missing == 0
                   and metrics['sent'] == received and metrics['dropped'] == 0
                   and metrics['late_frames'] == 0 and metrics['realtime']
                   and metrics['qos'] == 0 and metrics['max_capture_to_send_ns'] <= 20_000_000
                   and metrics['max_inter_send_ns'] <= 20_000_000)
        return dict(status='ok' if success else 'failed', seconds=args.seconds, cpu_count=cpus,
                    received=received, missing=missing, captured_span_seconds=captured_span,
                    native=metrics, hog=hog_report, hog_early_exit=hog_early_exit,
                    host_load_before=load_before, host_load_after=list(os.getloadavg()),
                    epochs=fixture.tx.epoch, error=fixture.worker.error,
                    note='Native timestamps include first-frame latency; no warm-up frames excluded.')
    except Exception as error:
        return dict(status='failed', seconds=args.seconds, cpu_count=cpus,
                    error=type(error).__name__ + ': ' + str(error),
                    native=getattr(getattr(fixture, 'worker', None), 'native_metrics', None),
                    host_load_before=load_before, host_load_after=list(os.getloadavg()),
                    hog_exit=hog.poll())
    finally:
        if fixture is not None:
            fixture.close()
        # The owned hog exits by its own deadline. No PID signal or shared-process control.
        if hog.poll() is None:
            hog.wait(timeout=args.seconds + 15)
        for pipe in (hog.stdout, hog.stderr):
            pipe.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--helper', required=True)
    parser.add_argument('--hog', required=True)
    parser.add_argument('--seconds', type=int, choices=(60,), default=60)
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    try:
        result = run(args)
    except Exception as error:
        result = dict(status='failed', seconds=args.seconds,
                      error=type(error).__name__ + ': ' + str(error))
    args.receipt.write_text(json.dumps(result, sort_keys=True, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, sort_keys=True))
    return 0 if result['status'] == 'ok' else 1


if __name__ == '__main__':
    raise SystemExit(main())
