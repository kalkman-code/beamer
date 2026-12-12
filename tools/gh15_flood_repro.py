"""GitHub #15 reproduction: a fast mouse on a Windows sender, a receiver that applies moves slowly.

A synthetic hand calls the Windows sender's own `on_motion` at a mouse's report rate. The moves
pass through the sender's real owner, outbound queue and outbound worker, a real `core.link`
connection, encrypted loopback TCP and the real receiver. Only the two operating-system edges are
fake: nothing captures a real mouse, and the receiver's injector sleeps for a set time per native
move instead of moving a pointer. The reporter's pair was a 1000 Hz mouse and a receiver that
applied about 400 moves a second, which is `--hz 1000 --inject-ms 2.5`.

It reports how far behind the hand the receiver's pointer runs, how much input waits at each
stage, and whether any travel was lost. It measures Beamer's own queues on one machine; it does not
measure a real network, a real `SendInput` or a display.
"""

import argparse
import bisect
import json
import math
import os
from pathlib import Path
import platform
import statistics
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "win_app", ROOT / "win_app" / "tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from core import protocol, receiver  # noqa: E402
from core.tests import responder_harness as harness  # noqa: E402
from core.tests.test_link import Side  # noqa: E402
import links_rig  # noqa: E402

B, HERE = harness.B, harness.HERE
STEP = 3


def distribution(values):
    ordered = sorted(values)
    if not ordered:
        return None
    return dict(count=len(ordered), p50=round(statistics.median(ordered), 2),
                p95=round(ordered[math.ceil(len(ordered) * .95) - 1], 2), maximum=round(ordered[-1], 2))


def wait_until(deadline):
    """Sleeps until `deadline` and never spins: a spinning hand would hold the interpreter and
    starve the very threads being measured. A late sample is sent at once, so a rate the sleep
    cannot place exactly arrives in short bursts, as a USB host delivers an 8000 Hz mouse."""
    left = deadline - time.perf_counter()
    if left > 0:
        time.sleep(left)


def measure(*, hz, inject_ms, seconds, motion_path=True, clicks=False, wall=False, drag=False):
    caps = list(harness.CAPS) + (["motion_path"] if motion_path else [])
    # The fake injector never moves the fake pointer, so a pointer placed against the left edge
    # stays there for the whole run: every move takes the receiver's careful near-a-wall path.
    receiver_protocol = receiver.protocol
    if not motion_path:
        # A receiver from before 1.5.10 also left diagonal moves unmerged in its own inbox. The
        # current receiver merges them all, which would hide a sender that floods the link, so
        # the older-receiver case takes that help away as well as the capability.
        receiver.protocol = _NoMoveMerging(receiver_protocol)
    desktop = harness.FakeDesktop(cursor=(1, 540)) if wall else None
    machine = harness.Machine([harness.entry(B, "Sender")], caps=caps, desktop=desktop).start()
    link = worker = None
    rig = links_rig.Rig()
    injections, frames, clicks_seen, gauges = [], [0], [], []
    travelled = [0, 0]
    done = threading.Event()
    try:
        original_move = machine.injector.inject_mouse_move
        original_button = machine.injector.inject_mouse_button

        def slow_move(dx, dy):
            time.sleep(inject_ms / 1000)
            original_move(dx, dy)
            travelled[0] += dx
            travelled[1] += dy
            injections.append((time.perf_counter(), travelled[0]))

        def button(name, down):
            original_button(name, down)
            clicks_seen.append(time.perf_counter())

        machine.injector.inject_mouse_move = slow_move
        machine.injector.inject_mouse_button = button
        dispatch = machine.responder._dispatch

        def counted(inbound, message):
            if message.get("type") == protocol.MSG_MOUSEMOVE:
                frames[0] += 1
            dispatch(inbound, message)

        machine.responder._dispatch = counted

        link = Side(machine).link()
        link.start()
        if not harness.wait_for(link.live, 5):
            raise RuntimeError("The loopback link did not come up")
        link.post(protocol.focus_v6(1, HERE, resistance_px=120, reach=[]))
        if not harness.wait_for(lambda: machine.responder.driven, 5):
            raise RuntimeError("The receiver did not accept the synthetic visit")
        inbound = machine.responder._links[B]

        rig.sender.set_redirecting(True)
        rig.flush()
        rig.links.send_input = lambda peer, message: link.send_input(message)
        def waiting_on_link():
            # Sources before 1.5.12 have no `pending`; the same count is read directly there, so
            # this tool also runs on the versions the report was made against.
            if hasattr(link, "pending"):
                return link.pending()
            with link._lock:
                return len(link._outbox) + len(link._sent_at)

        rig.links.pending = lambda peer: waiting_on_link()
        rig.links.caps = lambda peer: link.caps
        worker = threading.Thread(target=rig.sender._outbound_worker, name="GH15-outbound", daemon=True)
        worker.start()

        def gauge():
            while not done.is_set():
                gauges.append((waiting_on_link(), len(getattr(inbound, "inbox", ())),
                               rig.sender._outbound.qsize()))
                time.sleep(0.001)

        watcher = threading.Thread(target=gauge, name="GH15-gauge", daemon=True)
        watcher.start()

        total = round(seconds * hz)
        captures, click_sent = [], []
        if drag:
            rig.sender.on_button("left", True)
        start = time.perf_counter() + 0.05
        for index in range(total):
            wait_until(start + index / hz)
            # Steady travel right on a slow vertical wave: every report is diagonal, as a real
            # hand's are, and nothing in it is the reversal the shake detector looks for.
            dy = 1 if (index // 250) % 2 == 0 else -1
            captures.append(time.perf_counter())
            rig.sender.on_motion(STEP, dy)
            if clicks and index % hz == hz // 2:
                click_sent.append(time.perf_counter())
                rig.sender.on_button("left", True)
                rig.sender.on_button("left", False)
        hand_end = time.perf_counter()
        if drag:
            rig.sender.on_button("left", False)
        expected = total * STEP
        stayed_up = bool(link.live())
        drained = harness.wait_for(lambda: travelled[0] == expected or not link.live(), 10)
        drained = drained and travelled[0] == expected
        drain_ms = (time.perf_counter() - hand_end) * 1000
        done.set()
        watcher.join(1)

        times = [at for at, _x in injections]
        reached = [x for _at, x in injections]
        lags = []
        for index, captured in enumerate(captures):
            place = bisect.bisect_left(reached, (index + 1) * STEP)
            if place < len(times):
                lags.append(max(0.0, (times[place] - captured) * 1000))
        click_lags = [(seen - sent) * 1000 for sent, seen in zip(click_sent, clicks_seen[::2])]
        return dict(
            hand_hz=hz, receiver_ms_per_native_move=inject_ms, seconds=seconds,
            receiver_understands_paths=motion_path, hand_reports=total,
            hand_hz_achieved=round(total / (hand_end - start)),
            frames_received=frames[0], native_moves=len(injections),
            hand_to_pointer_ms=distribution(lags),
            click_to_click_ms=distribution(click_lags) if clicks else None,
            most_waiting_on_link=max(g[0] for g in gauges),
            most_waiting_in_receiver=max(g[1] for g in gauges),
            most_waiting_in_sender=max(g[2] for g in gauges),
            travel_expected=expected, travel_applied=travelled[0],
            vertical_expected=sum(1 if (i // 250) % 2 == 0 else -1 for i in range(total)),
            vertical_applied=travelled[1],
            caught_up=bool(drained), catch_up_ms_after_hand_stopped=round(drain_ms, 1),
            link_stayed_up=stayed_up and bool(link.live()), sender_gave_up=bool(rig.sender._overflowed or rig.alerts),
        )
    finally:
        done.set()
        rig.sender._stop_event.set()
        with rig.sender._outbound.not_empty:
            rig.sender._outbound.not_empty.notify_all()
        if worker is not None:
            worker.join(2)
        if link is not None:
            link.stop()
        machine.stop()
        receiver.protocol = receiver_protocol


class _NoMoveMerging:
    """`core.protocol` as the receiver sees it, with move merging switched off."""

    def __init__(self, module):
        self._module = module

    def __getattr__(self, name):
        return getattr(self._module, name)

    @staticmethod
    def coalesce_mousemove(previous, current, **_options):
        return None


CASES = (
    dict(name="reporter: 1000 Hz hand, receiver 2.5 ms a move", hz=1000, inject_ms=2.5),
    dict(name="1000 Hz hand with clicks, receiver 2.5 ms a move", hz=1000, inject_ms=2.5, clicks=True),
    dict(name="1000 Hz hand, receiver pointer against a screen edge, 2.5 ms a move", hz=1000,
         inject_ms=2.5, wall=True),
    dict(name="1000 Hz hand dragging, receiver 2.5 ms a move", hz=1000, inject_ms=2.5, drag=True),
    dict(name="1000 Hz hand, receiver 20 ms a move", hz=1000, inject_ms=20),
    dict(name="8000 Hz hand, receiver 2.5 ms a move", hz=8000, inject_ms=2.5),
    dict(name="1000 Hz hand, fast receiver 0.2 ms a move", hz=1000, inject_ms=0.2),
    dict(name="250 Hz hand, receiver 2.5 ms a move", hz=250, inject_ms=2.5),
    dict(name="1000 Hz hand, older receiver without paths, 2.5 ms a move", hz=1000, inject_ms=2.5,
         motion_path=False),
    dict(name="1000 Hz hand, older receiver without paths, 20 ms a move", hz=1000, inject_ms=20,
         motion_path=False),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="write the full result here as JSON")
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--hz", type=int)
    parser.add_argument("--inject-ms", type=float)
    parser.add_argument("--no-paths", action="store_true")
    parser.add_argument("--clicks", action="store_true")
    args = parser.parse_args()
    if args.hz:
        cases = [dict(name="custom", hz=args.hz, inject_ms=args.inject_ms or 2.5,
                      motion_path=not args.no_paths, clicks=args.clicks)]
    else:
        cases = CASES
    results = []
    for case in cases:
        case = dict(case)
        name = case.pop("name")
        try:
            row = dict(case=name, **measure(seconds=args.seconds, **case))
        except Exception as error:  # one failed case must not hide the others
            row = dict(case=name, error=repr(error))
        results.append(row)
        print(json.dumps(row), flush=True)
    record = dict(host=platform.node(), platform=platform.platform(), python=sys.version.split()[0],
                  native_input_sent=False, process=os.getpid(), cases=results)
    if args.output:
        Path(args.output).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return int(any("error" in row for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
