from dataclasses import dataclass
import errno
import socket
import struct
import threading
import time

from . import pairing
from .secure_desktop import SECURE_PORT, _remote_source
from .secure_enrolment import DriverApproval, ServiceApproval


WAITING, COMPARE, CONFIRMED, DONE, FAILED = "waiting", "compare", "confirmed", "done", "failed"
CANCELLED, EXPIRED, REFUSED, UNAVAILABLE, STORE = "cancelled", "expired", "refused", "unavailable", "store"
LISTEN_SECONDS = 300.0
OFFER_SECONDS = 4.0
CONNECT_SECONDS = 3.0
RETRY_SECONDS = 1.0
POLL_SECONDS = 0.1
_HEADER = struct.Struct(">cH")
_OFFER, _STEP, _GRANT, _RECEIPT, _ACTIVE = b"O", b"S", b"G", b"R", b"A"


@dataclass(frozen=True)
class View:
    state: str
    digits: str = ""
    attempt: str = ""
    reason: str = ""


class _Ended(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class _NotReady(Exception):
    pass


class _Wire:
    def __init__(self, sock):
        self._sock = sock
        self._buffer = bytearray()

    def send(self, kind, data):
        self._sock.settimeout(CONNECT_SECONDS)
        self._sock.sendall(_HEADER.pack(kind, len(data)) + data)

    def take(self, wait):
        found = self._frame()
        if found is not None:
            return found
        self._sock.settimeout(wait)
        try:
            data = self._sock.recv(4096)
        except TimeoutError:
            return None
        if not data:
            raise ConnectionResetError(errno.ECONNRESET, "closed")
        self._buffer += data
        return self._frame()

    def _frame(self):
        if len(self._buffer) < _HEADER.size:
            return None
        kind, size = _HEADER.unpack_from(self._buffer)
        if kind not in (_OFFER, _STEP, _GRANT, _RECEIPT, _ACTIVE) or size > pairing.MAX_DATAGRAM_BYTES:
            raise ValueError("invalid approval message")
        end = _HEADER.size + size
        if len(self._buffer) < end:
            return None
        data = bytes(self._buffer[_HEADER.size:end])
        del self._buffer[:end]
        return kind, data


class _Side:
    def __init__(self):
        self._lock = threading.Lock()
        self._view = View(WAITING)
        self._answer = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._guarded, name="Beamer-secure-approval", daemon=True)

    def view(self):
        with self._lock:
            return self._view

    def start(self):
        self._thread.start()

    def join(self, timeout=None):
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def cancel(self):
        self._stop.set()

    def approve(self, view):
        with self._lock:
            if self._view.state == COMPARE and view == self._view:
                self._answer = view.digits, view.attempt
                self._view = View(CONFIRMED, view.digits, view.attempt)

    def _show(self, state, **fields):
        with self._lock:
            self._view = View(state, **fields)

    def _guarded(self):
        try:
            self._run()
            self._show(DONE)
        except _Ended as ended:
            self._show(FAILED, reason=ended.reason)
        except Exception:
            self._show(FAILED, reason=REFUSED)

    def _check(self):
        if self._stop.is_set():
            raise _Ended(CANCELLED)

    def _take_offer(self, wire):
        deadline = time.monotonic() + OFFER_SECONDS
        while time.monotonic() < deadline:
            self._check()
            found = wire.take(POLL_SECONDS)
            if found is not None:
                if found[0] != _OFFER:
                    raise _NotReady()
                return found[1]
        raise _NotReady()

    def _converse(self, wire, approval, deal):
        sent, asked = set(), False
        try:
            while True:
                self._check()
                comparison = approval.comparison
                if comparison is not None and not asked:
                    asked = True
                    self._show(COMPARE, digits=comparison[0], attempt=comparison[1])
                with self._lock:
                    answer, self._answer = self._answer, None
                if answer is not None:
                    approval.confirm(*answer)
                messages = approval.messages()
                if not approval.active:
                    raise _Ended(EXPIRED)
                for message in messages:
                    if message not in sent:
                        sent.add(message)
                        wire.send(_STEP, message)
                if deal(None, None):
                    return
                found = wire.take(POLL_SECONDS)
                if found is None:
                    continue
                kind, data = found
                if kind == _STEP:
                    approval.receive(data)
                elif deal(kind, data):
                    return
        except OSError:
            raise _Ended(REFUSED) from None
        finally:
            approval.cancel()


class ServiceSide(_Side):
    def __init__(self, pair, commit, *, port=SECURE_PORT, listen_seconds=LISTEN_SECONDS, remote=_remote_source):
        super().__init__()
        self._pair = pair
        self._commit = commit
        self._remote = remote
        self._listen_seconds = listen_seconds
        self.result = None
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if exclusive is not None:
                self._listener.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            self._listener.bind(("0.0.0.0", port))
            self._listener.listen(4)
        except OSError:
            self._listener.close()
            raise
        self.port = self._listener.getsockname()[1]

    def _run(self):
        try:
            deadline = time.monotonic() + self._listen_seconds
            self._listener.settimeout(POLL_SECONDS)
            while time.monotonic() < deadline:
                self._check()
                try:
                    sock, address = self._listener.accept()
                except TimeoutError:
                    continue
                with sock:
                    if self._remote(address[0]) is not True:
                        continue
                    if self._attempt(_Wire(sock)):
                        return
            raise _Ended(EXPIRED)
        finally:
            self._listener.close()

    def _attempt(self, wire):
        approval = ServiceApproval(self._pair)
        try:
            wire.send(_OFFER, approval.offer())
            offer = self._take_offer(wire)
        except (OSError, ValueError, _NotReady):
            approval.cancel()
            return False
        approval.select(offer)
        issued = False

        def deal(kind, data):
            nonlocal issued
            if kind is None:
                if approval.ready and not issued:
                    issued = True
                    wire.send(_GRANT, approval.issue())
                return False
            if kind != _RECEIPT or not issued:
                raise _Ended(REFUSED)

            def commit(grant):
                self._check()
                self.result = self._commit(grant)

            active = approval.finish(data, commit)
            try:
                wire.send(_ACTIVE, active)
            except OSError:
                pass
            return True

        self._converse(wire, approval, deal)
        return True


class DriverSide(_Side):
    def __init__(self, pair, host, store, *, port=SECURE_PORT, listen_seconds=LISTEN_SECONDS,
                 connect=socket.create_connection):
        super().__init__()
        self._pair = pair
        self._target = host, port
        self._store = store
        self._listen_seconds = listen_seconds
        self._connect = connect

    def _run(self):
        deadline = time.monotonic() + self._listen_seconds
        while time.monotonic() < deadline:
            self._check()
            try:
                with self._connect(self._target, timeout=CONNECT_SECONDS) as sock:
                    wire = _Wire(sock)
                    offer = self._take_offer(wire)
                    self._attempt(wire, offer)
                    return
            except (OSError, ValueError, _NotReady):
                self._stop.wait(RETRY_SECONDS)
        raise _Ended(UNAVAILABLE)

    def _attempt(self, wire, offer):
        approval = DriverApproval(self._pair)

        def deal(kind, data):
            if kind is None:
                return False
            if kind == _GRANT:
                try:
                    receipt = approval.accept(data, self._store)
                except OSError:
                    raise _Ended(STORE) from None
                wire.send(_RECEIPT, receipt)
                return False
            if kind != _ACTIVE:
                raise _Ended(REFUSED)
            try:
                approval.complete(data, self._store)
            except OSError:
                raise _Ended(STORE) from None
            return True

        try:
            own = approval.offer()
            approval.select(offer)
            wire.send(_OFFER, own)
            self._converse(wire, approval, deal)
        except _Ended:
            raise
        except Exception:
            raise _Ended(REFUSED) from None
        finally:
            try:
                approval.abandon(self._store)
            except OSError:
                raise _Ended(STORE) from None
