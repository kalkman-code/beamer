import socket
import socketserver
import selectors
import threading
import time
import os
from pathlib import Path

from core import quit_reason, shell_send
from core.i18n import tr


def _handle_instance_request(request, _client_address, server):
    request.settimeout(3.0)
    try:
        with request.makefile("rb") as stream:
            raw = stream.readline(shell_send.MAX_FRAME + 1)
        if raw == b"activate\n":
            server.activate()
            return
        if not raw.endswith(b"\n") or len(raw) > shell_send.MAX_FRAME:
            response = dict(ok=False, error=tr("Invalid Beam to request."))
        else:
            payload = shell_send.read_request(raw)
            if payload.get('op') == 'quit':
                allowed = server.quit is not None and payload.get('pid', os.getpid()) == os.getpid()
                peer_pid = quit_reason.unix_peer_pid(request) if allowed else None
                if peer_pid is None and allowed:
                    caller = payload.get('caller_pid')
                    if isinstance(caller, int) and not isinstance(caller, bool) and caller > 0:
                        peer_pid = caller
                response = dict(ok=allowed, pid=os.getpid())
                request.sendall(shell_send.encode_response(response))
                if allowed:
                    quit_reason.record("instance-pipe", source=quit_reason.peer_pid_source(peer_pid))
                    server.quit()
                return
            if server.shell_request is None:
                response = dict(ok=False, error=tr("Beam to is unavailable in this version of Beamer."))
            else:
                response = server.shell_request(payload)
        request.sendall(shell_send.encode_response(response))
    except (OSError, ValueError, RuntimeError):
        try:
            request.sendall(shell_send.encode_response(dict(
                ok=False, error=tr("Beamer is busy. Try again in a moment."))))
        except OSError:
            pass


class InstanceSignalServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, path: Path, activate, shell_request=None, *, quit=None):
        self.path = Path(path)
        self.activate = activate
        self.shell_request = shell_request
        self.quit = quit
        self._slots = threading.BoundedSemaphore(8)
        self._lifecycle_lock = threading.Lock()
        self._serve_done = threading.Event()
        self._serve_done.set()
        self._stop_serving = threading.Event()
        self._serving_thread = None
        self._closed = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.unlink(missing_ok=True)
        super().__init__(str(self.path), _handle_instance_request)
        try:
            self.path.chmod(0o600)
            self._wake_read, self._wake_write = socket.socketpair()
            self._wake_write.setblocking(False)
        except BaseException:
            for wake in (getattr(self, '_wake_read', None), getattr(self, '_wake_write', None)):
                if wake is not None:
                    wake.close()
            self.server_close()
            self.path.unlink(missing_ok=True)
            raise

    def serve_forever(self, poll_interval=None):
        with self._lifecycle_lock:
            if self._closed or self._stop_serving.is_set():
                return
            if self._serving_thread is not None:
                raise RuntimeError('Instance listener is already running')
            self._serving_thread = threading.current_thread()
            self._serve_done.clear()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(self, selectors.EVENT_READ)
                selector.register(self._wake_read, selectors.EVENT_READ)
                while not self._stop_serving.is_set():
                    ready = selector.select()
                    if self._stop_serving.is_set():
                        break
                    for key, _events in ready:
                        if key.fileobj is self:
                            self._handle_request_noblock()
                    self.service_actions()
        finally:
            with self._lifecycle_lock:
                self._serving_thread = None
                self._serve_done.set()

    def shutdown(self):
        with self._lifecycle_lock:
            self._stop_serving.set()
            worker = self._serving_thread
            if worker is not None:
                try:
                    self._wake_write.send(b'\0')
                except OSError:
                    pass
        if worker is not None and worker is not threading.current_thread():
            self._serve_done.wait()

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def close(self):
        self.shutdown()
        with self._lifecycle_lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.server_close()
            finally:
                self._wake_read.close()
                self._wake_write.close()
                self.path.unlink(missing_ok=True)


def request_running_instance(path: Path, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            client.connect(str(path))
            client.sendall(b"activate\n")
            return True
        except (FileNotFoundError, ConnectionRefusedError):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        finally:
            client.close()


def instance_socket_path() -> Path:
    return Path.home() / "Library" / "Application Support" / "Beamer" / "Beamer.sock"


def pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def wait_for_pid_exit(pid: int, timeout: float = 5.0) -> bool:
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return True
    deadline = time.monotonic() + timeout
    while pid_alive(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def request_running_quit(path: Path, timeout: float = 5.0, *, pid=None) -> bool:
    """Request normal teardown; never activate or start an application."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        try:
            client.connect(str(path))
            payload = dict(version=1, op='quit')
            if pid is not None:
                payload['pid'] = pid
            client.sendall(shell_send.encode_response(payload))
            with client.makefile('rb') as stream:
                response = shell_send.read_request(stream.readline(shell_send.MAX_FRAME + 1))
            return response.get('ok') is True
        except (FileNotFoundError, ConnectionRefusedError):
            return True if pid is None else not pid_alive(pid)
        except (OSError, ValueError):
            return False
