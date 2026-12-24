
import argparse
import bisect
import copy
import heapq
import importlib.util
import itertools
import json
import logging
import math
from pathlib import Path
import random
import sys
import types
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import link as link_module, protocol, receiver as receiver_module, return_edge  # noqa: E402
from core.tests import responder_harness as harness  # noqa: E402

B, HERE = harness.B, harness.HERE
SPEED = 4000
RATES = (125, 500, 1000, 4000)
COSTS = (1, 5, 15, 30, 100)
PLACES = ("open", "edge", "drag", "actions")
LINKS = ("steady", "uneven", "busy")
WIDE = return_edge.Rect(0, 0, 10_000_000, 1080)


def module_from(checkout, name):
    path = Path(checkout) / "core" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"core.other_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Overflowed(Exception):
    pass


class Network:

    def __init__(self, kind, seed):
        rng = random.Random(seed)
        self.pauses = []
        if kind == "uneven":
            at = 0.4
            while at < 120:
                self.pauses.append((at, at + rng.uniform(0.02, 0.15)))
                at += rng.uniform(0.4, 0.9)
        elif kind == "busy":
            at = 0.0
            while at < 120:
                self.pauses.append((at, rng.uniform(0.05, 0.6)))
                at += rng.uniform(0.3, 0.8)
        self.kind = kind
        self.last = 0.0

    def ideal(self, now):
        if self.kind == "busy":
            index = bisect.bisect_right(self.pauses, (now, math.inf)) - 1
            return now + self.pauses[max(0, index)][1]
        for start, end in self.pauses:
            if start <= now < end:
                return end + 0.0035
        return now + 0.0035

    def arrival(self, now):
        self.last = max(self.last, self.ideal(now))
        return self.last


class Desktop(harness.FakeDesktop):
    def move(self, dx, dy):
        screen = self._monitors[0]
        self.cursor = (min(screen.right, max(screen.x, self.cursor[0] + dx)),
                       min(screen.bottom, max(screen.y, self.cursor[1] + dy)))


class Simulation:
    def __init__(self, *, cost=0.0, network="steady", place="open", paths=True, zones=(), cursor=None,
                 monitors=(WIDE,), sender=link_module, receiver=receiver_module, local_motion=None, seed=7):
        self.now = 100.0
        self.cost = cost
        self.events, self.order = [], itertools.count()
        self.outward, self.back = Network(network, seed), Network(network, seed + 1)
        self.sender, self.receiver = sender, receiver
        self.applied, self.calls, self.frames = [], [], 0
        self.busy = False
        self.socket, self.blocked = [], None
        self.ack_at = None
        self.pump_at = None
        self.patches = [mock.patch.object(module, "time", self.clock_module())
                        for module in {sender, receiver, return_edge}]
        self.patches.append(mock.patch.object(harness, "receiver", receiver))
        for patch in self.patches:
            patch.start()
        if cursor is None:
            cursor = (1000, 0) if place == "edge" else (1000, 540)
        self.desktop = Desktop(monitors=monitors, cursor=cursor)
        caps = list(harness.CAPS) + (["motion_path"] if paths else [])
        self.machine = harness.Machine([harness.entry(B, "Sender")], caps=caps, desktop=self.desktop)
        self.responder = self.machine.responder
        self.inbound = receiver._Link(types.SimpleNamespace(shutdown=lambda _how: None),
                                      types.SimpleNamespace(revoke_media=lambda: None),
                                      B, None, "127.0.0.1", "Sender", caps, HERE, caps, True)
        self.responder._links[B] = self.inbound
        self.responder._owner = self.inbound
        self.responder._armed = list(zones)
        self.responder._zones_live = bool(zones)
        if place == "actions":
            local_motion = local_motion or (lambda dx, dy, held: (False, False))
        self.responder.local_motion = local_motion
        for name in ("inject_mouse_move", "inject_mouse_button", "inject_key", "inject_scroll"):
            setattr(self.machine.injector, name, self.native(name))
        self.responder.injector = self.machine.injector

        from core.tests.test_link import Side
        with mock.patch("core.tests.test_link.OutboundLink", sender.OutboundLink):
            side = Side()
            self.link = side.link(clock=lambda: self.now)
        self.link.peer_id = side.peer()["id"]
        self.link._live = True
        self.link._caps = self.link._own_caps = frozenset(caps)
        self.link._last_ack_seq = 0
        self.link._peer_joins_moves = receiver is receiver_module

    def close(self):
        for patch in self.patches:
            patch.stop()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def clock_module(self):
        return types.SimpleNamespace(monotonic=lambda: self.now, perf_counter=lambda: self.now,
                                     time=lambda: self.now, sleep=self.advance)

    def native(self, name):
        def call(*args, **kwargs):
            cost = self.cost(self.now) if callable(self.cost) else self.cost
            self.advance(cost)
            if name == "inject_mouse_move":
                self.desktop.move(*args)
                self.applied.append((self.now, *args))
            self.calls.append((name.removeprefix("inject_"), *args, *(v for v in kwargs.values() if v is not None)))
        return call

    def at(self, when, action):
        heapq.heappush(self.events, (when, next(self.order), action))

    def advance(self, seconds):
        until = self.now + seconds
        while self.events and self.events[0][0] <= until:
            when, _order, action = heapq.heappop(self.events)
            self.now = max(self.now, when)
            action()
        self.now = until

    def run(self, until):
        while self.events and self.events[0][0] <= until:
            when, _order, action = heapq.heappop(self.events)
            self.now = max(self.now, when)
            action()
            self.serve()
        self.now = max(self.now, until)

    def settle(self, limit=60.0):
        until = self.now + limit
        while self.events and self.events[0][0] <= until:
            self.run(self.events[0][0])

    def send(self, message):
        if not self.link.send_input(message):
            raise Overflowed("the sender's queue filled")
        self.pump()

    def pump(self):
        link = self.link
        while link._outbox and link._input_ready():
            if hasattr(link, "_take_input_locked"):
                message = link._take_input_locked()
            else:
                message = link._outbox.popleft()
                link._queued_bytes = max(0, link._queued_bytes - self.sender._weight(message))
            seq = message["data"]["seq"]
            link._queued_at.pop(seq, None)
            link._written_seq = seq
            link._sent_at.append((seq, self.now))
            link._ack_stall_credit[seq] = 0.0
            self.frames += 1
            message = copy.deepcopy(message)
            self.at(self.outward.arrival(self.now), lambda message=message: self.arrive(message))
        wait = getattr(link, "_motion_wait", lambda: None)() if link._outbox else None
        if wait and wait < 0.9 and (self.pump_at is None or self.pump_at <= self.now):
            self.pump_at = self.now + wait + 1e-6
            self.at(self.pump_at, self.pump)

    def arrive(self, message):
        self.socket.append(message)
        self.read()

    def read(self):
        while self.socket and (self.blocked is None or self.blocked[3]):
            message = self.socket.pop(0)
            size = len(protocol.dumps_message(message))
            if message["type"] in (protocol.MSG_MOUSEMOVE, protocol.MSG_SCROLL):
                assert len(self.inbound.inbox) < self.receiver.INBOX_LIMIT, "the reader would block"
                self.inbound.receive(message, size)
            else:
                self.blocked = [message, size, self.now, False]
                self.inbound.inbox.append(self.blocked)
                self.inbound.inbox_bytes += size

    def serve(self):
        if self.busy:
            return
        self.busy = True
        try:
            while self.inbound.inbox:
                item = self.inbound.inbox.popleft()
                self.inbound.inbox_bytes -= item[1]
                self.responder._dispatch(self.inbound, item[0])
                item[3] = True
                self.read()
                self.schedule_ack()
        finally:
            self.busy = False

    def schedule_ack(self):
        if self.inbound.pending_since is None or self.ack_at is not None:
            return
        self.ack_at = max(self.now, self.receiver.ack_due(self.inbound.last_ack_at, self.inbound.pending_since))
        self.at(self.ack_at, self.acknowledge)

    def acknowledge(self):
        link, self.ack_at = self.inbound, None
        ack = dict(seq=link.dealt, held_us=int((self.now - link.dealt_at) * 1e6), locked=False)
        link.acked, link.last_ack_at, link.pending_since = link.dealt, self.now, None

        def received():
            self.link._ack(ack)
            self.pump()
        self.at(self.back.arrival(self.now), received)


def spread(values, share):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(len(ordered) * share) - 1)]


def measure(*, hz, cost_ms, network="steady", place="open", paths=True, seconds=5.0, speed=SPEED, **modules):
    with Simulation(cost=cost_ms / 1000, network=network, place=place, paths=paths, **modules) as sim:
        if place == "drag":
            sim.send({"type": protocol.MSG_MOUSEDOWN, "data": {"button": "left"}})
        start, step, total = sim.now + 1.0, speed // hz, round(seconds * hz)
        captures = [start + index / hz for index in range(total)]
        for index, when in enumerate(captures):
            dy = 1 if index % 2 else -1
            sim.at(when, lambda dy=dy: sim.send(protocol.mousemove_msg(step, dy)))
        sim.settle()
        ideal = Network(network, 7)
        ends, reached = [], list(itertools.accumulate(dx for _at, dx, _dy in sim.applied))
        if reached[-1] != total * step or sim.link._outbox or sim.inbound.inbox:
            raise AssertionError("travel was lost")
        lags, behind = [], []
        for index, when in enumerate(captures):
            done = sim.applied[bisect.bisect_left(reached, (index + 1) * step)][0]
            lags.append((done - when) * 1000)
            behind.append((done - ideal.arrival(when)) * 1000)
        gap = 0
        for (when, dx, _dy), after in zip(sim.applied, reached):
            hand = bisect.bisect_right(captures, when) * step
            gap = max(gap, hand - (after - dx))
        ends = sim.applied[-1][0] - captures[-1]
        return dict(hz=hz, cost_ms=cost_ms, link=network, place=place, paths=paths,
                    worst_ms=round(max(lags)), p95_ms=round(spread(lags, .95)), median_ms=round(spread(lags, .5), 1),
                    past_link_ms=round(max(behind)), past_link_p95_ms=round(spread(behind, .95)),
                    distance_px=gap, catch_up_ms=round(ends * 1000),
                    native_moves=len(sim.applied), frames=sim.frames)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sender", help="checkout whose sender side is used")
    parser.add_argument("--receiver", help="checkout whose receiver side is used")
    parser.add_argument("--output")
    parser.add_argument("--hz", type=int, nargs="*", default=RATES)
    parser.add_argument("--cost-ms", type=float, nargs="*", default=COSTS)
    parser.add_argument("--links", nargs="*", default=LINKS)
    parser.add_argument("--places", nargs="*", default=PLACES)
    parser.add_argument("--no-paths", action="store_true")
    parser.add_argument("--seconds", type=float, default=5.0)
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    modules = {}
    if args.sender:
        modules["sender"] = module_from(args.sender, "link")
    if args.receiver:
        modules["receiver"] = module_from(args.receiver, "receiver")
    rows = []
    for network, place, cost, hz in itertools.product(args.links, args.places, args.cost_ms, args.hz):
        try:
            row = measure(hz=hz, cost_ms=cost, network=network, place=place, paths=not args.no_paths,
                          seconds=args.seconds, **modules)
        except Overflowed:
            row = dict(hz=hz, cost_ms=cost, link=network, place=place, paths=not args.no_paths,
                       **dict.fromkeys(("worst_ms", "p95_ms", "median_ms", "past_link_ms", "past_link_p95_ms",
                                        "distance_px", "catch_up_ms"), "queue full"))
        rows.append(row)
        print(json.dumps(row), flush=True)
    if args.output:
        Path(args.output).write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
