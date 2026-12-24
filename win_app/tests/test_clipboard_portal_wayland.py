"""Pop!_OS COSMIC and Wayland clipboard fallback tests (Issue #32).

Exercises the real Wayland wire protocol (`ext_data_control_manager_v1` and
`zwlr_data_control_manager_v1`) over a Unix socket pair, the `wl-copy`/`wl-paste` CLI fallback,
and the Flatpak Readiness diagnostic without requiring a real Wayland compositor or Qt."""

import array
import io
import os
import select
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import clipboard_portal
import desktop_portal
import inject_portal
import platform_parts
import portal
from core.tests.test_clipboard import _png_with_padding
from core.tests import waiting
from portal_fakes import FakeBus, FakeDevice, FakeEi, wait_for

SESSION = "/org/freedesktop/portal/desktop/session/1_42/cosmic"


def _wl_packet(obj: int, opcode: int, body: bytes = b"") -> bytes:
    size = len(body) + 8
    return struct.pack("=II", obj, (size << 16) | opcode) + body


def _wl_str(value: str) -> bytes:
    return clipboard_portal._wl_string(value)


class FakeWaylandDataControlCompositor:
    """Minimal Wayland compositor speaking `wl_display`, `wl_registry`, `wl_seat` and
    `ext_data_control_manager_v1` or `zwlr_data_control_manager_v1` over a Unix socket pair."""

    def __init__(self, managers=(clipboard_portal.EXT_DATA_CONTROL_MANAGER,)) -> None:
        self.managers = tuple(managers)
        self.server_sock, self.client_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._buffer = b""
        self._fds = []
        self._next_server_id = 0xFF000001

        self.registry_id = None
        self.seat_id = None
        self.manager_id = None
        self.bound_manager = None
        self.device_id = None
        self.client_sources = {}      # source_id -> list[str]
        self.active_source = None
        self.server_offers = {}       # offer_id -> dict[str, bytes]
        self.receive_requests = []    # list[(offer_id, mime)]
        self.destroyed_offers = set()
        self.destroyed_sources = set()
        self.device_destroyed = False
        self.manager_destroyed = False

        self._thread = threading.Thread(target=self._run, name="Fake-Wayland-Compositor", daemon=True)
        self._thread.start()

    def connect(self) -> socket.socket:
        return self.client_sock

    def _send(self, obj: int, opcode: int, body: bytes = b"", fd=None) -> None:
        packet = _wl_packet(obj, opcode, body)
        if fd is None:
            self.server_sock.sendall(packet)
            return
        sent = self.server_sock.sendmsg(
            [packet],
            [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))],
        )
        if sent < len(packet):
            self.server_sock.sendall(packet[sent:])

    def _run(self) -> None:
        try:
            while not self._stopping.is_set():
                ready, _, _ = select.select([self.server_sock], [], [], 0.05)
                if not ready:
                    continue
                cmsg_space = socket.CMSG_SPACE(32 * array.array("i").itemsize)
                try:
                    data, ancdata, _flags, _addr = self.server_sock.recvmsg(65536, cmsg_space)
                except OSError:
                    break
                for level, kind, raw in ancdata:
                    if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                        fds = array.array("i")
                        fds.frombytes(raw[:len(raw) - (len(raw) % fds.itemsize)])
                        self._fds.extend(fds)
                if not data:
                    break
                self._buffer += data
                self._process()
        finally:
            for fd in self._fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            self._fds.clear()
            try:
                self.server_sock.close()
            except OSError:
                pass

    def _process(self) -> None:
        while len(self._buffer) >= 8:
            obj, word = struct.unpack_from("=II", self._buffer)
            size, opcode = word >> 16, word & 0xFFFF
            if len(self._buffer) < size:
                return
            body, self._buffer = self._buffer[8:size], self._buffer[size:]
            self._handle(obj, opcode, body)

    def _handle(self, obj: int, opcode: int, body: bytes) -> None:
        with self._lock:
            if obj == 1 and opcode == 0:  # wl_display.sync
                (cb_id,) = struct.unpack_from("=I", body)
                self._send(cb_id, 0, struct.pack("=I", 1))
                return
            if obj == 1 and opcode == 1:  # wl_display.get_registry
                (self.registry_id,) = struct.unpack_from("=I", body)
                globals_list = [(1, "wl_seat", 1)]
                for idx, iface in enumerate(self.managers, start=2):
                    globals_list.append((idx, iface, 1))
                for name, iface, version in globals_list:
                    self._send(self.registry_id, 0,
                               struct.pack("=I", name) + _wl_str(iface) + struct.pack("=I", version))
                return
            if obj == self.registry_id and opcode == 0:  # wl_registry.bind
                (name,) = struct.unpack_from("=I", body, 0)
                iface, offset = clipboard_portal._wl_read_string(body, 4)
                _version, new_id = struct.unpack_from("=II", body, offset)
                if iface == "wl_seat":
                    self.seat_id = new_id
                elif iface in self.managers:
                    self.manager_id = new_id
                    self.bound_manager = iface
                return
            if obj == self.manager_id:
                if opcode == 0:  # create_data_source(id)
                    (source_id,) = struct.unpack_from("=I", body)
                    self.client_sources[source_id] = []
                elif opcode == 1:  # get_data_device(id, seat)
                    device_id, _seat = struct.unpack_from("=II", body)
                    self.device_id = device_id
                elif opcode == 2:  # destroy
                    self.manager_destroyed = True
                return
            if obj == self.device_id:
                if opcode == 0:  # set_selection(source)
                    (source_id,) = struct.unpack_from("=I", body)
                    old = self.active_source
                    if old is not None and old != source_id and old not in self.destroyed_sources:
                        self._send(old, 1)  # cancelled
                    self.active_source = source_id or None
                    if source_id:
                        # Compositors echo the client's own selection back to its data_device.
                        mimes = list(self.client_sources.get(source_id, ()))
                        offer_id = self._next_server_id
                        self._next_server_id += 1
                        self.server_offers[offer_id] = {}
                        self._send(self.device_id, 0, struct.pack("=I", offer_id))
                        for mime in mimes:
                            self._send(offer_id, 0, _wl_str(mime))
                        self._send(self.device_id, 1, struct.pack("=I", offer_id))
                elif opcode == 1:  # destroy
                    self.device_destroyed = True
                return
            if obj in self.client_sources:
                if opcode == 0:  # offer(mime)
                    mime, _ = clipboard_portal._wl_read_string(body, 0)
                    self.client_sources[obj].append(mime)
                elif opcode == 1:  # destroy
                    self.destroyed_sources.add(obj)
                return
            if obj in self.server_offers:
                if opcode == 0:  # receive(mime, fd)
                    mime, _ = clipboard_portal._wl_read_string(body, 0)
                    fd = self._fds.pop(0)
                    self.receive_requests.append((obj, mime))
                    payload = self.server_offers[obj].get(mime, b"")
                    threading.Thread(
                        target=self._write_fd,
                        args=(fd, payload),
                        daemon=True,
                    ).start()
                elif opcode == 1:  # destroy
                    self.destroyed_offers.add(obj)
                return

    @staticmethod
    def _write_fd(fd: int, data: bytes) -> None:
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def publish_external(self, payloads: dict) -> int:
        """Simulate another Wayland application copying `payloads` ({mime: bytes})."""
        with self._lock:
            if self.active_source is not None and self.active_source not in self.destroyed_sources:
                self._send(self.active_source, 1)  # source.cancelled
                self.active_source = None
            offer_id = self._next_server_id
            self._next_server_id += 1
            self.server_offers[offer_id] = dict(payloads)
            self._send(self.device_id, 0, struct.pack("=I", offer_id))
            for mime in payloads:
                self._send(offer_id, 0, _wl_str(mime))
            self._send(self.device_id, 1, struct.pack("=I", offer_id))
            return offer_id

    def publish_primary(self, mimes: list) -> int:
        with self._lock:
            offer_id = self._next_server_id
            self._next_server_id += 1
            self.server_offers[offer_id] = {}
            self._send(self.device_id, 0, struct.pack("=I", offer_id))
            for mime in mimes:
                self._send(offer_id, 0, _wl_str(mime))
            self._send(self.device_id, 3, struct.pack("=I", offer_id))
            return offer_id

    def publish_clear(self) -> None:
        with self._lock:
            if self.active_source is not None and self.active_source not in self.destroyed_sources:
                self._send(self.active_source, 1)
                self.active_source = None
            self._send(self.device_id, 1, struct.pack("=I", 0))

    def finish_device(self) -> None:
        with self._lock:
            self._send(self.device_id, 2)

    def paste_from_client(self, mime: str, *, source_id=None) -> bytes:
        """Simulate another Wayland application pasting `mime` from Beamer's active source."""
        if source_id is None:
            wait_for(lambda: self.active_source is not None, what="active client data source")
        else:
            wait_for(lambda: self.active_source == source_id, what=f"client data source {source_id}")
        read_fd, write_fd = os.pipe()
        with self._lock:
            target = self.active_source if source_id is None else source_id
            assert target is not None, "no active client data source"
            try:
                self._send(target, 0, _wl_str(mime), fd=write_fd)
            finally:
                os.close(write_fd)
        with os.fdopen(read_fd, "rb") as stream:
            return stream.read()

    def close(self) -> None:
        self._stopping.set()
        try:
            self.server_sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._thread.join(waiting.HANG_SECONDS)
        for sock in (self.server_sock, self.client_sock):
            try:
                sock.close()
            except OSError:
                pass


class FakeKeymap:
    min_keycode, max_keycode = 8, 255

    def keysym(self, keycode, mods, group):
        return 0

    def text(self, keysym):
        return None

    def empty(self, keycode):
        return True

    def core_mods(self, mask):
        return mask


class MemoryTokens:
    def __init__(self, token="") -> None:
        self.token = token

    def read(self) -> str:
        return self.token

    def write(self, token: str) -> None:
        self.token = token


@unittest.skipIf(sys.platform == "win32", "Wayland clipboard fallback runs only on POSIX")
class ReplacedSourceTests(unittest.TestCase):
    def setUp(self):
        self.backend = clipboard_portal.WaylandDataControlBackend()
        self.backend._manager_id, self.backend._device_id = 4, 5
        ids = iter(range(100, 10000))
        self.backend._id = lambda: next(ids)
        self.backend._send = lambda *_args, **_options: None

    def paste(self, source):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.backend._received_fds.append(write_fd)
        self.backend._handle_event(source, 0, _wl_str("text/plain"))
        self.assertTrue(select.select([read_fd], [], [], 2)[0], "the paste never finished")
        return os.read(read_fd, 100)

    def test_a_paste_request_for_a_replaced_copy_does_not_break_later_pastes(self):
        self.backend.set_selection({"text/plain": b"first"})
        replaced = self.backend._source_id
        self.backend.set_selection({"text/plain": b"second"})
        self.assertEqual(self.paste(replaced), b"")
        self.assertEqual(self.paste(self.backend._source_id), b"second")
        self.assertFalse(self.backend._received_fds)

    def test_replaced_copies_are_forgotten_once_the_compositor_releases_them(self):
        for number in range(300):
            self.backend.set_selection({"text/plain": b"text"})
            if number:
                self.backend._handle_event(1, 1, struct.pack("=I", 99 + number))
        self.assertEqual(self.backend._sources, {self.backend._source_id})
        self.assertFalse(self.backend._destroyed_sources)


class CosmicWaylandClipboardFallbackTests(unittest.TestCase):
    def setUp(self):
        desktop_portal._position = None
        desktop_portal._zones = []
        desktop_portal._regions = []
        desktop_portal._captured = False
        desktop_portal._mover = None
        clipboard_portal.stop_fallback()
        clipboard_portal.forget_sync()
        platform_parts.clear_readiness_diagnostics()
        self.saved_on_diag = platform_parts.on_readiness_diagnostic
        self.saved_data_factory = clipboard_portal._data_control_factory
        self.saved_wl_factory = clipboard_portal._wl_clipboard_factory
        self.saved_remote = inject_portal._remote
        self.saved_on_problem = inject_portal.on_problem
        self.saved_on_permission = inject_portal.on_permission
        self.problems = []
        self.permissions = []
        inject_portal.on_problem = self.problems.append
        inject_portal.on_permission = lambda status, detail="", retryable=False: self.permissions.append(
            (status, detail, retryable)
        )

    def tearDown(self):
        clipboard_portal.stop_fallback()
        clipboard_portal.forget_sync()
        if inject_portal._remote is not None and inject_portal._remote is not self.saved_remote:
            inject_portal._remote.stop()
        inject_portal._remote = self.saved_remote
        inject_portal.on_problem = self.saved_on_problem
        inject_portal.on_permission = self.saved_on_permission
        clipboard_portal._data_control_factory = self.saved_data_factory
        clipboard_portal._wl_clipboard_factory = self.saved_wl_factory
        platform_parts.on_readiness_diagnostic = self.saved_on_diag
        platform_parts.clear_readiness_diagnostics()

    def _start_remote_without_portal_clipboard(self, *, fail_request=True):
        bus = FakeBus(versions={inject_portal.INTERFACE: 2})
        bus.answers["CreateSession"] = (0, {"session_handle": SESSION})
        if fail_request:
            bus.failures["RequestClipboard"] = portal.PortalError("No such interface org.freedesktop.portal.Clipboard")
        bus.answers["Start"] = (0, {"devices": 3, "restore_token": "tok"})
        bus.returns["ConnectToEIS"] = (99,)
        ei = FakeEi()
        remote = inject_portal.Remote(
            connect=lambda: bus,
            ei=lambda fd: ei,
            tokens=MemoryTokens("old"),
            keymap=lambda text: FakeKeymap(),
        )
        inject_portal._remote = remote
        remote.start()
        wait_for(remote.ready.is_set, what="RemoteDesktop session without portal clipboard")
        return remote, bus, ei

    def test_unsandboxed_ext_data_control_reads_writes_text_and_png_and_stops_cleanly(self):
        compositor = FakeWaylandDataControlCompositor(managers=(clipboard_portal.EXT_DATA_CONTROL_MANAGER,))
        self.addCleanup(compositor.close)
        clipboard_portal._data_control_factory = lambda: clipboard_portal.WaylandDataControlBackend(
            connect=compositor.connect
        )
        clipboard_portal._wl_clipboard_factory = None
        png = _png_with_padding(0)

        with mock.patch.object(platform_parts, "is_flatpak_sandbox", return_value=False):
            remote, _bus, _ei = self._start_remote_without_portal_clipboard(fail_request=True)
            self.assertFalse(remote.clipboard_enabled)
            self.assertEqual(clipboard_portal.active_backend_name(), clipboard_portal.EXT_DATA_CONTROL_MANAGER)
            self.assertIsNone(platform_parts.clipboard_readiness())
            self.assertEqual(compositor.bound_manager, clipboard_portal.EXT_DATA_CONTROL_MANAGER)

            # Read UTF-8 text and PNG copied by another Wayland app.
            before = clipboard_portal.change_stamp()
            compositor.publish_external({
                "text/plain;charset=utf-8": "héllo 🌍\r\nline 2".encode("utf-8"),
                "image/png": png,
            })
            wait_for(lambda: clipboard_portal.change_stamp() != before, what="external data-control copy")
            self.assertEqual(clipboard_portal.changed_contents(), ("héllo 🌍\nline 2", png))
            self.assertEqual(clipboard_portal.changed_contents(), (None, None))
            self.assertEqual(clipboard_portal.get_contents(), ("héllo 🌍\nline 2", png))

            # Write UTF-8 text and PNG from Beamer; compositor echo must not trigger a re-send.
            stamp_before_write = clipboard_portal.change_stamp()
            self.assertTrue(clipboard_portal.set_contents("from Windows — café\r\nnext", png))
            written_stamp = clipboard_portal.write_stamp()
            self.assertGreater(written_stamp, stamp_before_write)
            self.assertEqual(clipboard_portal.change_stamp(), written_stamp)
            wait_for(lambda: compositor.active_source is not None, what="Beamer data source")
            self.assertEqual(compositor.paste_from_client("text/plain;charset=utf-8"),
                             "from Windows — café\nnext".encode("utf-8"))
            self.assertEqual(compositor.paste_from_client("image/png"), png)
            self.assertEqual(clipboard_portal.changed_contents(), (None, None))

            # Subsequent external copy advances stamp past write_stamp and is read cleanly.
            compositor.publish_external({"text/plain": b"copied after write"})
            wait_for(lambda: clipboard_portal.change_stamp() > written_stamp, what="copy after write")
            self.assertEqual(clipboard_portal.write_stamp(), written_stamp)
            self.assertEqual(clipboard_portal.changed_contents(), ("copied after write", None))

            # Stopping the remote session tears down the data-control backend cleanly.
            backend = clipboard_portal._fallback
            remote.stop()
            self.assertIsNone(clipboard_portal._fallback)
            self.assertFalse(backend._thread.is_alive())
            self.assertEqual(clipboard_portal.active_backend_name(), "unavailable")
            self.assertIsNone(clipboard_portal.change_stamp())
            wait_for(lambda: compositor.device_destroyed and compositor.manager_destroyed,
                     what="Wayland data-control objects destroyed")

    def test_unsandboxed_zwlr_data_control_fallback_when_ext_is_absent(self):
        compositor = FakeWaylandDataControlCompositor(managers=(clipboard_portal.WLR_DATA_CONTROL_MANAGER,))
        self.addCleanup(compositor.close)
        clipboard_portal._data_control_factory = lambda: clipboard_portal.WaylandDataControlBackend(
            connect=compositor.connect
        )
        clipboard_portal._wl_clipboard_factory = None

        with mock.patch.object(platform_parts, "is_flatpak_sandbox", return_value=False):
            remote, _bus, _ei = self._start_remote_without_portal_clipboard(fail_request=False)
            self.assertEqual(clipboard_portal.active_backend_name(), clipboard_portal.WLR_DATA_CONTROL_MANAGER)
            self.assertEqual(compositor.bound_manager, clipboard_portal.WLR_DATA_CONTROL_MANAGER)
            before = clipboard_portal.change_stamp()
            compositor.publish_external({"text/plain;charset=utf-8": "zwlr UTF-8 ✓".encode("utf-8")})
            wait_for(lambda: clipboard_portal.change_stamp() != before, what="zwlr external copy")
            self.assertEqual(clipboard_portal.get_contents(), ("zwlr UTF-8 ✓", None))
            self.assertTrue(clipboard_portal.set_contents("reply via zwlr", None))
            self.assertEqual(compositor.paste_from_client("text/plain;charset=utf-8"), b"reply via zwlr")
            remote.stop()

    def test_unsandboxed_data_control_preserves_uri_list_privacy_and_ignores_primary(self):
        compositor = FakeWaylandDataControlCompositor(managers=(clipboard_portal.EXT_DATA_CONTROL_MANAGER,))
        self.addCleanup(compositor.close)
        clipboard_portal._data_control_factory = lambda: clipboard_portal.WaylandDataControlBackend(
            connect=compositor.connect
        )
        clipboard_portal._wl_clipboard_factory = None
        png = _png_with_padding(0)

        with mock.patch.object(platform_parts, "is_flatpak_sandbox", return_value=False):
            remote, _bus, _ei = self._start_remote_without_portal_clipboard(fail_request=True)

            # Primary (middle-click) selection must be destroyed and never move the clipboard stamp.
            stamp_before_primary = clipboard_portal.change_stamp()
            primary_id = compositor.publish_primary(["text/plain"])
            wait_for(lambda: primary_id in compositor.destroyed_offers, what="primary offer destroyed")
            self.assertEqual(clipboard_portal.change_stamp(), stamp_before_primary)

            # Privacy markers block before any receive() request is sent to the compositor.
            before = clipboard_portal.change_stamp()
            compositor.publish_external({
                "text/plain": b"secret-password",
                "org.nspasteboard.ConcealedType": b"",
            })
            wait_for(lambda: clipboard_portal.change_stamp() != before, what="private copy")
            bundle = clipboard_portal.get_bundle()
            self.assertTrue(bundle["blocked"])
            self.assertEqual(bundle["representations"], {})
            self.assertEqual(compositor.receive_requests, [])

            # URI lists stay in files[] and never leak text/html fallbacks.
            before = clipboard_portal.change_stamp()
            compositor.publish_external({
                "text/uri-list": b"file:///home/user/notes.txt\r\n",
                "text/plain": b"file:///home/user/notes.txt",
            })
            wait_for(lambda: clipboard_portal.change_stamp() != before, what="uri-list copy")
            uri_bundle = clipboard_portal.get_bundle()
            self.assertFalse(uri_bundle["blocked"])
            self.assertEqual(uri_bundle["files"], ["/home/user/notes.txt"])
            self.assertEqual(uri_bundle["representations"], {})

            # Rich bundle write and stamp-guarded set_bundle_if_unchanged.
            current = clipboard_portal.change_stamp()
            self.assertFalse(clipboard_portal.set_bundle_if_unchanged(
                {"representations": {"text/plain": b"stale"}}, expected_stamp=current - 1
            ))
            self.assertTrue(clipboard_portal.set_bundle_if_unchanged(
                {"representations": {"text/plain": b"rich\r\ntext", "text/html": b"<b>rich</b>", "image/png": png}},
                expected_stamp=current,
            ))
            self.assertEqual(compositor.paste_from_client("text/html"), b"<b>rich</b>")
            self.assertEqual(compositor.paste_from_client("image/png"), png)
            remote.stop()

    def test_wl_clipboard_cli_fallback_reads_writes_and_stops_cleanly(self):
        """When direct Wayland data-control cannot connect, fall back cleanly to wl-copy/wl-paste."""
        png = _png_with_padding(0)
        clipboard_state = {
            "types": ["text/plain;charset=utf-8", "image/png"],
            "payloads": {
                "text/plain;charset=utf-8": "from wl-paste — £5\r\n".encode("utf-8"),
                "image/png": png,
            },
        }
        watch_read, watch_write = os.pipe()
        copy_procs = []
        watch_procs = []

        class FakeProc:
            def __init__(self, *, stdout_fd=None, stdin_buf=None, returncode=0, long_lived=False):
                self.returncode = None if long_lived else returncode
                self.stdout = os.fdopen(stdout_fd, "rb") if stdout_fd is not None else None
                self.stderr = io.BytesIO(b"")
                self.stdin = stdin_buf
                self.terminated = False

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                if self.returncode is None:
                    self.returncode = 0
                return self.returncode

            def terminate(self):
                self.terminated = True
                self.returncode = -15
                if self.stdout is not None:
                    try:
                        os.close(watch_write)
                    except OSError:
                        pass

            def kill(self):
                self.terminated = True
                self.returncode = -9

        def fake_run(cmd, **_kwargs):
            self.assertEqual(cmd, ["/usr/bin/wl-paste", "--list-types"])
            out = ("\n".join(clipboard_state["types"]) + "\n").encode("utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr=b"")

        written_copies = []

        def fake_popen(cmd, **_kwargs):
            if cmd[0] == "/usr/bin/wl-paste" and "--watch" in cmd:
                proc = FakeProc(stdout_fd=watch_read, long_lived=True)
                watch_procs.append(proc)
                return proc
            if cmd[0] == "/usr/bin/wl-paste" and "--type" in cmd:
                mime = cmd[cmd.index("--type") + 1]
                r_fd, w_fd = os.pipe()
                os.write(w_fd, clipboard_state["payloads"][mime])
                os.close(w_fd)
                return FakeProc(stdout_fd=r_fd, returncode=0)
            if cmd[0] == "/usr/bin/wl-copy":
                mime = cmd[cmd.index("--type") + 1]
                buf = io.BytesIO()
                original_close = buf.close

                def capture_close():
                    if not buf.closed:
                        written_copies.append((mime, buf.getvalue()))
                        original_close()

                buf.close = capture_close
                proc = FakeProc(stdin_buf=buf, long_lived=True)
                copy_procs.append(proc)
                return proc
            raise AssertionError(f"unexpected command: {cmd}")

        def failing_data_control():
            raise RuntimeError("compositor lacks data-control socket")

        clipboard_portal._data_control_factory = failing_data_control
        clipboard_portal._wl_clipboard_factory = lambda: clipboard_portal.WlClipboardBackend(
            wl_copy="/usr/bin/wl-copy",
            wl_paste="/usr/bin/wl-paste",
            popen=fake_popen,
            run=fake_run,
        )

        with mock.patch.object(platform_parts, "is_flatpak_sandbox", return_value=False):
            remote, _bus, _ei = self._start_remote_without_portal_clipboard(fail_request=True)
            self.assertEqual(clipboard_portal.active_backend_name(), "wl-clipboard")
            self.assertIsNone(platform_parts.clipboard_readiness())
            self.assertEqual(clipboard_portal.get_contents(), ("from wl-paste — £5\n", png))

            # Write UTF-8 text and then PNG via wl-copy.
            self.assertTrue(clipboard_portal.set_contents("hello wl-copy\r\n2", None))
            self.assertEqual(written_copies[-1], ("text/plain;charset=utf-8", b"hello wl-copy\n2"))
            self.assertTrue(clipboard_portal.set_contents(None, png))
            self.assertEqual(written_copies[-1], ("image/png", png))

            # Simulate another app taking the clipboard (previous wl-copy exits and watcher fires).
            copy_procs[-1].returncode = 0
            clipboard_state["types"] = ["text/plain"]
            clipboard_state["payloads"] = {"text/plain": b"fresh external text"}
            stamp_before = clipboard_portal.change_stamp()
            os.write(watch_write, b"x\n")
            wait_for(lambda: clipboard_portal.change_stamp() != stamp_before, what="wl-paste watcher update")
            self.assertEqual(clipboard_portal.changed_contents(), ("fresh external text", None))

            # Clean shutdown terminates watcher and copy child processes.
            remote.stop()
            self.assertTrue(watch_procs[0].terminated)
            self.assertIsNone(clipboard_portal._fallback)

    def test_flatpak_sandbox_cosmic_emits_actionable_deb_diagnostic_without_crashing(self):
        events = []
        platform_parts.on_readiness_diagnostic = lambda key, diag: events.append((key, diag))
        fallback_attempted = []
        clipboard_portal._data_control_factory = lambda: fallback_attempted.append("data_control")
        clipboard_portal._wl_clipboard_factory = lambda: fallback_attempted.append("wl_clipboard")

        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "COSMIC"}, clear=False), \
                mock.patch.object(platform_parts, "is_flatpak_sandbox", return_value=True):
            remote, _bus, _ei = self._start_remote_without_portal_clipboard(fail_request=True)
            self.assertTrue(remote.ready.is_set())
            self.assertEqual(self.problems, [])
            self.assertEqual(fallback_attempted, [])
            self.assertEqual(clipboard_portal.active_backend_name(), "unavailable")

            diag = platform_parts.clipboard_readiness()
            self.assertIsNotNone(diag)
            self.assertEqual(diag.key, "clipboard")
            self.assertEqual(diag.status, "unavailable")
            self.assertEqual(diag.code, "flatpak_no_portal_clipboard")
            self.assertEqual(diag.recommendation, "install_native_deb")
            self.assertIn(".deb", diag.detail)
            self.assertIn("COSMIC", diag.detail)
            self.assertEqual(events[-1], ("clipboard", diag))

            # All clipboard operations degrade cleanly without crashing.
            self.assertIsNone(clipboard_portal.change_stamp())
            self.assertIsNone(clipboard_portal.write_stamp())
            self.assertEqual(clipboard_portal.get_contents(), (None, None))
            self.assertEqual(clipboard_portal.changed_contents(), (None, None))
            self.assertEqual(clipboard_portal.get_bundle()["representations"], {})
            self.assertFalse(clipboard_portal.set_contents("hello", None))
            self.assertFalse(clipboard_portal.set_bundle({"representations": {"text/plain": b"hello"}}))
            with self.assertRaises(OSError):
                clipboard_portal.read_contents()
            with self.assertRaises(OSError):
                clipboard_portal.read_bundle()
            remote.stop()

    def test_flatpak_sandbox_detection_checks_flatpak_info_path_and_env(self):
        with mock.patch.object(platform_parts.os.path, "exists", return_value=True):
            self.assertTrue(platform_parts.is_flatpak_sandbox(environ={}))
        with mock.patch.object(platform_parts.os.path, "exists", return_value=False):
            self.assertFalse(platform_parts.is_flatpak_sandbox(environ={}))
            self.assertTrue(platform_parts.is_flatpak_sandbox(environ={"FLATPAK_ID": "uk.co.kalkman.beamer"}))

        generic = platform_parts.wayland_clipboard_diagnostic(False, sandboxed=True, environ={"XDG_CURRENT_DESKTOP": "sway"})
        self.assertIsNotNone(generic)
        self.assertEqual(generic.code, "flatpak_no_portal_clipboard")
        self.assertEqual(generic.recommendation, "install_native_deb")
        self.assertIn(".deb", generic.detail)

    def test_unsandboxed_no_backend_emits_diagnostic_and_portal_recovery_clears_it(self):
        clipboard_portal._data_control_factory = lambda: (_ for _ in ()).throw(RuntimeError("no wayland socket"))
        clipboard_portal._wl_clipboard_factory = lambda: (_ for _ in ()).throw(RuntimeError("no wl-clipboard"))

        with mock.patch.object(platform_parts, "is_flatpak_sandbox", return_value=False):
            mode = clipboard_portal.on_portal_clipboard_state(False)
            self.assertEqual(mode, "unavailable")
            diag = platform_parts.clipboard_readiness()
            self.assertIsNotNone(diag)
            self.assertEqual(diag.code, "wayland_no_clipboard_backend")
            self.assertEqual(diag.status, "unavailable")

            self.assertEqual(clipboard_portal.on_portal_clipboard_state(True), "portal")
            self.assertIsNone(platform_parts.clipboard_readiness())

    def test_data_control_consecutive_writes_clear_and_device_finished(self):
        compositor = FakeWaylandDataControlCompositor(managers=(clipboard_portal.EXT_DATA_CONTROL_MANAGER,))
        self.addCleanup(compositor.close)
        clipboard_portal._data_control_factory = lambda: clipboard_portal.WaylandDataControlBackend(
            connect=compositor.connect
        )
        clipboard_portal._wl_clipboard_factory = None

        with mock.patch.object(platform_parts, "is_flatpak_sandbox", return_value=False):
            remote, _bus, _ei = self._start_remote_without_portal_clipboard(fail_request=True)
            self.assertTrue(clipboard_portal.set_contents("first", None))
            wait_for(lambda: compositor.active_source is not None, what="first client source")
            first_source = compositor.active_source
            self.assertTrue(clipboard_portal.set_contents("second", None))
            wait_for(lambda: compositor.active_source is not None and compositor.active_source != first_source,
                     what="second client source")
            self.assertEqual(compositor.paste_from_client("text/plain;charset=utf-8"), b"second")

            before_clear = clipboard_portal.change_stamp()
            compositor.publish_clear()
            wait_for(lambda: clipboard_portal.change_stamp() != before_clear, what="selection cleared")
            self.assertEqual(clipboard_portal.get_contents(), (None, None))

            backend = clipboard_portal._fallback
            compositor.finish_device()
            wait_for(lambda: not backend.ready.is_set(), what="device finished teardown")
            wait_for(lambda: not backend._thread.is_alive(), what="data-control thread exit")
            self.assertEqual(clipboard_portal.active_backend_name(), "unavailable")
            self.assertEqual(clipboard_portal.get_contents(), (None, None))
            remote.stop()

    def test_wl_clipboard_empty_initial_selection_is_accepted(self):
        watch_read, watch_write = os.pipe()
        self.addCleanup(lambda: os.close(watch_write) if not closed_flag[0] else None)
        closed_flag = [False]

        class EmptyWatchProc:
            def __init__(self):
                self.returncode = None
                self.stdout = os.fdopen(watch_read, "rb")
                self.stderr = io.BytesIO(b"")
                self.stdin = None

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                self.returncode = 0
                return 0

            def terminate(self):
                self.returncode = -15
                if not closed_flag[0]:
                    closed_flag[0] = True
                    os.close(watch_write)

        backend = clipboard_portal.WlClipboardBackend(
            wl_copy="/usr/bin/wl-copy",
            wl_paste="/usr/bin/wl-paste",
            popen=lambda *args, **kwargs: EmptyWatchProc(),
            run=lambda cmd, **_kwargs: subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"Nothing is copied\n"),
        )
        backend.start()
        self.addCleanup(backend.stop)
        self.assertTrue(backend.ready.is_set())
        self.assertEqual(backend.offered, [])


if __name__ == "__main__":
    unittest.main()
