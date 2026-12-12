"""Live two-machine cursor timing: real OS capture, encrypted link, receiver and OS injection.

`receive` runs the real LinkResponder with this OS's own injector and desktop, and samples the
OS cursor and the display refresh. `send` posts a synthetic hand into this OS's input stream,
reads it back through the capture hook Beamer uses (CGEventTap or WH_MOUSE_LL), and sends it
through the real Owner and OutboundLink. `analyse` merges both files after a UDP clock exchange.

Not measured: photons. Render is the wait from the OS cursor change to the next refresh
(DWM's vblank on Windows; a refresh-rate grid of unknown phase on the Mac). Motion stays near
the centre of one monitor so no installed Beamer crossing edge is reached.
"""

import argparse
import base64
import bisect
import ctypes
import json
import math
import os
from pathlib import Path
import platform
import secrets
import socket
import statistics
import struct
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
MAGIC = 0x5E1A0000
CLOCK = time.monotonic


def isolate(home):
    for key, suffix in (("HOME", "home"), ("USERPROFILE", "home"), ("APPDATA", "roaming"),
                        ("LOCALAPPDATA", "local"), ("TEMP", "temp"), ("TMP", "temp")):
        path = Path(home) / suffix
        path.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(path)
    sys.path[:0] = [str(ROOT), str(ROOT / ("mac_app" if sys.platform == "darwin" else "win_app"))]


# Native edges ------------------------------------------------------------------------------

class MacNative:
    def __init__(self):
        import Quartz
        import desktop_mac
        import input_injector_mac
        self.q = Quartz
        self.desktop, self.injector = desktop_mac, input_injector_mac
        mode = Quartz.CGDisplayCopyDisplayMode(Quartz.CGMainDisplayID())
        self.refresh_hz = (Quartz.CGDisplayModeGetRefreshRate(mode) if mode else 0) or 60.0

    def cursor(self):
        point = self.q.CGEventGetLocation(self.q.CGEventCreate(None))
        return point.x, point.y

    def warp(self, x, y):
        self.q.CGWarpMouseCursorPosition((x, y))
        self.q.CGAssociateMouseAndMouseCursorPosition(True)

    def vblank(self):
        return None, 1 / self.refresh_hz

    def settings(self):
        return {"refresh_hz": self.refresh_hz, "vblank_phase": "unknown"}


class _DwmTiming(ctypes.Structure):
    _pack_ = 1
    _fields_ = ([("cbSize", ctypes.c_uint32), ("rateRefreshNum", ctypes.c_uint32),
                 ("rateRefreshDen", ctypes.c_uint32), ("qpcRefreshPeriod", ctypes.c_uint64),
                 ("rateComposeNum", ctypes.c_uint32), ("rateComposeDen", ctypes.c_uint32),
                 ("qpcVBlank", ctypes.c_uint64), ("cRefresh", ctypes.c_uint64),
                 ("cDXRefresh", ctypes.c_uint32), ("qpcCompose", ctypes.c_uint64),
                 ("cFrame", ctypes.c_uint64), ("cDXPresent", ctypes.c_uint32),
                 ("cRefreshFrame", ctypes.c_uint64), ("cFrameSubmitted", ctypes.c_uint64),
                 ("cDXPresentSubmitted", ctypes.c_uint32), ("cFrameConfirmed", ctypes.c_uint64),
                 ("cDXPresentConfirmed", ctypes.c_uint32), ("cRefreshConfirmed", ctypes.c_uint64),
                 ("cDXRefreshConfirmed", ctypes.c_uint32), ("cFramesLate", ctypes.c_uint64),
                 ("cFramesOutstanding", ctypes.c_uint32)]
                + [(name, ctypes.c_uint64) for name in (
                    "cFrameDisplayed", "qpcFrameDisplayed", "cRefreshFrameDisplayed", "cFrameComplete",
                    "qpcFrameComplete", "cFramePending", "qpcFramePending", "cFramesDisplayed",
                    "cFramesComplete", "cFramesPending", "cFramesAvailable", "cFramesDropped",
                    "cFramesMissed", "cRefreshNextDisplayed", "cRefreshNextPresented",
                    "cRefreshesDisplayed", "cRefreshesPresented", "cRefreshStarted",
                    "cPixelsReceived", "cPixelsDrawn", "cBuffersEmpty")])


class WinNative:
    def __init__(self):
        from ctypes import wintypes
        import desktop_win
        import input_injector
        self.desktop, self.injector = desktop_win, input_injector
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.dwm = ctypes.WinDLL("dwmapi")
        self.point = wintypes.POINT()
        frequency = ctypes.c_int64()
        ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(frequency))
        self.qpf = frequency.value

    def cursor(self):
        self.user32.GetCursorPos(ctypes.byref(self.point))
        return float(self.point.x), float(self.point.y)

    def warp(self, x, y):
        self.user32.SetCursorPos(int(x), int(y))

    def vblank(self):
        info = _DwmTiming()
        info.cbSize = ctypes.sizeof(info)
        if self.dwm.DwmGetCompositionTimingInfo(None, ctypes.byref(info)) != 0 or not info.qpcRefreshPeriod:
            return None, 1 / 60
        # time.monotonic is QueryPerformanceCounter on CPython 3.13+, checked in settings().
        return info.qpcVBlank / self.qpf, info.qpcRefreshPeriod / self.qpf

    def settings(self):
        values = (ctypes.c_int * 3)()
        self.user32.SystemParametersInfoW(3, 0, values, 0)
        speed = ctypes.c_int()
        self.user32.SystemParametersInfoW(0x70, 0, ctypes.byref(speed), 0)
        last, period = self.vblank()
        return {"mouse_acceleration": list(values), "mouse_speed": speed.value,
                "refresh_hz": 1 / period, "vblank_phase": "dwm" if last else "unknown",
                "monotonic": time.get_clock_info("monotonic").implementation}


def native():
    return MacNative() if sys.platform == "darwin" else WinNative()


# Capture hooks for the sender ----------------------------------------------------------------

class MacCapture:
    def __init__(self, seen):
        import Quartz
        self.q, self.seen, self.loop = Quartz, seen, None
        self.source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
        ready = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(ready,), daemon=True)
        self.thread.start()
        if not ready.wait(3) or self.loop is None:
            raise RuntimeError("CGEventTapCreate failed")

    def _run(self, ready):
        q = self.q

        def callback(_proxy, kind, event, _ref):
            mark = q.CGEventGetIntegerValueField(event, q.kCGEventSourceUserData)
            if kind == q.kCGEventMouseMoved and mark & 0xFFFF0000 == MAGIC:
                self.seen(mark & 0xFFFF, CLOCK())
            return event

        # Beamer's own tap is a session tap (mac_app/bridge.py); listen-only keeps the local cursor.
        tap = q.CGEventTapCreate(q.kCGSessionEventTap, q.kCGHeadInsertEventTap,
                                 q.kCGEventTapOptionListenOnly, q.CGEventMaskBit(q.kCGEventMouseMoved),
                                 callback, None)
        if tap is None:
            ready.set()
            return
        source = q.CFMachPortCreateRunLoopSource(None, tap, 0)
        self.loop = q.CFRunLoopGetCurrent()
        q.CFRunLoopAddSource(self.loop, source, q.kCFRunLoopCommonModes)
        q.CGEventTapEnable(tap, True)
        self._keep = (callback, tap, source)
        ready.set()
        q.CFRunLoopRun()

    def post(self, index, x, y, dx, dy):
        q = self.q
        event = q.CGEventCreateMouseEvent(self.source, q.kCGEventMouseMoved, (x, y), 0)
        q.CGEventSetIntegerValueField(event, q.kCGMouseEventDeltaX, dx)
        q.CGEventSetIntegerValueField(event, q.kCGMouseEventDeltaY, dy)
        q.CGEventSetIntegerValueField(event, q.kCGEventSourceUserData, MAGIC | index)
        q.CGEventPost(q.kCGHIDEventTap, event)

    def stop(self):
        self.q.CFRunLoopStop(self.loop)


class WinCapture:
    def __init__(self, seen):
        from ctypes import wintypes
        self.w, self.seen = wintypes, seen
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        self.user32.CallNextHookEx.restype = ctypes.c_ssize_t
        self.user32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
        self.user32.SetWindowsHookExW.restype = ctypes.c_void_p
        self.user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        kernel.GetModuleHandleW.restype = ctypes.c_void_p

        class Hook(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long), ("mouseData", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

        class MouseInput(ctypes.Structure):
            _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

        class Input(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("mi", MouseInput)]

        self.Hook, self.MouseInput, self.Input = Hook, MouseInput, Input
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        def callback(code, wparam, lparam):
            if code == 0 and wparam == 0x0200:
                info = ctypes.cast(lparam, ctypes.POINTER(Hook)).contents
                if info.extra & 0xFFFF0000 == MAGIC:
                    self.seen(info.extra & 0xFFFF, CLOCK())
            return self.user32.CallNextHookEx(None, code, wparam, lparam)

        self.proc = proc_type(callback)
        ready = threading.Event()
        self.thread_id = None

        def run():
            self.thread_id = kernel.GetCurrentThreadId()
            self.hook = self.user32.SetWindowsHookExW(14, ctypes.cast(self.proc, ctypes.c_void_p),
                                                      kernel.GetModuleHandleW(None), 0)
            ready.set()
            message = wintypes.MSG()
            while self.user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                pass
            self.user32.UnhookWindowsHookEx(self.hook)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        if not ready.wait(3) or not self.hook:
            raise RuntimeError("SetWindowsHookExW failed")

    def post(self, index, _x, _y, dx, dy):
        item = self.Input(type=0, mi=self.MouseInput(dx=dx, dy=dy, mouseData=0, dwFlags=0x0001,
                                                       time=0, extra=MAGIC | index))
        self.user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(item))

    def stop(self):
        self.user32.PostThreadMessageW(self.thread_id, 0x0012, 0, 0)


# Clock exchange ------------------------------------------------------------------------------

def clock_server(port, stop):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", port))
    sock.settimeout(.2)
    while not stop.is_set():
        try:
            data, address = sock.recvfrom(64)
        except socket.timeout:
            continue
        sock.sendto(data[:8] + struct.pack("!d", CLOCK()), address)
    sock.close()


def clock_probe(host, port, count=300):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(.25)
    rows = []
    for _ in range(count):
        sent = CLOCK()
        sock.sendto(struct.pack("!d", sent), (host, port))
        try:
            data, _address = sock.recvfrom(64)
        except socket.timeout:
            continue
        back = CLOCK()
        echoed, remote = struct.unpack("!dd", data[:16])
        if echoed == sent:
            rows.append((sent, remote, back))
        time.sleep(.004)
    sock.close()
    return rows


# Receive -------------------------------------------------------------------------------------

def receive(args):
    isolate(args.home)
    from core import receiver
    from core.tests.responder_harness import B, HERE, Machine, entry
    caps = ["clipboard", "text", "ping_rtt", "motion_path"]
    edges = native()
    machine = Machine([entry(B, "Live probe", token=args.token, host=args.peer)],
                      desktop=edges.desktop, own=HERE, caps=caps)
    server = machine.responder
    server._injector = edges.injector
    server.cursor_concealment = lambda: args.concealment == "on"
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("0.0.0.0", args.port))
    server._prebound_listener = listener
    rect = edges.desktop.monitors()[0]
    centre = (rect.x + rect.width / 2, rect.y + rect.height / 2)
    limit = (rect.width / 2 - 120, rect.height / 2 - 120)
    edges.warp(*centre)
    arrivals, dispatches, injects, samples, vblanks = [], [], [], [], []
    state = {"seq": 0, "in_dispatch": False, "aborted": None}

    original_receive = receiver._Link.receive

    def timed_receive(link, message, size):
        if message.get("type") == "mousemove":
            data = message["data"]
            arrivals.append((CLOCK(), data.get("seq"), data.get("dx"), data.get("dy")))
        return original_receive(link, message, size)

    receiver._Link.receive = timed_receive
    original_dispatch = server._dispatch

    def timed_dispatch(link, message):
        if message.get("type") != "mousemove":
            return original_dispatch(link, message)
        begin = CLOCK()
        state["seq"] = message["data"].get("seq") or state["seq"]
        state["in_dispatch"] = True
        try:
            return original_dispatch(link, message)
        finally:
            state["in_dispatch"] = False
            dispatches.append((begin, CLOCK(), state["seq"]))

    server._dispatch = timed_dispatch
    move = edges.injector.inject_mouse_move

    def timed_move(dx, dy):
        x, y = edges.cursor()
        if abs(x + dx - centre[0]) > limit[0] or abs(y + dy - centre[1]) > limit[1]:
            # Never let probe motion reach an installed Beamer's crossing edge.
            state["aborted"] = state["aborted"] or f"cursor reached {x + dx:.0f},{y + dy:.0f}"
            return
        begin = CLOCK()
        move(dx, dy)
        injects.append((begin, CLOCK(), dx, dy, state["seq"], state["in_dispatch"]))

    edges.injector.inject_mouse_move = timed_move
    placements = []
    place = edges.desktop.set_cursor_position

    def counted_place(x, y):
        placements.append((CLOCK(), x, y))
        return place(x, y)

    # Concealment's own placements, so a run shows whether the lead engaged at all.
    edges.desktop.set_cursor_position = counted_place
    stop = threading.Event()

    def sample():
        last = None
        next_vblank = 0
        while not stop.is_set():
            now = CLOCK()
            point = edges.cursor()
            if point != last:
                samples.append((now, point[0], point[1]))
                last = point
            if now >= next_vblank:
                vblanks.append((now,) + edges.vblank())
                next_vblank = now + .25
            time.sleep(.0003)

    threads = [threading.Thread(target=sample, daemon=True),
               threading.Thread(target=clock_server, args=(args.port + 1, stop), daemon=True)]
    for thread in threads:
        thread.start()
    machine.start()
    print(json.dumps({"listening": args.port, "settings": edges.settings()}), flush=True)
    deadline = CLOCK() + args.seconds
    while CLOCK() < deadline and not Path(args.out + ".stop").exists():
        time.sleep(.1)
    stop.set()
    machine.stop()
    result = dict(role="receive", host=platform.node(), platform=sys.platform, concealment=args.concealment,
                  settings=edges.settings(), monitor=[rect.x, rect.y, rect.width, rect.height],
                  aborted=state["aborted"], arrivals=arrivals, dispatches=dispatches, injects=injects, placements=placements,
                  samples=samples, vblanks=vblanks)
    Path(args.out).write_text(json.dumps(result))
    print(json.dumps({"written": args.out, "arrivals": len(arrivals), "injects": len(injects),
                      "placements": len(placements),
                      "aborted": state["aborted"]}), flush=True)


# Send ----------------------------------------------------------------------------------------

def hand(rate, seconds):
    """Strokes +d, -d, -d, +d per peak speed, so travel stays centred: (time offset, dx)."""
    peaks, stroke, rest = (800, 1600, 2400), .3, .2
    events, carry, at, index = [], 0.0, 0.0, 0
    step = 1 / rate
    while at < seconds:
        peak = peaks[(index // 4) % len(peaks)]
        direction = (1, -1, -1, 1)[index % 4]
        t = 0.0
        while t < stroke:
            speed = peak * math.sin(math.pi * t / stroke) ** 2
            carry += direction * speed * step
            dx = int(carry)
            carry -= dx
            events.append((at + t, dx))
            t += step
        for _ in range(int(rest * rate)):
            t += step
            events.append((at + t, 0))
        at += stroke + rest
        index += 1
    return events


def send(args):
    isolate(args.home)
    from core import owner, protocol, receiver
    from core.link import OutboundLink
    from core.tests.responder_harness import B, HERE, Settings, entry
    caps = ["clipboard", "text", "ping_rtt", "motion_path"]
    settings = Settings([entry(HERE, "Live receiver", token=args.token, host=args.host, port=args.port,
                               platform="windows")], own=B)
    book = receiver.PeerBook(settings.load, settings.save)
    peer = protocol.id_text(HERE)
    own = owner.Owner(protocol.id_text(B), time.monotonic)
    lock = threading.RLock()
    accepted = threading.Event()
    identity = lambda: {"id": B, "name": "Live sender", "platform": sys.platform, "app": "probe",
                        "caps": caps, "port": 0}
    link = None
    handoffs = []

    def carry(actions):
        for action in actions:
            if isinstance(action, owner.Send):
                kind = action.message["type"]
                if kind in protocol.INPUT_TYPES:
                    link.send_input(action.message)
                else:
                    link.post(action.message)

    def connected(_link, fields):
        with lock:
            carry(own.link_up(peer, fields["accepts"]))

    def message(_link, message):
        kind, data = message.get("type"), message.get("data", {})
        method = {protocol.MSG_ACCEPT: own.accept, protocol.MSG_REFUSE: own.refuse}.get(kind)
        if method:
            with lock:
                carry(method(peer, data))
            accepted.set()

    link = OutboundLink(args.token, book, identity, up=connected, message=message)
    link.start()
    deadline = CLOCK() + 10
    while not link.live() and CLOCK() < deadline:
        time.sleep(.01)
    if not link.live():
        raise SystemExit("link did not come up")
    with lock:
        carry(own.go(peer))
    if not accepted.wait(5) or own.on != peer:
        raise SystemExit(f"receiver did not accept: on={own.on!r}")
    before = clock_probe(args.host, args.port + 1)

    events = hand(args.rate, args.seconds)
    posts, captures = [None] * len(events), [None] * len(events)
    queue_lock = threading.Condition()
    outbound = []

    def seen(index, at):
        captures[index] = at
        with queue_lock:
            dx = events[index][1]
            if outbound:
                outbound[-1][0] += dx
                outbound[-1][1] = index
            else:
                outbound.append([dx, index])
            queue_lock.notify()

    if args.no_capture:
        # Windows drops a medium-integrity SendInput while an elevated window has the foreground
# The hand then enters at the outbound queue, capture unmeasured.
        capture = None
    else:
        capture = (MacCapture if sys.platform == "darwin" else WinCapture)(seen)
    stop = threading.Event()
    paced = sys.platform != "darwin"

    def worker():
        next_motion = 0.0
        while True:
            with queue_lock:
                while not outbound and not stop.is_set():
                    queue_lock.wait(.05)
                if not outbound:
                    return
            if paced:
                # win_app/sender.py: MOTION_INTERVAL_SECONDS 2 ms once PACE_BACKLOG 4 are pending.
                delay = next_motion - CLOCK()
                if delay > 0 and link.pending() >= 4:
                    time.sleep(delay)
            with queue_lock:
                dx, last = outbound.pop(0)
                while outbound:
                    more, last = outbound.pop(0)
                    dx += more
            with lock:
                carry(own.input(protocol.mousemove_msg(dx, 0)))
            handoffs.append((CLOCK(), link.last_sent_seq, last, dx))
            next_motion = CLOCK() + .002

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    x = y = 0.0
    if capture is not None:
        edges = native()
        rect = edges.desktop.monitors()[0]
        x, y = rect.x + rect.width / 2, rect.y + rect.height / 2
        edges.warp(x, y)
    start = CLOCK() + .3
    for index, (offset, dx) in enumerate(events):
        due = start + offset
        while True:
            left = due - CLOCK()
            if left <= 0:
                break
            time.sleep(left - .001 if left > .002 else 0)
        posts[index] = CLOCK()
        if dx:
            # A mouse reports no zero move; rest time stays on the hand's timeline only.
            x += dx
            if capture is None:
                seen(index, posts[index])
            else:
                capture.post(index, x, y, dx, 0)
    time.sleep(.8)
    stop.set()
    thread.join(2)
    if capture is not None:
        capture.stop()
    after = clock_probe(args.host, args.port + 1)
    with lock:
        carry(own.go(None))
    time.sleep(.2)
    link.stop()
    result = dict(role="send", host=platform.node(), platform=sys.platform, rate=args.rate,
                  capture="skipped" if capture is None else "os",
                  events=[(posts[i], captures[i], dx) for i, (_t, dx) in enumerate(events)],
                  handoffs=handoffs, clock_before=before, clock_after=after)
    Path(args.out).write_text(json.dumps(result))
    print(json.dumps({"written": args.out, "events": len(events), "captured": sum(c is not None for c in captures),
                      "handoffs": len(handoffs)}), flush=True)


# Analyse -------------------------------------------------------------------------------------

def dist(values):
    ordered = sorted(v for v in values if v is not None)
    if not ordered:
        return None
    pick = lambda q: ordered[min(len(ordered) - 1, math.ceil(len(ordered) * q) - 1)]
    return dict(count=len(ordered), p50=round(statistics.median(ordered), 3), p95=round(pick(.95), 3),
                p99=round(pick(.99), 3), maximum=round(ordered[-1], 3))


def offset_of(rows):
    """Receiver clock minus sender clock from the tightest tenth of round trips."""
    best = sorted(rows, key=lambda r: r[2] - r[0])[:max(3, len(rows) // 10)]
    return (statistics.median(r[1] - (r[0] + r[2]) / 2 for r in best),
            statistics.median(r[2] - r[0] for r in best) / 2)


def analyse(sender_path, receiver_path):
    s = json.loads(Path(sender_path).read_text())
    r = json.loads(Path(receiver_path).read_text())
    (o1, e1), (o2, e2) = offset_of(s["clock_before"]), offset_of(s["clock_after"])
    t1, t2 = s["clock_before"][0][0], s["clock_after"][0][0]
    to_recv = lambda t: t + o1 + (o2 - o1) * (t - t1) / (t2 - t1)
    to_send = lambda t: t - (o1 + (o2 - o1) * (t - o1 - t1) / (t2 - t1))
    events, handoffs = s["events"], s["handoffs"]
    arrivals, dispatches, injects = r["arrivals"], r["dispatches"], r["injects"]
    samples = r["samples"]
    sample_t = [row[0] for row in samples]

    def first_at_or_after(rows, seq, key=1):
        for row in rows:
            if row[key] is not None and row[key] >= seq:
                return row
        return None

    # Which handoff (and seq) carried each hand event.
    hand_of = [None] * len(events)
    previous = -1
    for handoff in handoffs:
        for index in range(previous + 1, handoff[2] + 1):
            hand_of[index] = handoff
        previous = handoff[2]
    arrival_seqs = [a[1] for a in arrivals]
    stages = {k: [] for k in ("capture", "sender", "network", "receiver_queue", "inject",
                              "os_apply", "render", "end_to_end")}
    seq_cache = {}
    for index, (post, captured, _dx) in enumerate(events):
        handoff = hand_of[index]
        if post is None or captured is None or handoff is None:
            continue
        seq = handoff[1]
        if seq not in seq_cache:
            arrival = first_at_or_after(arrivals, seq)
            dispatch = first_at_or_after(dispatches, seq, key=2)
            inject = next((i for i in injects if dispatch and i[5] and dispatch[0] <= i[0] <= dispatch[1]), None)
            change = None
            if inject is not None:
                at = bisect.bisect_left(sample_t, inject[0])
                change = samples[at][0] if at < len(samples) else None
            seq_cache[seq] = arrival, dispatch, inject, change
        arrival, dispatch, inject, change = seq_cache[seq]
        if s.get("capture") != "skipped":
            stages["capture"].append((captured - post) * 1000)
        stages["sender"].append((handoff[0] - captured) * 1000)
        if arrival:
            stages["network"].append((arrival[0] - to_recv(handoff[0])) * 1000)
        if arrival and dispatch:
            stages["receiver_queue"].append((dispatch[0] - arrival[0]) * 1000)
        if dispatch and inject:
            stages["inject"].append((inject[1] - dispatch[0]) * 1000)
        if inject and change is not None:
            stages["os_apply"].append(max(0.0, change - inject[1]) * 1000)
            due = next_refresh(r["vblanks"], change)
            stages["render"].append((due - change) * 1000)
            stages["end_to_end"].append((due - to_recv(post)) * 1000)

    # Trail at each refresh while the hand moves: zero-delay screen position minus shown position.
    # Zero-delay position is the settled screen point after each message, interpolated by hand travel.
    anchors = []
    if r["platform"] == "darwin" and injects:
        # A Mac applies moves 1:1, so truth is the start point plus delivered moves. A sampled
        # anchor would include the receiver's own lead and hide it (measured: +/-12 px).
        x = samples[max(0, bisect.bisect_left(sample_t, injects[0][0]) - 1)][1]
        for begin, end, dx, dy, seq, in_dispatch in injects:
            x += dx
            if in_dispatch:
                anchors.append((seq, x))
    else:
        for begin, end, dx, dy, seq, in_dispatch in injects:
            if in_dispatch:
                at = bisect.bisect_left(sample_t, end + .002) - 1
                if at >= 0:
                    anchors.append((seq, samples[at][1]))
    anchor_x = {}
    for seq, x in anchors:
        anchor_x[seq] = x
    cumulative, total = [], 0
    for _post, _captured, dx in events:
        total += dx
        cumulative.append(total)
    seq_end = {}
    for at, seq, last, dx in handoffs:
        seq_end[seq] = last
    known = sorted((seq, x) for seq, x in anchor_x.items() if seq in seq_end)
    points = [(seq_end[seq], x) for seq, x in known]
    post_t = [e[0] for e in events]

    def zero_delay_x(event_index):
        k = bisect.bisect_left([p[0] for p in points], event_index)
        if k >= len(points):
            return None
        end_index, end_x = points[k]
        start_index, start_x = (points[k - 1] if k else (-1, points[0][1] - (cumulative[points[0][0]])))
        start_units = cumulative[start_index] if start_index >= 0 else 0
        span = cumulative[end_index] - start_units
        fraction = 1.0 if span == 0 else (cumulative[event_index] - start_units) / span
        return start_x + (end_x - start_x) * fraction

    trail, overshoot, frames = [], [], 0
    first_t, last_t = to_recv(post_t[0]), to_recv(post_t[-1])
    for frame in refreshes(r["vblanks"], first_t + .05, last_t):
        here = to_send(frame)
        k = bisect.bisect_right(post_t, here) - 1
        if k < 0:
            continue
        want = zero_delay_x(k)
        later = zero_delay_x(k + 1) if k + 1 < len(events) else None
        at = bisect.bisect_right(sample_t, frame) - 1
        if want is None or at < 0:
            continue
        if later is not None:
            # A hand moves between its reports: compare with where it is at this refresh.
            want += (later - want) * (here - post_t[k]) / (post_t[k + 1] - post_t[k])
        shown = samples[at][1]
        frames += 1
        # Direction of the current stroke decides lead or lag.
        direction = 1 if events[k][2] > 0 else -1 if events[k][2] < 0 else 0
        moving = any(events[j][2] for j in range(max(0, k - 2), k + 1))
        if moving:
            trail.append(abs(want - shown))
        elif direction == 0:
            back = next((events[j][2] for j in range(k, max(-1, k - 40), -1) if events[j][2]), 0)
            sign = 1 if back > 0 else -1
            overshoot.append(max(0.0, (shown - want) * sign))
    # A hole is arrival spacing beyond the sender's own spacing, so rests between strokes are not holes.
    handed = {seq: at for at, seq, _last, _dx in handoffs}
    holes = [((b[0] - a[0]) - (handed[b[1]] - handed[a[1]])) * 1000 for a, b in zip(arrivals, arrivals[1:])
             if a[1] in handed and b[1] in handed]
    return dict(sender=s["host"], receiver=r["host"], concealment=r["concealment"],
                receiver_settings=r["settings"], aborted=r["aborted"],
                clock_offset_ms=[round(o1 * 1000, 3), round(o2 * 1000, 3)],
                clock_uncertainty_ms=round(max(e1, e2) * 1000, 3),
                events=len(events), captured=sum(e[1] is not None for e in events),
                messages=len(handoffs), arrivals=len(arrivals), placements=len(r.get("placements", ())),
                stages_ms={k: dist(v) for k, v in stages.items()},
                delivery_hole_ms=dist(holes), delivery_holes_over_20ms=sum(h > 20 for h in holes),
                trail_px=dist(trail), stop_overshoot_px=dist(overshoot), frames=frames)


def replay(sender_path, receiver_path, factory, hz=120.0):
    """Feed one live run's delivered moves, at their recorded dispatch times, into a cursor model.

    Scored in hand units (no OS acceleration) against the recorded hand, at a fixed refresh grid;
    the model's own timer runs at its requested times, as the receiver's dispatch loop runs it.
    """
    s = json.loads(Path(sender_path).read_text())
    r = json.loads(Path(receiver_path).read_text())
    (o1, _e1), (o2, _e2) = offset_of(s["clock_before"]), offset_of(s["clock_after"])
    t1, t2 = s["clock_before"][0][0], s["clock_after"][0][0]
    to_recv = lambda t: t + o1 + (o2 - o1) * (t - t1) / (t2 - t1)
    hand_t = [to_recv(e[0]) for e in s["events"]]
    hand_x, total = [], 0
    for event in s["events"]:
        total += event[2]
        hand_x.append(total)
    by_seq = {}
    for _at, seq, dx, _dy in r["arrivals"]:
        by_seq[seq] = dx
    deliveries, previous = [], 0
    for _begin, end, seq in r["dispatches"]:
        dx = sum(by_seq.get(k, 0) for k in range(previous + 1, seq + 1))
        previous = max(previous, seq)
        if dx:
            deliveries.append((end, dx))
    model = factory()
    shown, history = 0, [(hand_t[0] - 1, 0)]
    frames = [hand_t[0] + k / hz for k in range(int((hand_t[-1] - hand_t[0]) * hz))]
    pending = list(deliveries)
    trail, overshoot, lead = [], [], []
    for frame in frames:
        while True:
            due = getattr(model, "next_at", None)
            arrival = pending[0][0] if pending else None
            if arrival is not None and arrival <= frame and (due is None or arrival <= due):
                _at, dx = pending.pop(0)
                shown += model.receive(dx, 0, arrival)[0]
                history.append((arrival, shown))
            elif due is not None and due <= frame:
                shown += model.tick(due)[0]
                history.append((due, shown))
            else:
                break
        k = bisect.bisect_right(hand_t, frame) - 1
        if k < 0:
            continue
        want = hand_x[k]
        if k + 1 < len(hand_x):
            want += (hand_x[k + 1] - want) * (frame - hand_t[k]) / (hand_t[k + 1] - hand_t[k])
        recent = [s["events"][j][2] for j in range(max(0, k - 2), k + 1)]
        if any(recent):
            trail.append(abs(want - shown))
            sign = 1 if sum(recent) > 0 else -1
            lead.append((shown - want) * sign)
        else:
            back = next((s["events"][j][2] for j in range(k, max(-1, k - 40), -1) if s["events"][j][2]), 0)
            overshoot.append(max(0.0, (shown - want) * (1 if back > 0 else -1)))
    return dict(trail=dist(trail), signed_lead=dist(lead), stop_overshoot=dist(overshoot),
                final_error=hand_x[-1] - shown)


class Immediate:
    next_at = None

    def receive(self, dx, dy, _now):
        return dx, dy


def refreshes(vblanks, begin, end):
    out = []
    for index, (at, last, period) in enumerate(vblanks):
        until = vblanks[index + 1][0] if index + 1 < len(vblanks) else end
        start = max(at, begin)
        if last is None:
            first = math.ceil(start / period) * period
        else:
            first = last + math.ceil((start - last) / period) * period
        t = first
        while t < min(until, end):
            out.append(t)
            t += period
    return out


def next_refresh(vblanks, at):
    times = [v[0] for v in vblanks]
    row = vblanks[max(0, bisect.bisect_right(times, at) - 1)]
    _sampled, last, period = row
    if last is None:
        # Unknown phase: the expected wait is half a refresh.
        return at + period / 2
    return last + math.ceil((at - last) / period) * period


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="role", required=True)
    sub.add_parser("token")
    rec = sub.add_parser("receive")
    rec.add_argument("--port", type=int, default=24890)
    rec.add_argument("--key-file", required=True)
    rec.add_argument("--peer", required=True)
    rec.add_argument("--concealment", choices=("on", "off"), default="off")
    rec.add_argument("--seconds", type=float, default=60)
    rec.add_argument("--home", required=True)
    rec.add_argument("--out", required=True)
    snd = sub.add_parser("send")
    snd.add_argument("--host", required=True)
    snd.add_argument("--port", type=int, default=24890)
    snd.add_argument("--key-file", required=True)
    snd.add_argument("--rate", type=float, default=125)
    snd.add_argument("--seconds", type=float, default=15)
    snd.add_argument("--home", required=True)
    snd.add_argument("--no-capture", action="store_true")
    snd.add_argument("--out", required=True)
    ana = sub.add_parser("analyse")
    ana.add_argument("sender")
    ana.add_argument("receiver")
    rep = sub.add_parser("replay")
    rep.add_argument("sender")
    rep.add_argument("receiver")
    rep.add_argument("--hz", type=float, default=120.0)
    args = parser.parse_args()
    if args.role == "token":
        print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("="))
    elif args.role in ("receive", "send") and not hasattr(args, "token"):
        # A fresh per-run key from a file, so it never sits in a process list or a log.
        args.token = Path(args.key_file).read_text().strip()
    if args.role == "receive":
        receive(args)
    elif args.role == "send":
        send(args)
    elif args.role == "replay":
        sys.path.insert(0, str(ROOT))
        from core import cursor_motion
        models = {"immediate": Immediate}
        for ms in (4, 8, 12):
            models[f"lead-{ms}ms"] = lambda ms=ms: cursor_motion.Motion(lead=ms / 1000)
        print(json.dumps({name: replay(args.sender, args.receiver, factory, args.hz)
                          for name, factory in models.items()}, indent=1))
    elif args.role == "analyse":
        print(json.dumps(analyse(args.sender, args.receiver), indent=2))


if __name__ == "__main__":
    main()
