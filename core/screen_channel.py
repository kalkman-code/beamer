"""Fresh paired TCP envelope for the existing encrypted video packets."""

import base64
import queue
import re
import select
import socket
import threading
import time

from core import protocol
from core.video_wire import MAX_PACKET

TIMEOUT = 3.
MAX_BODY = 270336
DIRECTIONS = frozenset(('phone-to-computer', 'computer-to-phone'))


def valid_request(request):
    return (type(request) is dict and set(request) == {'stream', 'direction'}
        and request['direction'] == 'computer-to-phone'
        and type(request['stream']) is str
        and re.fullmatch('[0-9a-f]{32}', request['stream']) is not None
        and request['stream'] != '0' * 32)


def message(kind, stream, direction, **fields):
    if direction not in DIRECTIONS:
        raise ValueError('invalid screen direction')
    return dict(type='phone_screen', data=dict(kind=kind, stream=stream,
        direction=direction, **fields))


class ScreenChannel:
    def __init__(self, sock, session, stream, direction):
        self.sock, self.session = sock, session
        self.stream, self.direction = stream, direction

    @classmethod
    def accept(cls, sock, token, stream, direction):
        session = protocol.LinkSession(token, protocol.ROLE_RESPONDER)
        session.accept_preamble(protocol.recv_link_preamble(sock, time.monotonic() + TIMEOUT))
        sock.sendall(session.preamble())
        channel = cls(sock, session, stream, direction)
        if channel.receive() != message('start', stream, direction):
            raise ValueError('screen grant or direction mismatch')
        channel.send(message('accepted', stream, direction))
        return channel

    def receive(self, max_body=MAX_BODY):
        value = self.session.open(protocol.recv_frame(self.sock, max_body,
            time.monotonic() + TIMEOUT))
        data = value.get('data')
        if (value.get('type') != 'phone_screen' or not isinstance(data, dict)
                or data.get('stream') != self.stream or data.get('direction') != self.direction):
            raise ValueError('foreign screen channel')
        return value

    def send(self, value):
        protocol.send_msg(self.sock, self.session, value)


class ScreenPacketListener:
    """A bounded sendto adapter; only the worker writes the outer TCP connection."""

    def __init__(self, host, peer_host, token, stream, alive, *, on_ink=None):
        if not valid_request(dict(stream=stream, direction='computer-to-phone')):
            raise ValueError('invalid screen grant')
        self.stream, self.peer_host, self.alive = stream, peer_host, alive
        self._on_ink, self._control_pending = on_ink, None
        self._token = token
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._listener.bind((host, 0))
            self._listener.listen(1)
            self._listener.settimeout(.05)
        except OSError:
            self._listener.close()
            raise
        self._address = self._listener.getsockname()
        self._socket = None
        self._packets = queue.Queue(maxsize=256)
        self._closed, self._ready = threading.Event(), threading.Event()
        self._worker = threading.Thread(target=self._run, name='Beamer-screen-channel', daemon=True)
        self._worker.start()

    @property
    def closed(self):
        return self._closed.is_set()

    def getsockname(self):
        return self._address

    def gettimeout(self):
        return 0

    def sendto(self, packet, address):
        if self.closed or not self.alive():
            raise OSError('screen channel closed')
        if address[0] != self.peer_host:
            raise ValueError('foreign screen destination')
        if type(packet) is not bytes or not 0 < len(packet) <= MAX_PACKET:
            raise ValueError('invalid video packet')
        if not self._ready.is_set():
            raise BlockingIOError('screen channel connecting')
        try:
            self._packets.put_nowait((time.monotonic() + .15, packet, None))
        except queue.Full:
            raise BlockingIOError('screen channel full') from None
        return len(packet)

    def ink_state(self, still, status, *, current, **fields):
        if self.closed or not self.alive():
            return False
        try:
            self._packets.put_nowait((time.monotonic() + 3.,
                message('ink_state', self.stream, 'computer-to-phone', still=still, status=status, **fields), current))
            return True
        except queue.Full:
            return False

    def _run(self):
        try:
            deadline = time.monotonic() + 30.
            while not self.closed and self.alive() and time.monotonic() < deadline:
                try:
                    sock, address = self._listener.accept()
                    break
                except socket.timeout:
                    continue
            else:
                return
            self._socket = sock
            self._listener.close()
            sock.settimeout(TIMEOUT)
            if address[0] != self.peer_host or self.closed or not self.alive():
                return
            channel = ScreenChannel.accept(sock, self._token, self.stream, 'computer-to-phone')
            self._token = None
            self._ready.set()
            while not self.closed and self.alive():
                if select.select([sock], [], [], 0)[0]:
                    from core import pocket_ink
                    value = channel.receive(pocket_ink.MAX_CONTROL_BYTES + 24)
                    if (self._on_ink is None or pocket_ink.read(value) is None
                            or self._control_pending is not None and not self._control_pending.done()):
                        raise ValueError('unavailable or busy Pocket ink channel')
                    self._control_pending = self._on_ink(value)
                try:
                    deadline, packet, current = self._packets.get(timeout=.05)
                except queue.Empty:
                    continue
                if not self.alive():
                    return
                if time.monotonic() < deadline and (current is None or current()):
                    channel.send(packet if isinstance(packet, dict) else
                        message('packet', self.stream, 'computer-to-phone',
                            payload=base64.b64encode(packet).decode('ascii')))
        except (OSError, ValueError, RuntimeError, protocol.ProtocolError, protocol.ConnectionClosed):
            pass
        finally:
            self.close()

    def close(self):
        self._closed.set()
        self._token = None
        for sock in (self._socket, self._listener):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()
        while True:
            try:
                self._packets.get_nowait()
            except queue.Empty:
                break
        if self._worker is not threading.current_thread():
            self._worker.join(TIMEOUT + .2)
