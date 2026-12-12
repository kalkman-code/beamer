"""Measure completed offscreen paints and encrypted synthetic crossing acknowledgements.

These are source fixture budgets. They do not measure display scanout, LAN delays,
physical edge detection or operating-system input delivery. Log observations are
reported separately because existing crossing messages carry no route identifier.
"""
import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


def percentile(values, fraction):
    return sorted(values)[math.ceil(len(values) * fraction) - 1]


def finite_samples(values):
    return bool(values) and all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in values)


def frame_result(completed, paint_ms, *, started=None, ended=None):
    if (len(completed) < 2 or len(completed) != len(paint_ms)
            or not finite_samples(completed) or not finite_samples(paint_ms)
            or any(b <= a for a, b in zip(completed, completed[1:]))):
        raise ValueError('Need increasing completed-frame timestamps and one finite paint time per frame')
    started = completed[0] if started is None else started
    ended = completed[-1] if ended is None else ended
    if not finite_samples([started, ended]) or started > completed[0] or ended < completed[-1]:
        raise ValueError('Measurement boundaries must contain every completed paint')
    duration = ended - started
    gaps = [(b - a) * 1000 for a, b in zip(completed, completed[1:])]
    return dict(frames=len(completed), duration_seconds=duration,
                completed_fps=(len(completed) - 1) / duration,
                boundary_stall_ms=max(completed[0] - started, ended - completed[-1]) * 1000,
                gap_p95_ms=percentile(gaps, .95), paint_p99_ms=percentile(paint_ms, .99),
                completed_seconds=completed, paint_ms=paint_ms)


def frame_failures(row):
    failures = []
    for field, threshold, minimum in (('duration_seconds', 10, True), ('frames', 240, True),
                                      ('completed_fps', 25, True), ('gap_p95_ms', 50, False),
                                      ('boundary_stall_ms', 100, False),
                                      ('paint_p99_ms', 1000 / 60, False)):
        value = row.get(field)
        if not finite_samples([value]) or (value < threshold if minimum else value > threshold):
            failures.append(f'{field}: {value}, required {">=" if minimum else "<="} {threshold}')
    return failures


def latency_failures(samples, *, attempted):
    if not finite_samples(samples) or len(samples) != attempted or attempted < 100:
        return ['Need at least 100 finite acknowledgements, with none missing']
    return [f'acknowledgement p{int(q * 100)} exceeds {limit} ms'
            for q, limit in ((.95, 25), (.99, 50)) if percentile(samples, q) > limit]


EVENT = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}).*?crossing '
                   r'(return )?result=(\S+) reason=(\S+)(?: edge=(\S+))?')


def logged_crossings(lines):
    samples = []
    pending = []
    overlapping = False
    counts = dict(pending=0, accepted=0, refused=0, failed=0, returned=0, ambiguous=0, unmatched=0)
    for line in lines:
        match = EVENT.search(line)
        if match is None:
            continue
        stamp, returned, result, reason, edge = match.groups()
        now = datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S,%f')
        if returned:
            counts['returned'] += 1
            pending, overlapping = [], False
            continue
        if result not in ('pending', 'accepted', 'refused', 'failed'):
            continue
        counts[result] += 1
        if result == 'pending':
            if pending:
                overlapping = True
            pending.append((now, edge) if reason == 'take_sent' else None)
            continue
        if result == 'accepted':
            if overlapping:
                counts['ambiguous'] += 1
            elif pending and pending[0] is not None and pending[0][1] == edge and reason == 'acknowledged':
                delta = (now - pending[0][0]).total_seconds() * 1000
                if 0 <= delta <= 1000:
                    samples.append(delta)
                else:
                    counts['unmatched'] += 1
            else:
                counts['unmatched'] += 1
        if pending:
            pending.pop(0)
        if not pending:
            overlapping = False
    return dict(acknowledgement_ms=samples, incomplete=len(pending), **counts)


def loopback_crossings(count):
    from core import protocol
    from core.tests.responder_harness import B, Initiator, Machine, entry
    from unittest.mock import patch
    import socket

    # The responder normally binds all interfaces; the fixture may expose only loopback.
    bind = socket.socket.bind
    def loopback_only(sock, address):
        return bind(sock, ('127.0.0.1', address[1]))

    samples = []
    machine = Machine([entry(B, 'Synthetic driver')])
    link = None
    try:
        with patch.object(socket.socket, 'bind', loopback_only):
            machine.start()
        link = Initiator(machine)
        link.handshake()
        for _ in range(count + 5):
            started = time.perf_counter()
            route = link.take(edge='left', offset=.5)
            answer = link.answer(route)
            elapsed = (time.perf_counter() - started) * 1000
            if answer is None or answer[0] != protocol.MSG_ACCEPT:
                raise RuntimeError('Synthetic crossing was refused or timed out')
            samples.append(elapsed)
            link.let_go()
        return samples[5:]
    finally:
        if link is not None:
            link.close()
        machine.stop()


def qt_frames(seconds, effect):
    from contextlib import ExitStack
    from unittest.mock import patch
    import socket
    import threading
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    import edge_glow
    import effect_previews
    import theme
    from tools.measure_idle_resources import forbidden

    times, durations, errors = [], [], []
    active = False
    class MeasuredPicture(effect_previews.EffectStill):
        def paintEvent(self, event):
            started = time.perf_counter()
            super().paintEvent(event)
            if active:
                if self._still_failed or not self._frame_budget.rate or self.playing_since is None:
                    errors.append('Preview failed or stopped during the frame measurement')
                    return
                times.append(time.perf_counter())
                durations.append((times[-1] - started) * 1000)

    with ExitStack() as guards:
        guards.enter_context(patch.object(socket, 'socket', forbidden))
        guards.enter_context(patch.object(threading.Thread, 'start', forbidden))
        # The fixture specifies motion independently of the user's accessibility preference.
        guards.enter_context(patch.object(effect_previews, 'system_reduced_motion', return_value=False))
        app = QApplication([])
        app.setQuitOnLastWindowClosed(False)
        theme.init_fonts()
        picture = MeasuredPicture(effect, ('#60a5fa', '#a78bfa'))
        picture.resize(320, 160)
        loop = edge_glow.PreviewLoop(picture)
        hover = effect_previews.TileHover(loop, picture)
        picture.show()
        app.processEvents()
        hover.enter(picture)
        settle = QEventLoop()
        QTimer.singleShot(500, settle.quit)
        settle.exec()
        active = True
        started = time.perf_counter()
        measurement = QEventLoop()
        QTimer.singleShot(round(seconds * 1000), measurement.quit)
        measurement.exec()
        ended = time.perf_counter()
        active = False
        hover.stop()
        loop.run(False)
        picture.hide()
        app.processEvents()
        if errors:
            raise RuntimeError(errors[0])
        return frame_result(times, durations, started=started, ended=ended)


def mac_frames(seconds, effect):
    import AppKit
    import Quartz
    from Foundation import NSDate, NSRunLoop
    from core import effects
    import effects_overlay
    from frame_clock import FrameClock

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
    width, height = 320, 160
    context = Quartz.CGBitmapContextCreate(None, width, height, 8, width * 4,
                                          Quartz.CGColorSpaceCreateDeviceRGB(),
                                          Quartz.kCGImageAlphaPremultipliedLast)
    if context is None:
        raise RuntimeError('Could not allocate the isolated Core Graphics surface')
    completed, durations, errors = [], [], []
    active = False
    started = time.perf_counter()

    def paint():
        if not active:
            return
        began = time.perf_counter()
        try:
            elapsed = time.perf_counter() - started
            t = effects.preview_time(effects.still_time(effect, 'edge'), elapsed)
            scene = effects.preview_still_scene(effects.preview_effect(effect), t, 'edge',
                                                 ('#60a5fa', '#a78bfa'), live=True)
            Quartz.CGContextClearRect(context, ((0, 0), (width, height)))
            effects_overlay.draw_scene(Quartz, context, scene, width, height, 'edge', True)
            Quartz.CGContextFlush(context)
        except Exception as exc:
            errors.append(str(exc))
            return
        completed.append(time.perf_counter())
        durations.append((completed[-1] - began) * 1000)

    clock = FrameClock(None, paint, max_rate=30)
    clock.start()
    try:
        active = True
        started = time.perf_counter()
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))
        ended = time.perf_counter()
    finally:
        active = False
        clock.stop()
    if errors:
        raise RuntimeError(errors[0])
    return frame_result(completed, durations, started=started, ended=ended)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=('qt-frames', 'mac-frames', 'loopback', 'logs'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seconds', type=float, default=12)
    parser.add_argument('--count', type=int, default=200)
    parser.add_argument('--effect', default='bubble')
    parser.add_argument('--log', type=Path, action='append', default=[])
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds < 10 or args.count < 100:
        parser.error('Need at least ten seconds and 100 crossings')
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root / ('mac_app' if args.kind == 'mac-frames' else 'win_app')), str(root)]
    if args.kind == 'mac-frames' and sys.platform != 'darwin':
        parser.error('mac-frames requires macOS')
    args.output = args.output.resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = dict(platform=sys.platform, kind=args.kind,
                  source_sha=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip(),
                  source_dirty=bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=root, text=True)),
                  displayed_fps=None,
                  limitation='Offscreen paints and loopback acceptance exclude display scanout, LAN and physical input')
    with tempfile.TemporaryDirectory(prefix='delivery-', dir=args.output.parent) as profile:
        if args.kind in ('qt-frames', 'mac-frames'):
            for key in ('HOME', 'USERPROFILE', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'APPDATA', 'LOCALAPPDATA'):
                os.environ[key] = profile
            os.environ['QT_QPA_PLATFORM'] = 'offscreen'
            if args.kind == 'mac-frames':
                from tools.measure_idle_resources import crash_report_snapshot, crash_report_changes, classify_crash_reports
                before = crash_report_snapshot()
                report['result'] = mac_frames(args.seconds, args.effect)
                changes = crash_report_changes(before, crash_report_snapshot())
                attribution = classify_crash_reports(changes['new_files'], {os.getpid()})
                report['crash_attribution'] = attribution
                if attribution['owned'] or attribution['unknown']:
                    raise RuntimeError(f'Worker or unknown crash reports: {attribution}')
            else:
                report['result'] = qt_frames(args.seconds, args.effect)
            report['effect'] = args.effect
            report['budget_failures'] = frame_failures(report['result'])
        elif args.kind == 'loopback':
            samples = loopback_crossings(args.count)
            report.update(acknowledgement_ms=samples, attempted=args.count,
                          p95_ms=percentile(samples, .95), p99_ms=percentile(samples, .99),
                          budget_failures=latency_failures(samples, attempted=args.count))
        else:
            if not args.log:
                parser.error('logs requires --log paths in chronological order')
            report['result'] = logged_crossings(line for path in args.log for line in path.open())
            report['limitation'] = 'Historical log pairs have no route identifier or binary identity; indicative only'
            report['budget_failures'] = []
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(f'Saved {args.kind}: {args.output}; budget failures: {report["budget_failures"]}')
    if report['budget_failures']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
