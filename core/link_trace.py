"""Bounded TCP flight recorder. No payloads, timers, extra packets or idle log writes.

Clock exchange rides existing ping probes. Offsets are estimates with a round-trip bound,
not synchronised clocks. Missing kernel TCP arrival time is explicit, never inferred from recv.
"""

from collections import OrderedDict, deque
from functools import lru_cache
import hashlib
import json
import logging
import socket
import struct
import sys
import threading
import time
import uuid
import weakref

from core import log_repeat

LOGGER = logging.getLogger("Beamer")
EVENT_LIMIT = 4096
DUMP_EVENTS = 512
DUMP_BYTES = 96 * 1024
CLOCK_SECONDS = 30.0
RETAIN_SECONDS = 120.0
FAULT_SECONDS = 5.0
DUMP_SUMMARY_SECONDS = 300.0
SUMMARY_REPORT_SECONDS = 60.0
_FAULT_REASONS = frozenset(("no_answer", "link_lost", "tap_unresponsive"))
_KINDS = frozenset(("ping", "ack", "focus", "accept", "refuse", "switch", "accepts",
                    "keydown", "keyup", "mousemove", "mousedown", "mouseup", "scroll",
                    "text", "gesture", "clipboard", "file", "file_drag", "bye"))
_lock = threading.Lock()
_active = weakref.WeakSet()
_closed = deque(maxlen=16)
_faults = OrderedDict()
_seen = OrderedDict()
_last_dump = OrderedDict()


def _peer(value):
    from core import protocol
    raw = value if isinstance(value, bytes) and len(value) == 16 else protocol.read_id(value)
    return protocol.id_text(raw) if raw is not None else None


def connection_id(session):
    """Same public connection label at both ends, without logging keys or nonce prefixes."""
    prefixes = (getattr(session, "prefix", None), getattr(session, "peer_prefix", None))
    if not all(isinstance(value, bytes) and len(value) == 8 for value in prefixes):
        return "unavailable"
    return hashlib.sha256(b"".join(sorted(prefixes))).hexdigest()[:16]


def _prune(now):
    while _closed and now - _closed[0][0] > RETAIN_SECONDS:
        _closed.popleft()
    for mapping in (_faults, _seen):
        while mapping and (now - next(iter(mapping.values()))[0] > RETAIN_SECONDS or len(mapping) > 64):
            mapping.popitem(last=False)
    held = []
    while _last_dump and (now - next(iter(_last_dump.values()))["last_at"] > DUMP_SUMMARY_SECONDS
                          or len(_last_dump) > 64):
        _peer_key, stall = _last_dump.popitem(last=False)
        held += _take_summary(stall, now)
    return held


def _new_stall(now, fault, reason):
    return {"full_at": now, "last_at": now, "reported_at": now, "fault": fault, "written": {reason},
            "count": 0, "reasons": {}, "worst_events": 0, "worst_overwritten": 0,
            "worst_queue_bytes": None, "worst_duration_ns": 0}


def _record_repeat(stall, reason, traces, now):
    stall["count"] += 1
    stall["reasons"][reason] = stall["reasons"].get(reason, 0) + 1
    for trace in traces:
        since = trace.clock() - int((now - stall["last_at"]) * 1e9)
        with trace.lock:
            events = len(trace.events)
            overwritten = max(0, trace.total - events)
            queue = trace._queue
            duration = 0
            for event in reversed(trace.events):
                if event[0] <= since:
                    break
                duration = max(duration, event[9] or 0)
        stall["worst_events"] = max(stall["worst_events"], events)
        stall["worst_overwritten"] = max(stall["worst_overwritten"], overwritten)
        stall["worst_duration_ns"] = max(stall["worst_duration_ns"], duration)
        if queue is not None:
            stall["worst_queue_bytes"] = max(stall["worst_queue_bytes"] or 0, queue)
    stall["last_at"] = now


def _take_summary(stall, now):
    if not stall["count"]:
        return []
    summary = {name: stall[name] for name in ("fault", "count", "worst_events", "worst_overwritten",
                                              "worst_queue_bytes", "worst_duration_ns")}
    summary["reasons"] = dict(sorted(stall["reasons"].items()))
    summary["window_s"] = round(max(0.0, now - stall["reported_at"]), 1)
    summary["last_age_s"] = round(max(0.0, now - stall["last_at"]), 1)
    stall["written"].update(stall["reasons"])
    stall.update(reported_at=now, count=0, reasons={}, worst_events=0, worst_overwritten=0,
                 worst_queue_bytes=None, worst_duration_ns=0)
    return [summary]


def _write_summaries(summaries):
    for summary in summaries:
        LOGGER.info("link stall summary %s", json.dumps(summary, sort_keys=True, separators=(",", ":")))


def flush_summaries():
    now = time.monotonic()
    with _lock:
        held = [summary for stall in _last_dump.values() for summary in _take_summary(stall, now)]
    _write_summaries(held)


log_repeat.register(flush_summaries)


def _peer_traces(peer):
    active = sorted((trace for trace in _active if trace.peer == peer),
                    key=lambda trace: trace.started, reverse=True)
    traces = []
    for direction in ("outbound", "inbound"):
        current = next((trace for trace in active if trace.direction == direction), None)
        if current is not None:
            traces.append(current)
    history = [trace for _at, trace in reversed(_closed) if trace.peer == peer]
    traces += [trace for trace in active + history if trace not in traces][:4 - len(traces)]
    return traces


def _admit(peer, reason, fault, now, summaries):
    if fault is not None and (peer, fault) in _seen:
        return None
    stall = _last_dump.get(peer)
    if stall is not None and now - stall["full_at"] < DUMP_SUMMARY_SECONDS:
        if fault is not None:
            _seen[peer, fault] = (now,)
        _record_repeat(stall, reason, _peer_traces(peer), now)
        _last_dump.move_to_end(peer)
        new_reason = reason not in stall["written"] and now - stall["full_at"] >= FAULT_SECONDS
        if new_reason or now - stall["reported_at"] >= SUMMARY_REPORT_SECONDS:
            summaries += _take_summary(stall, now)
        return None
    if fault is None:
        previous = _faults.get(peer)
        if previous is not None and now - previous[0] < FAULT_SECONDS:
            return None
        fault = uuid.uuid4().hex[:16]
        _faults[peer] = (now, fault, reason)
        _faults.move_to_end(peer)
    if stall is not None:
        summaries += _take_summary(stall, now)
    _seen[peer, fault] = (now,)
    _last_dump[peer] = _new_stall(now, fault, reason)
    _last_dump.move_to_end(peer)
    return fault, _peer_traces(peer)


def dump_peer(peer, reason, fault=None):
    """Called after platform input release, or for the peer's authenticated fault notice."""
    peer = _peer(peer)
    if peer is None or reason not in _FAULT_REASONS:
        return
    now = time.monotonic()
    with _lock:
        summaries = _prune(now)
        admitted = _admit(peer, reason, fault, now, summaries)
        summaries += _prune(now)
    _write_summaries(summaries)
    if admitted is None:
        return
    fault, traces = admitted
    if not traces:
        LOGGER.info("link stall %s", json.dumps({"fault": fault, "connection": None,
                    "direction": None, "reason": reason, "at_ns": time.monotonic_ns(),
                    "unavailable": "no_retained_connection"}, separators=(",", ":")))
        return
    for trace in traces:
        payload = json.dumps(trace.snapshot(reason, fault), separators=(",", ":"))
        # Separate short records survive line-oriented collectors; the fault/connection joins them.
        parts = [payload[i:i + 3000] for i in range(0, len(payload), 3000)]
        for index, part in enumerate(parts):
            LOGGER.info("link stall %s", json.dumps({"fault": fault, "connection": trace.connection,
                        "direction": trace.direction, "part": index + 1,
                        "parts": len(parts), "json": part}, separators=(",", ":")))


@lru_cache(maxsize=1)
def _windows_queue_reader():
    import ctypes

    class Row(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint32) for name in ("state", "local", "local_port", "remote", "remote_port")]

    class SendBuffer(ctypes.Structure):
        _fields_ = [(name, ctypes.c_size_t) for name in ("retx", "max_retx", "app", "max_app")]

    query = ctypes.WinDLL("iphlpapi", use_last_error=True, winmode=0x800).GetPerTcpConnectionEStats
    query.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                     ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                     ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    query.restype = ctypes.c_uint32

    def read(sock):
        local, remote = sock.getsockname(), sock.getpeername()
        row = Row(5, int.from_bytes(socket.inet_aton(local[0]), "little"), socket.htons(local[1]),
                  int.from_bytes(socket.inet_aton(remote[0]), "little"), socket.htons(remote[1]))
        enabled, result = ctypes.c_ubyte(), SendBuffer()
        status = query(ctypes.byref(row), 4, ctypes.byref(enabled), 0, ctypes.sizeof(enabled),
                       None, 0, 0, ctypes.byref(result), 0, ctypes.sizeof(result))
        # EStats collection is optional. Reading never enables privileged statistics collection.
        if status != 0 or not enabled.value:
            raise OSError("TCP SendBuff EStats unavailable")
        return result.app + result.retx

    return read


class LinkTrace:
    def __init__(self, direction, clock=time.monotonic_ns):
        self.direction = direction
        self.clock = clock
        self.lock = threading.Lock()
        self.events = deque(maxlen=EVENT_LIMIT)
        self.total = 0
        self.started = clock()
        self.peer = None
        self.connection = "unavailable"
        self._closed = False
        self._next_clock = 0
        self._pending = OrderedDict()
        self._replies = OrderedDict()
        self._calibration = None
        self._queue_at = -100_000_000
        self._queue = None
        self._queue_supported = sys.platform in ("darwin", "linux", "win32")
        self._queue_metric = {"darwin": "SO_NWRITE", "linux": "SIOCOUTQ",
                              "win32": "CurAppWQueue+CurRetxQueue (unsent+unacknowledged)"}.get(sys.platform)
        self._kernel_rx = False
        self._kernel_seen = False

    def bind(self, peer, connection):
        self.peer, self.connection = _peer(peer), connection
        with _lock:
            held = _prune(time.monotonic())
            _active.add(self)
        _write_summaries(held)

    def close(self):
        with _lock:
            if self._closed or self.peer is None:
                return
            self._closed = True
            _active.discard(self)
            _closed.append((time.monotonic(), self))
            held = _prune(time.monotonic())
        _write_summaries(held)

    def enable_socket(self, sock):
        option = getattr(socket, "SO_TIMESTAMPNS", None)
        if sys.platform == "linux" and option is not None and hasattr(sock, "recvmsg"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, option, 1)
                self._kernel_rx = True
            except (OSError, AttributeError):
                pass

    def event(self, stage, message=None, *, counter=None, size=None, began=None,
              kernel_wall=None, recv_wall=None, queue=None):
        kind, seq = "other", None
        if message is not None:
            kind = message.get("type") if isinstance(message, dict) else None
            data = message.get("data") if isinstance(message, dict) else None
            seq = data.get("seq") if isinstance(data, dict) else None
            seq = seq if type(seq) is int and 0 <= seq <= 2**53 else None
        now = self.clock()
        record = (now, stage, kind if isinstance(kind, str) and kind in _KINDS else "other", counter, seq, size,
                  queue, kernel_wall, recv_wall, max(0, now - began) if began is not None else None)
        with self.lock:
            self.events.append(record)
            self.total += 1

    def queue_depth(self, sock):
        if not self._queue_supported:
            return self._queue
        now = self.clock()
        with self.lock:
            if not self._queue_supported or now - self._queue_at < 100_000_000:
                return self._queue
            self._queue_at = now
        try:
            if sys.platform == "darwin":
                depth = sock.getsockopt(socket.SOL_SOCKET, 0x1024)  # Darwin SO_NWRITE.
            elif sys.platform == "linux":
                import array
                import fcntl
                result = array.array("i", [0])
                fcntl.ioctl(sock.fileno(), 0x5411, result, True)  # Linux SIOCOUTQ.
                depth = result[0]
            elif sys.platform == "win32":
                depth = _windows_queue_reader()(sock)
            else:
                self._queue_supported = False
                return None
            if type(depth) is not int or depth < 0:
                raise TypeError("invalid send queue depth")
            self._queue = depth
            self.event("queue", queue=depth)
        except (AttributeError, OSError, TypeError, ValueError):
            self._queue_supported = False
            self._queue = None
        return self._queue

    def recv(self, sock, size):
        began = self.clock()
        self.event("recv_begin")
        kernel_wall = recv_wall = None
        try:
            if self._kernel_rx:
                data, ancillary, flags, _address = sock.recvmsg(size, socket.CMSG_SPACE(32))
                recv_wall = time.time_ns()
                for level, kind, value in ancillary:
                    if (not flags & socket.MSG_CTRUNC and level == socket.SOL_SOCKET
                            and kind == socket.SO_TIMESTAMPNS and len(value) == struct.calcsize("@ll")):
                        seconds, nanos = struct.unpack("@ll", value)
                        kernel_wall = seconds * 1_000_000_000 + nanos
                        self._kernel_seen = True
            else:
                data = sock.recv(size)
        except socket.timeout:
            self.queue_depth(sock)
            self.event("recv_timeout", began=began)
            raise
        except OSError:
            self.event("recv_error", began=began)
            raise
        self.event("recv", size=len(data), began=began, kernel_wall=kernel_wall, recv_wall=recv_wall)
        return data

    def prepare(self, message):
        if message.get("type") != "ping":
            return message
        data = dict(message.get("data") or {})
        now = self.clock()
        with self.lock:
            probe, echo = data.get("probe"), data.get("echo")
            if type(probe) is int and now >= self._next_clock:
                self._next_clock = now + int(CLOCK_SECONDS * 1e9)
                self._pending[probe] = now
                while len(self._pending) > 8:
                    self._pending.popitem(last=False)
                data["link_clock"] = [now]
            reply = self._replies.pop(echo, None) if type(echo) is int else None
            if reply is not None:
                data["link_clock"] = [*reply, now]
        with _lock:
            held = _prune(time.monotonic())
            fault = _faults.get(self.peer)
            if (fault is not None and ("probe" in data or "echo" in data)
                    and time.monotonic() - fault[0] <= RETAIN_SECONDS):
                data["link_fault"] = [fault[1], fault[2]]
        _write_summaries(held)
        return dict(message, data=data) if data != message.get("data") else message

    def received(self, message, *, counter=None):
        self.event("rx", message, counter=counter)
        if message.get("type") != "ping":
            return
        from core import protocol
        if protocol.read_ping(message) is None:
            return
        now = self.clock()
        data = message.get("data") or {}
        if not isinstance(data, dict):
            return
        stamp = data.get("link_clock")
        valid = (isinstance(stamp, list) and len(stamp) in (1, 3)
                 and all(type(value) is int and 0 <= value < 2**63 for value in stamp))
        if valid:
            with self.lock:
                probe, echo = data.get("probe"), data.get("echo")
                if len(stamp) == 1 and type(probe) is int and "echo" not in data:
                    self._replies[probe] = (stamp[0], now)
                    while len(self._replies) > 8:
                        self._replies.popitem(last=False)
                elif len(stamp) == 3 and type(echo) is int and "probe" not in data:
                    sent = self._pending.get(echo)
                    t1, t2, t3 = stamp
                    trip = (now - t1) - (t3 - t2)
                    if sent == t1 and t3 >= t2 and 0 <= trip <= 10_000_000_000:
                        self._pending.pop(echo, None)
                        self._calibration = {"peer_minus_local_ns": ((t2-t1) + (t3-now)) // 2,
                            "uncertainty_ns": (trip + 1) // 2, "timestamps_ns": [t1, t2, t3, now]}
        fault = data.get("link_fault")
        if (isinstance(fault, list) and len(fault) == 2 and isinstance(fault[0], str)
                and len(fault[0]) == 16 and all(c in "0123456789abcdef" for c in fault[0])
                and isinstance(fault[1], str) and fault[1] in _FAULT_REASONS):
            dump_peer(self.peer, fault[1], fault=fault[0])

    def snapshot(self, reason, fault):
        now = self.clock()
        with self.lock:
            events = list(self.events)
            calibration = dict(self._calibration) if self._calibration else None
            total = self.total
        if calibration:
            calibration["age_ns"] = max(0, now - calibration["timestamps_ns"][-1])
        # Preserve control/clock context as well as the end of a dense input burst.
        selected = events if len(events) <= DUMP_EVENTS else events[:32] + events[-(DUMP_EVENTS - 32):]
        result = {"version": 1, "reason": reason, "fault": fault, "direction": self.direction,
            "connection": self.connection, "at_ns": now, "clock": calibration,
            "support": {"send_queue": ("sampled_100ms" if self._queue is not None else
                                       "not_sampled" if self._queue_supported else "unavailable"),
                "send_queue_metric": self._queue_metric,
                "kernel_rx": ("realtime_ancillary" if self._kernel_seen else
                              "enabled_awaiting_ancillary" if self._kernel_rx else "unavailable_for_this_tcp_socket")},
            "coverage_ns": [events[0][0], events[-1][0]] if events else [],
            "overwritten": max(0, total - len(events)), "omitted_from_dump": len(events) - len(selected),
            "columns": ["mono_ns", "stage", "type", "counter", "seq", "bytes", "send_queue_bytes",
                        "kernel_rx_wall_ns", "recv_wall_ns", "elapsed_ns"], "events": selected}
        while len(json.dumps(result)) > DUMP_BYTES and result["events"]:
            result["events"].pop(0)
            result["omitted_from_dump"] += 1
        return result
