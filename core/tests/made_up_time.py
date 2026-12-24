
import collections
import concurrent.futures._base
import concurrent.futures.thread
import errno
import heapq
import importlib.abc
import importlib.machinery
import itertools
import queue as real_queue
import select as real_select
import selectors as real_selectors
import socket as real_socket
import sys
import threading as real_threading
import time as real_time
import traceback
import types
import weakref

START = 1000.0
LATENCY_SECONDS = 0.0002
SOCKET_BYTES = 1 << 20
LOCAL_HOSTS = ("127.0.0.1", "localhost", "0.0.0.0", "255.255.255.255", "")
HANG_SECONDS = 120
_NAMES = {"time": real_time, "threading": real_threading, "socket": real_socket,
          "select": real_select, "selectors": real_selectors, "queue": real_queue}
_ATTRIBUTES = {
    "time": ("monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns", "time", "time_ns", "sleep"),
    "threading": ("RLock", "Lock", "Condition", "Event", "Semaphore", "BoundedSemaphore", "Thread", "Timer"),
    "socket": ("socket", "create_connection", "socketpair"),
    "select": ("select",), "selectors": ("DefaultSelector",), "queue": ("Queue", "SimpleQueue", "PriorityQueue"),
}
also = set()


class Stuck(RuntimeError):
    pass


class _Waiter:
    __slots__ = ("event", "woken", "expired", "parked")

    def __init__(self):
        self.event = real_threading.Event()
        self.woken = self.expired = self.parked = False


class Clock:
    def __init__(self):
        self.mutex = real_threading.RLock()
        self.now = START
        self.moves = 0
        self.epoch = real_time.time() - START
        self.closed = False
        self._running = 1
        self._members = {real_threading.get_ident()}
        self._timers = []
        self._order = itertools.count()
        self.ports, self.mailboxes = {}, {}
        self.sockets = weakref.WeakValueDictionary()
        self.free_ports = itertools.count(40000)

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.wait(_Waiter(), seconds)

    def wait(self, waiter, timeout=None):
        with self.mutex:
            if self.closed:
                raise SystemExit
            if waiter.woken:
                return not waiter.expired
            if timeout is not None:
                heapq.heappush(self._timers, (self.now + max(0.0, timeout), next(self._order), waiter))
            if real_threading.get_ident() in self._members:
                waiter.parked = True
                self._running -= 1
                self._advance()
        if not waiter.event.wait(HANG_SECONDS):
            raise Stuck("a thread waits for something that no thread and no deadline will do\n" + self.stacks())
        if self.closed:
            raise SystemExit
        return not waiter.expired

    def wake(self, waiter):
        with self.mutex:
            if waiter.woken:
                return
            waiter.woken = True
            if waiter.parked:
                self._running += 1
            waiter.event.set()

    def wake_all(self, waiters):
        with self.mutex:
            for waiter in waiters:
                self.wake(waiter)
            waiters.clear()

    def _advance(self):
        while self._running <= 0 and self._timers:
            at, _order, waiter = heapq.heappop(self._timers)
            if not waiter.woken:
                self.moves += at > self.now
                self.now = max(self.now, at)
                waiter.expired = True
                self.wake(waiter)

    def joined(self, starting):
        with self.mutex:
            if starting:
                self._running += 1
            else:
                self._members.add(real_threading.get_ident())

    def left(self, member=True):
        with self.mutex:
            if member:
                self._members.discard(real_threading.get_ident())
            self._running -= 1
            self._advance()

    def stacks(self):
        frames = sys._current_frames()
        return "\n".join(f"{thread.name}\n" + "".join(traceback.format_stack(frames[thread.ident])[-6:])
                         for thread in real_threading.enumerate() if thread.ident in frames)

    def close(self):
        with self.mutex:
            self.closed = True
            for _at, _order, waiter in self._timers:
                waiter.event.set()


def _modules(clock):
    class RLock:
        reentrant = True

        def __init__(self):
            self._owner, self._count, self._waiters = None, 0, collections.deque()

        def acquire(self, blocking=True, timeout=-1):
            me = real_threading.get_ident()
            until = None if timeout is None or timeout < 0 else clock.now + timeout
            while True:
                with clock.mutex:
                    if self._owner is None or self.reentrant and self._owner == me:
                        self._owner = me
                        self._count += 1
                        return True
                    if not blocking or until is not None and clock.now >= until:
                        return False
                    waiter = _Waiter()
                    self._waiters.append(waiter)
                clock.wait(waiter, None if until is None else until - clock.now)

        def release(self):
            with clock.mutex:
                if self._owner is None or self.reentrant and self._owner != real_threading.get_ident():
                    raise RuntimeError("cannot release un-acquired lock")
                self._count -= 1
                if not self._count:
                    self._owner = None
                    self._next()

        def _next(self):
            while self._waiters:
                waiter = self._waiters.popleft()
                if not waiter.woken:
                    clock.wake(waiter)
                    return

        def locked(self):
            return self._owner is not None

        def _is_owned(self):
            return self._owner == real_threading.get_ident()

        def _release_save(self):
            with clock.mutex:
                count, self._count, self._owner = self._count, 0, None
                self._next()
            return count

        def _acquire_restore(self, count):
            self.acquire()
            self._count = count

        __enter__ = acquire

        def __exit__(self, *_exc):
            self.release()

    class Lock(RLock):
        reentrant = False

    class Condition:
        def __init__(self, lock=None):
            self._lock = RLock() if lock is None else lock
            self._waiters = collections.deque()
            self.acquire, self.release = self._lock.acquire, self._lock.release

        def __enter__(self):
            return self._lock.__enter__()

        def __exit__(self, *exc):
            return self._lock.__exit__(*exc)

        def wait(self, timeout=None):
            if not self._lock._is_owned():
                raise RuntimeError("cannot wait on un-acquired lock")
            waiter = _Waiter()
            self._waiters.append(waiter)
            count = self._lock._release_save()
            try:
                return clock.wait(waiter, timeout)
            finally:
                if not clock.closed:
                    self._lock._acquire_restore(count)

        def wait_for(self, predicate, timeout=None):
            until = None if timeout is None else clock.now + timeout
            result = predicate()
            while not result:
                left = None if until is None else until - clock.now
                if left is not None and left <= 0:
                    break
                self.wait(left)
                result = predicate()
            return result

        def notify(self, n=1):
            if not self._lock._is_owned():
                raise RuntimeError("cannot notify on un-acquired lock")
            with clock.mutex:
                while n and self._waiters:
                    waiter = self._waiters.popleft()
                    if not waiter.woken:
                        clock.wake(waiter)
                        n -= 1

        def notify_all(self):
            self.notify(-1)

    class Event:
        def __init__(self):
            self._flag, self._waiters = False, []

        def is_set(self):
            return self._flag

        def set(self):
            with clock.mutex:
                self._flag = True
                clock.wake_all(self._waiters)

        def clear(self):
            self._flag = False

        def wait(self, timeout=None):
            with clock.mutex:
                if self._flag:
                    return True
                waiter = _Waiter()
                self._waiters.append(waiter)
            clock.wait(waiter, timeout)
            return self._flag or not waiter.expired

    class Semaphore:
        def __init__(self, value=1):
            self._cond, self._value = Condition(Lock()), value

        def acquire(self, blocking=True, timeout=None):
            with self._cond:
                if not self._cond.wait_for(lambda: self._value > 0, timeout if blocking else 0):
                    return False
                self._value -= 1
                return True

        def release(self, n=1):
            with self._cond:
                self._value += n
                self._cond.notify(n)

        __enter__ = acquire

        def __exit__(self, *_exc):
            self.release()

    class Thread(real_threading.Thread):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._ended = Event()

        def start(self):
            if self.ident is not None:
                raise RuntimeError("threads can only be started once")
            clock.joined(True)
            try:
                super().start()
            except BaseException:
                clock.left(False)
                raise

        def _bootstrap_inner(self):
            clock.joined(False)
            try:
                super()._bootstrap_inner()
            finally:
                self._ended.set()
                clock.left()

        def is_alive(self):
            return self.ident is not None and not self._ended.is_set()

        def join(self, timeout=None):
            if self is real_threading.current_thread():
                raise RuntimeError("cannot join current thread")
            if self.ident is None:
                raise RuntimeError("cannot join thread before it is started")
            self._ended.wait(timeout)

    class Timer(Thread):
        def __init__(self, interval, function, args=None, kwargs=None):
            super().__init__()
            self.interval, self.function = interval, function
            self.args, self.kwargs = args or [], kwargs or {}
            self.finished = Event()

        def cancel(self):
            self.finished.set()

        def run(self):
            if not self.finished.wait(self.interval):
                self.function(*self.args, **self.kwargs)
            self.finished.set()

    class Queue(real_queue.Queue):
        def __init__(self, maxsize=0):
            super().__init__(maxsize)
            self.mutex = Lock()
            self.not_empty = Condition(self.mutex)
            self.not_full = Condition(self.mutex)
            self.all_tasks_done = Condition(self.mutex)

        def get(self, block=True, timeout=None):
            with self.not_empty:
                if not self.not_empty.wait_for(self._qsize, timeout if block else 0):
                    raise real_queue.Empty
                item = self._get()
                self.not_full.notify()
                return item

        def put(self, item, block=True, timeout=None):
            with self.not_full:
                if self.maxsize > 0 and not self.not_full.wait_for(
                        lambda: self._qsize() < self.maxsize, timeout if block else 0):
                    raise real_queue.Full
                self._put(item)
                self.unfinished_tasks += 1
                self.not_empty.notify()

    class PriorityQueue(Queue, real_queue.PriorityQueue):
        pass

    class Socket:

        numbers = itertools.count(1_000_000)

        def __init__(self, family=real_socket.AF_INET, type=real_socket.SOCK_STREAM, proto=0, fileno=None):
            self.family, self.type, self.proto = family, type, proto
            self._datagram = type == real_socket.SOCK_DGRAM
            self._timeout = None
            self._number = next(self.numbers)
            clock.sockets[self._number] = self
            self._peer = None
            self._data, self._size = collections.deque(), 0
            self._reset = False
            self._ended = self._read_shut = self._write_shut = self._shut = False
            self._backlog = None
            self._watch = []
            self._name = self._peer_name = ("127.0.0.1", 0)
            self._options = {}

        def fileno(self):
            return -1 if self._shut else self._number

        def settimeout(self, value):
            self._timeout = value

        def gettimeout(self):
            return self._timeout

        def setblocking(self, flag):
            self._timeout = None if flag else 0.0

        def setsockopt(self, *args):
            self._options[args[:2]] = args[2]

        def getsockopt(self, *args):
            return self._options.get(args[:2], 0)

        def getsockname(self):
            self._open()
            return self._name

        def getpeername(self):
            self._open()
            if self._peer is None:
                raise OSError(errno.ENOTCONN, "Socket is not connected")
            return self._peer_name

        def _open(self):
            if self._shut:
                raise OSError(errno.EBADF, "Bad file descriptor")

        def _signal(self):
            clock.wake_all(self._watch)

        def _readable(self):
            if self._backlog is not None:
                return bool(self._backlog)
            return bool(self._shut or self._read_shut or self._data and self._data[0][0] <= clock.now
                        or self._ended and not self._data)

        def _next_at(self):
            return self._data[0][0] if self._data else None

        def _block(self, ready, watched, until):
            while True:
                with clock.mutex:
                    if ready():
                        return
                    if until is not None and clock.now >= until:
                        raise BlockingIOError(errno.EAGAIN, "would block") if self._timeout == 0 \
                            else real_socket.timeout("timed out")
                    waiter = _Waiter()
                    watched._watch.append(waiter)
                    ends = [at for at in (until, watched._next_at()) if at is not None and at > clock.now]
                clock.wait(waiter, min(ends) - clock.now if ends else None)

        def _until(self):
            return None if self._timeout is None else clock.now + self._timeout

        def recv(self, size, flags=0):
            self._open()
            self._block(self._readable, self, self._until())
            with clock.mutex:
                self._open()
                if self._read_shut:
                    return b""
                taken = bytearray()
                while self._data and self._data[0][0] <= clock.now and len(taken) < size:
                    at, block = self._data.popleft()
                    room = size - len(taken)
                    taken += block[:room]
                    if len(block) > room:
                        self._data.appendleft((at, block[room:]))
                self._size -= len(taken)
                self._signal()
                if self._peer is not None:
                    self._peer._signal()
                return bytes(taken)

        def recv_into(self, buffer, nbytes=0, flags=0):
            data = self.recv(nbytes or len(buffer))
            buffer[:len(data)] = data
            return len(data)

        def _writable(self):
            peer = self._peer
            return self._shut or self._write_shut or peer is None or peer._shut or peer._size < SOCKET_BYTES

        def send(self, data, flags=0, until=...):
            self._open()
            if self._peer is None:
                raise OSError(errno.ENOTCONN, "Socket is not connected")
            self._block(self._writable, self, self._until() if until is ... else until)
            with clock.mutex:
                self._open()
                if self._write_shut or self._reset:
                    raise BrokenPipeError(errno.EPIPE, "Broken pipe")
                if self._peer._shut:
                    self._reset = True
                    return len(data)
                part = bytes(data[:SOCKET_BYTES - self._peer._size])
                if part and not self._peer._read_shut:
                    self._peer._data.append((clock.now + LATENCY_SECONDS, part))
                    self._peer._size += len(part)
                    self._peer._signal()
                return len(part)

        def sendall(self, data, flags=0):
            view, until = memoryview(data), self._until()
            while view:
                view = view[self.send(view, until=until):]

        def shutdown(self, how):
            self._open()
            if self._peer is None:
                raise OSError(errno.ENOTCONN, "Socket is not connected")
            with clock.mutex:
                if how in (real_socket.SHUT_RD, real_socket.SHUT_RDWR):
                    self._read_shut = True
                if how in (real_socket.SHUT_WR, real_socket.SHUT_RDWR):
                    self._write_shut = self._peer._ended = True
                self._signal()
                self._peer._signal()

        def close(self):
            with clock.mutex:
                if self._shut:
                    return
                self._shut = True
                if self._backlog is not None:
                    clock.ports.pop(self._name[1], None)
                    for waiting in self._backlog:
                        waiting.close()
                if self._datagram and self in clock.mailboxes.get(self._name[1], ()):
                    clock.mailboxes[self._name[1]].remove(self)
                if self._peer is not None:
                    self._peer._ended = True
                    self._peer._signal()
                self._signal()

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

        def bind(self, address):
            with clock.mutex:
                port = address[1] or next(clock.free_ports)
                taken = clock.mailboxes.get(port, []) if self._datagram else port in clock.ports
                if taken and not self.getsockopt(real_socket.SOL_SOCKET, getattr(real_socket, "SO_REUSEPORT", -1)):
                    raise OSError(errno.EADDRINUSE, "Address already in use")
                self._name = (address[0] or "0.0.0.0", port)
                if self._datagram:
                    clock.mailboxes.setdefault(port, []).append(self)

        def listen(self, *_args):
            with clock.mutex:
                self._backlog = collections.deque()
                clock.ports[self._name[1]] = self

        def accept(self):
            self._open()
            self._block(lambda: self._shut or self._backlog, self, self._until())
            with clock.mutex:
                self._open()
                accepted = self._backlog.popleft()
                return accepted, accepted._peer_name

        def sendto(self, data, *args):
            self._open()
            host, port = args[-1][:2]
            with clock.mutex:
                if not self._name[1]:
                    self.bind(("0.0.0.0", 0))
                boxes = clock.mailboxes.get(port, ()) if host in LOCAL_HOSTS else ()
                for box in boxes if host == "255.255.255.255" else boxes[:1]:
                    if box._size + len(data) <= SOCKET_BYTES:
                        box._data.append((clock.now, (bytes(data), ("127.0.0.1", self._name[1]))))
                        box._size += len(data)
                        box._signal()
            return len(data)

        def recvfrom(self, size, flags=0):
            self._open()
            self._block(self._readable, self, self._until())
            with clock.mutex:
                self._open()
                _at, (data, address) = self._data.popleft()
                self._size -= len(data)
                return data[:size], address

        def connect(self, address):
            host, port = address[:2]
            if self._datagram:
                self._name = ("127.0.0.1", self._name[1] or next(clock.free_ports))
                self._peer_name = (host, port)
                return
            if host not in ("127.0.0.1", "localhost", "::1"):
                clock.sleep(75.0 if self._timeout is None else self._timeout)
                raise real_socket.timeout("timed out")
            with clock.mutex:
                listener = clock.ports.get(port)
                if listener is None:
                    raise ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
                far = Socket()
                _join(self, far)
                self._name, self._peer_name = ("127.0.0.1", next(clock.free_ports)), ("127.0.0.1", port)
                far._name, far._peer_name = self._peer_name, self._name
                listener._backlog.append(far)
                listener._signal()

    def _join(one, other):
        one._peer, other._peer = other, one

    def create_connection(address, timeout=None, source_address=None):
        connection = Socket()
        connection.settimeout(timeout)
        connection.connect(address)
        return connection

    def socketpair(*_args):
        pair = Socket(), Socket()
        _join(*pair)
        return pair

    def _socket(fileobj):
        return clock.sockets.get(fileobj if isinstance(fileobj, int) else fileobj.fileno())

    class Selector:
        def __init__(self):
            self._keys = {}

        def register(self, fileobj, events, data=None):
            sock = _socket(fileobj)
            if sock is None:
                raise ValueError(f"Invalid file object: {fileobj!r}")
            self._keys[sock] = real_selectors.SelectorKey(fileobj, fileobj.fileno(), events, data)
            return self._keys[sock]

        def unregister(self, fileobj):
            return self._keys.pop(_socket(fileobj))

        def get_map(self):
            return self._keys

        def select(self, timeout=None):
            until = None if timeout is None else clock.now + max(0.0, timeout)
            while True:
                with clock.mutex:
                    ready = [(key, real_selectors.EVENT_READ) for sock, key in self._keys.items() if sock._readable()]
                    if ready or until is not None and clock.now >= until:
                        return ready
                    waiter = _Waiter()
                    ends = [] if until is None else [until]
                    for sock in self._keys:
                        sock._watch.append(waiter)
                        if sock._next_at() is not None and sock._next_at() > clock.now:
                            ends.append(sock._next_at())
                clock.wait(waiter, min(ends) - clock.now if ends else None)

        def close(self):
            self._keys.clear()

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

    def select(readers, writers, errors, timeout=None):
        if not all(_socket(sock) for sock in (*readers, *writers, *errors)):
            return real_select.select(readers, writers, errors, timeout)
        writable = [sock for sock in writers if _socket(sock)._writable()]
        selector = Selector()
        for sock in readers:
            selector.register(sock, real_selectors.EVENT_READ)
        return [key.fileobj for key, _mask in selector.select(0 if writable else timeout)], writable, []

    def namespace(module, **changes):
        return types.SimpleNamespace(**{**vars(module), **changes})

    return {
        "time": namespace(real_time, monotonic=clock.monotonic, perf_counter=clock.monotonic, sleep=clock.sleep,
                          time=lambda: clock.epoch + clock.now, monotonic_ns=lambda: int(clock.now * 1e9),
                          perf_counter_ns=lambda: int(clock.now * 1e9),
                          time_ns=lambda: int((clock.epoch + clock.now) * 1e9)),
        "threading": namespace(real_threading, RLock=RLock, Lock=Lock, Condition=Condition, Event=Event,
                               Semaphore=Semaphore, BoundedSemaphore=Semaphore, Thread=Thread, Timer=Timer),
        "socket": namespace(real_socket, socket=Socket, create_connection=create_connection, socketpair=socketpair),
        "select": namespace(real_select, select=select),
        "selectors": namespace(real_selectors, DefaultSelector=Selector),
        "queue": namespace(real_queue, Queue=Queue, SimpleQueue=Queue, PriorityQueue=PriorityQueue),
    }


def _functions(module):
    for value in list(vars(module).values()):
        if isinstance(value, types.FunctionType):
            yield value
        elif isinstance(value, type) and value.__module__ == module.__name__:
            for member in vars(value).values():
                member = getattr(member, "__func__", member)
                if isinstance(member, types.FunctionType):
                    yield member


class _Later(importlib.abc.MetaPathFinder):

    def __init__(self, keep):
        self._keep = keep

    def find_spec(self, name, path, target=None):
        if not name.startswith("core."):
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path, target)
        if spec is not None and spec.loader is not None:
            run = spec.loader.exec_module

            def exec_module(module):
                run(module)
                self._keep(module)

            spec.loader.exec_module = exec_module
        return spec


def install(test, *others):
    clock = Clock()
    made_up = _modules(clock)
    swaps = [(real, made_up[name]) for name, real in _NAMES.items()]
    swaps += [(getattr(_NAMES[name], attribute), getattr(made_up[name], attribute))
              for name, attributes in _ATTRIBUTES.items() for attribute in attributes]
    test.addCleanup(clock.close)

    def keep(module):
        for name, value in list(vars(module).items()):
            if _swapped(value, swaps) is not value:
                setattr(module, name, _swapped(value, swaps))
                test.addCleanup(setattr, module, name, value)
        if hasattr(module, "_mac_audio_wait"):
            test.addCleanup(setattr, module, "_mac_audio_wait", module._mac_audio_wait)
            module._mac_audio_wait = lambda stop: stop.wait
        for function in set(_functions(module)):
            for cell in function.__closure__ or ():
                before = _contents(cell)
                if _swapped(before, swaps) is not before:
                    cell.cell_contents = _swapped(before, swaps)
                    test.addCleanup(setattr, cell, "cell_contents", before)
            if any(_swapped(value, swaps) is not value for value in function.__defaults__ or ()):
                test.addCleanup(setattr, function, "__defaults__", function.__defaults__)
                function.__defaults__ = tuple(_swapped(value, swaps) for value in function.__defaults__)
            if any(_swapped(value, swaps) is not value for value in (function.__kwdefaults__ or {}).values()):
                test.addCleanup(setattr, function, "__kwdefaults__", function.__kwdefaults__)
                function.__kwdefaults__ = {name: _swapped(value, swaps)
                                           for name, value in function.__kwdefaults__.items()}

    for module in {module for name, module in list(sys.modules.items())
                   if module is not None and name.startswith("core.") and name != __name__} | {
                       concurrent.futures._base, concurrent.futures.thread} | also | set(others):
        keep(module)
    later = _Later(keep)
    sys.meta_path.insert(0, later)
    test.addCleanup(sys.meta_path.remove, later)
    return clock


def each_test(case):
    set_up = case.setUp

    def setUp(self):
        if getattr(self, "made_up_clock", None) is None:
            self.made_up_clock = install(self, sys.modules[case.__module__])
        set_up(self)

    case.setUp = setUp
    return case


def _swapped(value, swaps):
    return next((made_up for real, made_up in swaps if value is real), value)


def _contents(cell):
    try:
        return cell.cell_contents
    except ValueError:
        return None
