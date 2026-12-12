"""Timestamp encrypted loopback input through the real receiver, with fake OS edges.

Synthetic hand samples and transport holds are explicit. No native input, display
or compositor is used. Draw observations are a scheduled 120 Hz model, not a
measurement of the operating system's cursor presentation.
"""

import bisect
import json
import math
from pathlib import Path
import platform
import queue
import statistics
import sys
import threading
import time

from core import protocol
from core.return_edge import Rect
from core.tests.responder_harness import B, FakeDesktop, Initiator, Machine, entry, wait_for


def distribution(values):
    ordered = sorted(values)
    if not ordered:
        raise RuntimeError('No observations')
    return dict(count=len(ordered), p50=statistics.median(ordered),
                p95=ordered[math.ceil(len(ordered) * .95) - 1], maximum=ordered[-1])


def first_reach(points, since, target):
    """Credit a predicted position already held at capture/decode, not its next tick."""
    index = bisect.bisect_right([at for at, _x in points], since) - 1
    if index >= 0 and points[index][1] >= target:
        return since
    return next((at for at, x in points[index + 1:] if x >= target), None)


def measure(*, held, concealment, hz=240, duration=1.5, draw_hz=120, injector_ms=1):
    desktop = FakeDesktop([Rect(-100000, -100000, 200000, 200000)], cursor=(0, 0))
    machine = Machine([entry(B, 'Synthetic hand')], desktop=desktop)
    server = machine.responder
    server.cursor_concealment = lambda: concealment
    samples, placements, ticks, draws, deadlines = [], [], [], [], []
    wire = queue.Queue()
    failures = []
    finished = threading.Event()
    dispatch_sample = threading.local()
    started = time.monotonic()
    clock = lambda: (time.monotonic() - started) * 1000
    original_move = machine.injector.inject_mouse_move

    def inject(dx, dy):
        record = getattr(dispatch_sample, 'record', None)
        begin = clock()
        if injector_ms:
            time.sleep(injector_ms / 1000)
        original_move(dx, dy)
        desktop.cursor = desktop.cursor[0] + dx, desktop.cursor[1] + dy
        if record is not None:
            record['inject_begin_ms'] = begin
            record['inject_end_ms'] = clock()

    machine.injector.inject_mouse_move = inject
    dispatch, tick = server._dispatch, server._cursor_tick

    def measured_dispatch(inbound, message):
        read = protocol.read_input(message)
        record = samples[read['seq'] - 1] if read and read['type'] == protocol.MSG_MOUSEMOVE else None
        dispatch_sample.record = record
        if record is not None:
            record['dispatch_ms'] = clock()
            record['coalesced_samples'] = len(read.get('samples', [(read['dx'], read['dy'])]))
        dispatch(inbound, message)
        if record is not None:
            record['placement_ms'] = clock()
            record['position'] = desktop.cursor
            placements.append((record['placement_ms'], desktop.cursor[0]))
        dispatch_sample.record = None

    def measured_tick(inbound):
        due = inbound.cursor_motion.next_at
        began = clock()
        tick(inbound)
        at = clock()
        ticks.append(at)
        if due is not None:
            deadlines.append(max(0, began - (due - started) * 1000))
        placements.append((at, desktop.cursor[0]))

    server._dispatch, server._cursor_tick = measured_dispatch, measured_tick
    machine.start()
    driver = Initiator(machine)
    sender = observer = None
    try:
        driver.handshake()
        route = driver.take()
        if driver.answer(route)[0] != protocol.MSG_ACCEPT:
            raise RuntimeError('Synthetic owner not admitted')
        inbound = server._links[B]
        open_raw = inbound.session.open_raw

        def decoded(body):
            receive = clock()
            plain = open_raw(body)
            decode = clock()
            message = protocol.parse_message(plain)
            parsed = clock()
            if message.get('type') == protocol.MSG_MOUSEMOVE:
                record = samples[message['data']['seq'] - 1]
                record.update(frame_received_ms=receive, decrypted_ms=decode, decoded_ms=parsed)
            return plain

        inbound.session.open_raw = decoded
        started = time.monotonic() + .02

        def send():
            try:
                while True:
                    item = wire.get()
                    if item is None:
                        return
                    record, frame, due = item
                    wait = due - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    record['socket_send_ms'] = clock()
                    driver.sock.sendall(frame)
                    record['socket_sent_ms'] = clock()
            except BaseException as error:
                failures.append(repr(error))

        def observe():
            index = 0
            while not finished.is_set():
                time.sleep(max(0, started + index / draw_hz - time.monotonic()))
                # The serving thread's lock prevents sampling its temporary native
                # move before concealment has repaid or restored the visual offset.
                with server._lock:
                    draws.append((clock(), desktop.cursor[0]))
                index += 1

        sender = threading.Thread(target=send, name='Synthetic-wire')
        observer = threading.Thread(target=observe, name='Synthetic-display')
        sender.start()
        observer.start()
        for index in range(round(duration * hz)):
            time.sleep(max(0, started + index / hz - time.monotonic()))
            captured = time.monotonic()
            record = dict(seq=index + 1, capture_ms=clock(), hand_x=(index + 1) * 8)
            samples.append(record)
            with driver.session.send_lock:
                frame = driver.session.seal(protocol.mousemove_msg(8, 0, seq=index + 1))
            record['encoded_ms'] = clock()
            age = captured - started
            cycle = math.floor(age / .3) * .3
            hold_end = cycle + .24
            delayed = held and cycle + .14 <= age < hold_end and hold_end < duration
            record['held'] = delayed
            due = started + hold_end if delayed else captured
            wire.put((record, frame, due))
        wire.put(None)
        sender.join(3)
        if sender.is_alive() or failures:
            raise RuntimeError(f'Synthetic sender failed: {failures}')
        if driver.acked(len(samples), timeout=3) is None:
            raise RuntimeError('Receiver did not drain to newest hand sample')
        if not wait_for(lambda: inbound.cursor_motion.next_at is None, .5):
            raise RuntimeError('Prediction did not stop waking')
        finished.set()
        observer.join(1)
        if observer.is_alive():
            raise RuntimeError('Synthetic observer did not end')
        if desktop.cursor != (len(samples) * 8, 0):
            raise RuntimeError(f'Final position lost travel: {desktop.cursor}')
    finally:
        finished.set()
        wire.put(None)
        if sender is not None:
            sender.join(3)
        if observer is not None:
            observer.join(1)
        driver.close()
        machine.stop()

    captures = [s['capture_ms'] for s in samples]
    points = sorted(placements)
    latencies = []
    recovery = []
    received_lag = []
    for record in samples:
        reached = first_reach(points, record['capture_ms'], record['hand_x'])
        if reached is None:
            raise RuntimeError(f'No placement for hand sample {record["seq"]}')
        lag = reached - record['capture_ms']
        latencies.append(lag)
        delivered = record['decoded_ms']
        placed_after_delivery = first_reach(points, delivered, record['hand_x'])
        if placed_after_delivery is None:
            raise RuntimeError('Delivered position never reached')
        received_lag.append(placed_after_delivery - delivered)
        if record['held']:
            recovery.append(lag)
    trails, leads, recovered_trails = [], [], []
    for at, x in draws:
        if not 0 <= at <= duration * 1000:
            continue
        index = bisect.bisect_right(captures, at) - 1
        hand = samples[index]['hand_x'] if index >= 0 else 0
        trails.append(max(0, hand - x))
        leads.append(max(0, x - hand))
        if held and .24 <= (at / 1000) % .3 <= .28:
            recovered_trails.append(max(0, hand - x))
    stages = {}
    for name, first, last in [('encode_ms', 'capture_ms', 'encoded_ms'),
                              ('synthetic_transport_hold_ms', 'encoded_ms', 'socket_send_ms'),
                              ('loopback_network_ms', 'socket_send_ms', 'frame_received_ms'),
                              ('decrypt_parse_ms', 'frame_received_ms', 'decoded_ms'),
                              ('receiver_queue_ms', 'decoded_ms', 'dispatch_ms'),
                              ('inject_ms', 'inject_begin_ms', 'inject_end_ms'),
                              ('dispatch_to_placement_ms', 'dispatch_ms', 'placement_ms')]:
        stages[name] = distribution([s[last] - s[first] for s in samples if first in s and last in s])
    return dict(held=held, concealment=concealment, sample_hz=hz, sweep_px_per_second=hz * 8,
                draw_hz=draw_hz, synthetic_injector_ms=injector_ms,
                hand_to_virtual_injection_ms=distribution(latencies),
                decoded_to_virtual_injection_ms=distribution(received_lag),
                after_dispatch_trail_px=distribution([max(0, s['hand_x'] - s['position'][0]) for s in samples if 'position' in s]),
                recovered_draw_trail_px=distribution(recovered_trails) if recovered_trails else None,
                held_sample_lag_ms=distribution(recovery) if recovery else None,
                draw_trail_px=distribution(trails), draw_overshoot_px=distribution(leads),
                receiver_tick_intervals_ms=distribution([b - a for a, b in zip(ticks, ticks[1:])]) if len(ticks) > 1 else None,
                receiver_active_tick_intervals_ms=distribution([b - a for a, b in zip(ticks, ticks[1:]) if b - a < 32]) if any(b - a < 32 for a, b in zip(ticks, ticks[1:])) else None,
                receiver_tick_lateness_ms=distribution(deadlines) if deadlines else None,
                observer_intervals_ms=distribution([b[0] - a[0] for a, b in zip(draws, draws[1:])]),
                stages=stages, samples=samples, placements=points, draws=draws,
                final_position=desktop.cursor, final_timer=None)


def main():
    result = dict(host=platform.node(), platform=platform.platform(), native_input_sent=False,
                  limitation='Real encrypted loopback and receiver; fake injection and 120 Hz draw model. Physical hand, OS injection and compositor latency remain unmeasured.',
                  cases=[measure(held=held, concealment=concealment)
                         for held in (False, True) for concealment in (True, False)])
    Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + '\n')
    for case in result['cases']:
        print(json.dumps({k: v for k, v in case.items() if k not in ('samples', 'placements', 'draws', 'stages')}))


if __name__ == '__main__':
    main()
