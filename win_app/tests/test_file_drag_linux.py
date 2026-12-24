"""Tests for Linux X11 XDND and Wayland portal FileTransfer drag-and-drop (Issue #36)."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT)]

from core import protocol
from core.clipboard import local_files_from_uri_list
from core.file_drag import FileDrag
from core.file_transfer import FileTransfers
from core.tests import waiting
import file_drag_linux as drag
import portal as portal_module


PEER_A = bytes.fromhex("11" * 16)
PEER_B = bytes.fromhex("22" * 16)
FULL_CAPS = ("files_v1", "files_v2", "file_drag_v1")
# The Linux adapter only loads on Linux (kvm_bridge_win picks file_drag_win on Windows). These checks
# round-trip real temp paths through text/uri-list and portal paths, which carry POSIX paths only, so a
# Windows temp folder (D:\...) never comes back as a local file. They still run on Linux and macOS.
POSIX_PATHS = unittest.skipIf(os.name == "nt", "Linux file drag carries POSIX paths in text/uri-list; Windows uses file_drag_win")


class FakeBus:
    """In-memory D-Bus seam for ``win_app/portal.py::Portal`` and ``PortalFileTransfer``."""

    def __init__(self, *, version: int = 1, retrieved_files=None, fail_add_files: bool = False) -> None:
        self.unique_name = ":1.42"
        self.version = version
        self.retrieved_files = dict(retrieved_files or {})
        self.fail_add_files = fail_add_files
        self.calls = []
        self.closed = False
        self._seq = 0
        self.active_transfers = {}

    def call(self, path: str, interface: str, method: str, signature: str, body: tuple) -> tuple:
        self.calls.append((path, interface, method, signature, body))
        if interface == portal_module.PROPERTIES and method == "Get":
            requested_iface, prop = body
            if requested_iface == drag.FILE_TRANSFER_INTERFACE and prop == "version":
                if self.version <= 0:
                    raise portal_module.PortalError("No such interface")
                return (("u", self.version),)
        if interface == drag.FILE_TRANSFER_INTERFACE:
            if method == "StartTransfer":
                self._seq += 1
                key = f"portal-key-{self._seq}"
                self.active_transfers[key] = {"options": body[0], "fds": []}
                return (key,)
            if method == "AddFiles":
                key, fds, _opts = body
                if self.fail_add_files:
                    raise portal_module.PortalError("AddFiles denied")
                self.active_transfers[key]["fds"].extend(list(fds))
                return ()
            if method == "RetrieveFiles":
                key, _opts = body
                return (list(self.retrieved_files.get(key, ())),)
            if method == "StopTransfer":
                (key,) = body
                self.active_transfers.pop(key, None)
                return ()
        raise portal_module.PortalError(f"Unexpected call {interface}.{method}")

    def receive(self, timeout: float) -> list:
        return []

    def fileno(self) -> int:
        return -1

    def close(self) -> None:
        self.closed = True


class FakeInjector:
    def __init__(self, *, track_buttons: bool = True) -> None:
        self.events = []
        if track_buttons:
            self._buttons_down = set()

    def inject_key(self, name: str, down: bool, us=None) -> None:
        self.events.append(("key", name, down))

    def inject_mouse_move(self, dx: int, dy: int) -> None:
        self.events.append(("move", dx, dy))

    def inject_mouse_button(self, button: str, down: bool) -> None:
        self.events.append(("button", button, down))
        buttons = getattr(self, "_buttons_down", None)
        if isinstance(buttons, set):
            (buttons.add if down else buttons.discard)(button)

    def release_all(self) -> None:
        buttons = getattr(self, "_buttons_down", None)
        if isinstance(buttons, set):
            for button in sorted(buttons):
                self.inject_mouse_button(button, False)
            buttons.clear()
        self.events.append(("release_all",))


class FakeDesktop:
    def __init__(self, *, left_down: bool = True) -> None:
        self.left_down = left_down

    def button_down(self, name: str) -> bool:
        return self.left_down if name == "left" else False


class FakeOwner:
    def __init__(self, *, ready: bool = True, home_result: bool = False) -> None:
        self.ready = ready
        self.home_result = home_result
        self.continued = 0
        self.home_calls = []

    def file_drag_ready(self, peer) -> bool:
        return self.ready

    def continue_file_drag(self) -> bool:
        self.continued += 1
        return True

    def home_drag(self, peer) -> bool:
        self.home_calls.append(peer)
        return self.home_result


def _make_fake_app(files, send_fn, caps_map, *, owner=None, go_result=True, input_mode="both", desktop=None):
    fake_owner = FakeOwner()
    go_calls = []

    def go(peer, edge, offset, display, side):
        go_calls.append((peer, edge, offset, display, side))
        return go_result

    sender = SimpleNamespace(
        input_mode=input_mode,
        edges_held=False,
        redirecting=False,
        _models=[],
        _lock=threading.Lock(),
        _owner=fake_owner,
        go=go,
        _desktop_module=lambda: desktop,
    )
    server = SimpleNamespace(owner=owner, _injector=None)
    app = SimpleNamespace(
        files=files,
        _send_file_to=send_fn,
        _files_peer_caps=dict(caps_map),
        sender=sender,
        server=server,
        _go_calls=go_calls,
    )
    return app


def _wait_until(predicate):
    deadline = time.monotonic() + waiting.HANG_SECONDS
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class BackendAndCodecTests(unittest.TestCase):
    def test_detect_backend_follows_session_type_and_display_env(self):
        self.assertEqual("x11", drag.detect_backend({"XDG_SESSION_TYPE": "x11"}))
        self.assertEqual("wayland", drag.detect_backend({"XDG_SESSION_TYPE": "wayland"}))
        self.assertEqual("x11", drag.detect_backend({"XDG_SESSION_TYPE": "tty", "DISPLAY": ":0"}))
        self.assertEqual(
            "wayland",
            drag.detect_backend({"XDG_SESSION_TYPE": "tty", "DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}),
        )

    @POSIX_PATHS
    def test_extract_mime_paths_handles_uri_list_gnome_and_portal_and_rejects_symlinks(self):
        with tempfile.TemporaryDirectory(prefix="beamer-linux-drag-") as tmp:
            root = Path(tmp)
            regular = root / "hello world.txt"
            regular.write_text("hi", encoding="utf-8")
            link = root / "link.txt"
            link.symlink_to(regular)

            uri_payload = drag.build_uri_list([str(regular), str(link)])
            got = drag.extract_mime_paths([drag.URI_LIST_MIME], lambda _fmt: uri_payload)
            self.assertEqual([str(regular)], got)

            gnome_payload = f"copy\nfile://{regular.as_posix().replace(' ', '%20')}\n".encode("utf-8")
            got_gnome = drag.extract_mime_paths([drag.GNOME_COPIED_FILES_MIME], lambda _fmt: gnome_payload)
            self.assertEqual([str(regular)], got_gnome)

            bus = FakeBus(retrieved_files={"k1": [str(regular), str(link), "relative.txt"]})
            pt = drag.PortalFileTransfer(portal=portal_module.Portal(bus))
            got_portal = drag.extract_mime_paths(
                [drag.PORTAL_FILE_TRANSFER_MIME, drag.URI_LIST_MIME],
                lambda fmt: b"k1" if fmt == drag.PORTAL_FILE_TRANSFER_MIME else b"",
                portal_transfer=pt,
            )
            self.assertEqual([str(regular)], got_portal)

    def test_resolve_manifest_roots_picks_file_entry_and_rejects_traversal(self):
        with tempfile.TemporaryDirectory(prefix="beamer-linux-roots-") as tmp:
            base = Path(tmp)
            folder = base / "album"
            folder.mkdir()
            pic = folder / "photo.png"
            pic.write_bytes(b"png")
            solo = base / "note.txt"
            solo.write_text("ok", encoding="utf-8")
            empty_dir = base / "empty"
            empty_dir.mkdir()

            manifest = [
                {"path": "album", "kind": "dir", "size": 0},
                {"path": "album/photo.png", "kind": "file", "size": 3},
                {"path": "note.txt", "kind": "file", "size": 2},
                {"path": "empty", "kind": "dir", "size": 0},
            ]
            waited = []

            def wait_file(rel):
                waited.append(rel)
                return base.joinpath(*rel.split("/"))

            roots = drag.resolve_manifest_roots(manifest, wait_file)
            self.assertEqual([str(folder), str(solo), str(empty_dir)], roots)
            self.assertEqual(["album/photo.png", "note.txt", "empty"], waited)

            with self.assertRaises(ValueError):
                drag.resolve_manifest_roots([{"path": "../escape.txt", "kind": "file", "size": 1}], wait_file)


class PortalFileTransferTests(unittest.TestCase):
    @POSIX_PATHS
    def test_start_add_retrieve_stop_and_fd_cleanup_in_batches(self):
        with tempfile.TemporaryDirectory(prefix="beamer-portal-ft-") as tmp:
            files = []
            for idx in range(drag.ADD_FILES_BATCH + 3):
                item = Path(tmp) / f"f{idx}.txt"
                item.write_text(f"v{idx}", encoding="utf-8")
                files.append(str(item))

            opened = []
            closed = []
            next_fd = [100]

            def open_fd(path):
                fd = next_fd[0]
                next_fd[0] += 1
                opened.append((fd, path))
                return fd

            def close_fd(fd):
                closed.append(fd)

            bus = FakeBus(version=1, retrieved_files={"portal-key-1": files[:2]})
            client = drag.PortalFileTransfer(
                bus_factory=lambda: bus,
                open_fd=open_fd,
                close_fd=close_fd,
            )
            self.assertTrue(client.available())
            key = client.start_transfer(files)
            self.assertEqual("portal-key-1", key)
            self.assertEqual(len(files), len(opened))
            self.assertEqual([fd for fd, _ in opened], closed)
            add_calls = [c for c in bus.calls if c[2] == "AddFiles"]
            self.assertEqual(2, len(add_calls))
            self.assertEqual(files[:2], client.retrieve_files(key))
            client.stop_transfer(key)
            self.assertEqual([], client.active_keys())
            client.close()
            self.assertTrue(bus.closed)

    @POSIX_PATHS
    def test_add_files_failure_closes_fds_and_stops_transfer(self):
        with tempfile.TemporaryDirectory(prefix="beamer-portal-fail-") as tmp:
            sample = Path(tmp) / "doc.pdf"
            sample.write_bytes(b"%PDF")
            closed = []
            bus = FakeBus(version=1, fail_add_files=True)
            client = drag.PortalFileTransfer(
                portal=portal_module.Portal(bus),
                open_fd=lambda _p: 77,
                close_fd=closed.append,
            )
            with self.assertRaises(portal_module.PortalError):
                client.start_transfer([str(sample)])
            self.assertEqual([77], closed)
            self.assertIn("StopTransfer", [c[2] for c in bus.calls])
            self.assertEqual([], client.active_keys())


class XdndProtocolTests(unittest.TestCase):
    @POSIX_PATHS
    def test_xdnd_target_captures_uri_list_and_portal_paths_and_declines_local_drop(self):
        with tempfile.TemporaryDirectory(prefix="beamer-xdnd-tgt-") as tmp:
            sample = Path(tmp) / "report.csv"
            sample.write_text("a,b\n", encoding="utf-8")
            seen = []
            left = []
            target = drag.XDNDTarget(on_paths=seen.append, on_leave=lambda: left.append(True))

            self.assertTrue(target.handle_enter(5001, 5, ["text/plain", drag.URI_LIST_MIME]))
            requests = []
            status = target.handle_position(
                5001,
                10,
                200,
                1234,
                request_selection=lambda win, mime, ts: requests.append((win, mime, ts)),
            )
            self.assertTrue(status["accepted"])
            self.assertEqual(drag.XDND_ACTION_COPY, status["action"])
            self.assertEqual([(5001, drag.URI_LIST_MIME, 1234)], requests)

            paths = target.handle_selection_notify(drag.URI_LIST_MIME, drag.build_uri_list([str(sample)]))
            self.assertEqual([str(sample)], paths)
            self.assertEqual([[str(sample)]], seen)

            finished = target.handle_drop(5001, 1235)
            self.assertFalse(finished["accepted"])
            self.assertEqual([], target.paths)

            self.assertTrue(target.handle_enter(5002, 5, [drag.URI_LIST_MIME]))
            target.handle_leave(5002)
            self.assertEqual([True], left)

    @POSIX_PATHS
    def test_xdnd_source_gates_selection_until_drop_then_delivers_uri_list(self):
        with tempfile.TemporaryDirectory(prefix="beamer-xdnd-src-") as tmp:
            sample = Path(tmp) / "slide.png"
            sample.write_bytes(b"PNG")
            events = []
            started = []
            ended = []
            completed = []
            source = drag.XDNDSource(emit_event=events.append)
            cancelled = threading.Event()
            manifest = [{"path": "slide.png", "kind": "file", "size": 3}]

            source.begin(
                "drag-1",
                manifest,
                cancelled,
                lambda: started.append(True),
                ended.append,
                lambda rel: Path(tmp) / rel,
                on_complete=completed.append,
            )
            self.assertEqual([True], started)
            source.update_pointer(9001, 100, 120, 10)
            source.update_pointer(9002, 150, 160, 11)
            self.assertEqual(
                ["XdndEnter", "XdndPosition", "XdndLeave", "XdndEnter", "XdndPosition"],
                [e["type"] for e in events],
            )
            # Selection request before drop is refused so hovering never commits consent.
            self.assertIsNone(source.handle_selection_request(9002, drag.URI_LIST_MIME))
            self.assertEqual([], ended)

            source.handle_status(9002, True, drag.XDND_ACTION_COPY)
            self.assertTrue(source.drop(12))
            self.assertEqual("XdndDrop", events[-1]["type"])

            uri_bytes = source.handle_selection_request(9002, drag.URI_LIST_MIME)
            self.assertEqual([str(sample)], local_files_from_uri_list(uri_bytes))
            self.assertEqual([True], ended)
            self.assertEqual([], completed)

            source.handle_finished(9002, True)
            self.assertEqual([True], completed)
            self.assertFalse(source.active)

    def test_xdnd_source_refused_target_or_cancel_emits_leave_and_ends_false(self):
        events = []
        ended = []
        source = drag.XDNDSource(emit_event=events.append)
        source.begin(
            "drag-2",
            [{"path": "a.txt", "kind": "file", "size": 1}],
            threading.Event(),
            lambda: None,
            ended.append,
            lambda rel: Path("/tmp") / rel,
        )
        source.update_pointer(7001, 10, 10, 1)
        source.handle_status(7001, False, None)
        self.assertFalse(source.drop(2))
        self.assertEqual("XdndLeave", events[-1]["type"])
        self.assertEqual([False], ended)


class WaylandDragSurfaceTests(unittest.TestCase):
    @POSIX_PATHS
    def test_wayland_surface_drop_publishes_uri_list_and_portal_file_transfer_key(self):
        with tempfile.TemporaryDirectory(prefix="beamer-wl-drop-") as tmp:
            sample = Path(tmp) / "notes.md"
            sample.write_text("# hi", encoding="utf-8")
            bus = FakeBus(version=1)
            pt = drag.PortalFileTransfer(
                portal=portal_module.Portal(bus),
                open_fd=lambda _p: 55,
                close_fd=lambda _fd: None,
            )
            surface = drag.WaylandDragSurface(portal_transfer=pt)
            started = []
            ended = []
            completed = []
            mimes = surface.start_drag(
                "wl-1",
                [{"path": "notes.md", "kind": "file", "size": 4}],
                threading.Event(),
                lambda: started.append(True),
                ended.append,
                lambda rel: Path(tmp) / rel,
                on_complete=completed.append,
            )
            self.assertEqual([True], started)
            self.assertEqual([drag.URI_LIST_MIME, drag.PORTAL_FILE_TRANSFER_MIME], mimes)

            outcome = surface.complete_drop(accepted=True)
            self.assertTrue(outcome["accepted"])
            self.assertEqual([str(sample)], local_files_from_uri_list(outcome["uri_list"]))
            self.assertEqual("portal-key-1", outcome["portal_key"])
            self.assertEqual([True], ended)
            self.assertEqual([True], completed)
            # Autostop transfer stays open until target retrieves or Beamer closes.
            self.assertIn("portal-key-1", pt.active_keys())
            pt.close()
            self.assertIn("StopTransfer", [c[2] for c in bus.calls])

    @POSIX_PATHS
    def test_wayland_surface_works_without_portal_and_cleans_up_on_cancel(self):
        with tempfile.TemporaryDirectory(prefix="beamer-wl-noportal-") as tmp:
            sample = Path(tmp) / "plain.txt"
            sample.write_text("ok", encoding="utf-8")
            bus = FakeBus(version=0)
            pt = drag.PortalFileTransfer(portal=portal_module.Portal(bus))
            surface = drag.WaylandDragSurface(portal_transfer=pt)
            ended = []
            mimes = surface.start_drag(
                "wl-2",
                [{"path": "plain.txt", "kind": "file", "size": 2}],
                threading.Event(),
                lambda: None,
                ended.append,
                lambda rel: Path(tmp) / rel,
            )
            self.assertEqual([drag.URI_LIST_MIME], mimes)
            outcome = surface.complete_drop(accepted=True)
            self.assertTrue(outcome["accepted"])
            self.assertIsNone(outcome["portal_key"])
            self.assertEqual([str(sample)], local_files_from_uri_list(outcome["uri_list"]))

            ended2 = []
            cancelled = threading.Event()
            surface.start_drag(
                "wl-3",
                [{"path": "plain.txt", "kind": "file", "size": 2}],
                cancelled,
                lambda: None,
                ended2.append,
                lambda rel: Path(tmp) / rel,
            )
            cancelled.set()
            outcome2 = surface.complete_drop(accepted=True)
            self.assertFalse(outcome2["accepted"])
            self.assertEqual([False], ended2)


class EndToEndAdapterTests(unittest.TestCase):
    def _make_pair(self, tmp: Path, *, receiver_backend: str, receiver_portal_bus=None):
        inbox_a = []
        inbox_b = []
        dest_a = tmp / "dest_a"
        dest_b = tmp / "dest_b"
        dest_a.mkdir()
        dest_b.mkdir()

        settings_a = {"files_receive": True, "files_destination": str(dest_a), "files_max_mib": 100}
        settings_b = {"files_receive": True, "files_destination": str(dest_b), "files_max_mib": 100}

        adapter_holder = {}

        def send_from_a(peer, msg):
            if msg.get("type") == protocol.MSG_FILE_DRAG:
                adapter_holder["b"].service.receive(PEER_A, msg)
            else:
                files_b.receive(PEER_A, msg)
            inbox_b.append(msg)
            return True

        def send_from_b(peer, msg):
            if msg.get("type") == protocol.MSG_FILE_DRAG:
                adapter_holder["a"].service.receive(PEER_B, msg)
            else:
                files_a.receive(PEER_B, msg)
            inbox_a.append(msg)
            return True

        files_a = FileTransfers(send_from_a, lambda: settings_a)
        files_b = FileTransfers(send_from_b, lambda: settings_b)
        files_a.peer_up(PEER_B, FULL_CAPS)
        files_b.peer_up(PEER_A, FULL_CAPS)
        self.addCleanup(files_a.close)
        self.addCleanup(files_b.close)

        inj_a = FakeInjector(track_buttons=True)
        inj_b = FakeInjector(track_buttons=(receiver_backend == "x11"))
        desk_a = FakeDesktop(left_down=True)
        desk_b = FakeDesktop(left_down=(receiver_backend == "x11"))

        app_a = _make_fake_app(files_a, send_from_a, {PEER_B: FULL_CAPS}, owner=None, desktop=desk_a)
        app_b = _make_fake_app(files_b, send_from_b, {PEER_A: FULL_CAPS}, owner=PEER_A, desktop=desk_b)

        pt_b = drag.PortalFileTransfer(
            portal=portal_module.Portal(receiver_portal_bus),
            open_fd=lambda _p: 88,
            close_fd=lambda _fd: None,
        ) if receiver_portal_bus is not None else drag.PortalFileTransfer(portal=portal_module.Portal(FakeBus(version=0)))

        adapter_a = drag.NativeFileDrag(
            app_a,
            backend="x11",
            portal_transfer=drag.PortalFileTransfer(portal=portal_module.Portal(FakeBus(version=0))),
            injector=inj_a,
            desktop=desk_a,
        )
        adapter_b = drag.NativeFileDrag(
            app_b,
            backend=receiver_backend,
            portal_transfer=pt_b,
            injector=inj_b,
            desktop=desk_b,
        )
        adapter_holder["a"] = adapter_a
        adapter_holder["b"] = adapter_b
        self.addCleanup(adapter_a.close)
        self.addCleanup(adapter_b.close)
        return app_a, app_b, adapter_a, adapter_b, inj_a, inj_b, files_a, files_b

    @POSIX_PATHS
    def test_x11_edge_handoff_and_full_xdnd_drop_completion(self):
        with tempfile.TemporaryDirectory(prefix="beamer-e2e-x11-") as tmp:
            root = Path(tmp)
            src = root / "design.txt"
            src.write_text("linux x11 drag payload", encoding="utf-8")

            app_a, _app_b, adapter_a, adapter_b, inj_a, inj_b, _fa, files_b = self._make_pair(
                root, receiver_backend="x11"
            )
            wrapped_inj_b = drag.DragInjector(inj_b, adapter_b)

            # 1. Source Linux X11 detects dragged file at edge via XDNDTarget.
            self.assertTrue(adapter_a.xdnd_target.handle_enter(4001, 5, [drag.URI_LIST_MIME]))
            adapter_a.xdnd_target.handle_selection_notify(drag.URI_LIST_MIME, drag.build_uri_list([str(src)]))
            self.assertTrue(adapter_a.capture())

            # 2. Cross-edge handoff escapes local drag, switches focus, begins FileDrag, continues drag.
            self.assertTrue(adapter_a.cross(PEER_B, "right", 0.5, 0, "left"))
            self.assertIn(("key", "esc", True), inj_a.events)
            self.assertEqual([(PEER_B, "right", 0.5, 0, "left")], app_a._go_calls)
            self.assertEqual(1, app_a.sender._owner.continued)

            # 3. Wait for manifest to reach receiver, then tick receiver to start native X11 XDND source.
            self.assertTrue(
                _wait_until(lambda: any(r["state"] == "offered" for r in files_b.snapshot())),
                "Receiver never got offered manifest",
            )
            adapter_b.tick()
            self.assertTrue(adapter_b.native_running.is_set())
            self.assertIn(("button", "left", True), inj_b.events)

            # 4. Target X11 window accepts position; user releases left button -> drop + SelectionRequest.
            adapter_b.xdnd_source.update_pointer(8080, 300, 400, 99)
            adapter_b.xdnd_source.handle_status(8080, True, drag.XDND_ACTION_COPY)
            adapter_a.service.source_input({"type": "mouseup", "data": {"button": "left"}})
            wrapped_inj_b.inject_mouse_button("left", False)
            self.assertTrue(adapter_b.released.is_set())
            self.assertTrue(adapter_b.xdnd_source.drop(100))

            uri_bytes = adapter_b.xdnd_source.handle_selection_request(8080, drag.URI_LIST_MIME)
            delivered = local_files_from_uri_list(uri_bytes)
            self.assertEqual(1, len(delivered))
            self.assertEqual("linux x11 drag payload", Path(delivered[0]).read_text(encoding="utf-8"))

            adapter_b.xdnd_source.handle_finished(8080, True)
            self.assertFalse(adapter_b.native_running.is_set())
            adapter_a.tick()
            adapter_b.tick()
            self.assertFalse(adapter_a.service.active())
            self.assertFalse(adapter_b.service.active())

    @POSIX_PATHS
    def test_wayland_handoff_and_portal_file_transfer_drop_completion(self):
        with tempfile.TemporaryDirectory(prefix="beamer-e2e-wl-") as tmp:
            root = Path(tmp)
            src = root / "clip.txt"
            src.write_text("wayland portal drop payload", encoding="utf-8")

            wl_bus = FakeBus(version=1, retrieved_files={"src-key": [str(src)]})
            app_a, _app_b, adapter_a, adapter_b, _inj_a, inj_b, _fa, files_b = self._make_pair(
                root, receiver_backend="wayland", receiver_portal_bus=wl_bus
            )
            # Make adapter_a run in wayland mode too (where desktop_portal.button_down is always False).
            adapter_a.backend = "wayland"
            adapter_a._desktop_override = FakeDesktop(left_down=False)
            adapter_a.portal_transfer = drag.PortalFileTransfer(portal=portal_module.Portal(wl_bus))
            adapter_a.wayland_surface.portal_transfer = adapter_a.portal_transfer

            got = adapter_a.wayland_surface.on_drag_enter(
                [drag.PORTAL_FILE_TRANSFER_MIME],
                lambda _fmt: b"src-key",
            )
            self.assertEqual([str(src)], got)
            self.assertTrue(adapter_a.capture())
            # Wayland cross succeeds even though desktop_portal.button_down("left") is False.
            self.assertTrue(adapter_a.cross(PEER_B, "left", 0.25, 0, "right"))
            self.assertEqual(1, app_a.sender._owner.continued)

            self.assertTrue(
                _wait_until(lambda: any(r["state"] == "offered" for r in files_b.snapshot())),
                "Wayland receiver never got offered manifest",
            )
            adapter_b.tick()
            self.assertTrue(adapter_b.native_running.is_set())
            self.assertIn(("button", "left", True), inj_b.events)

            adapter_a.service.source_input({"type": "mouseup", "data": {"button": "left"}})
            outcome = adapter_b.wayland_surface.complete_drop(accepted=True)
            self.assertTrue(outcome["accepted"])
            self.assertEqual("portal-key-1", outcome["portal_key"])
            delivered = local_files_from_uri_list(outcome["uri_list"])
            self.assertEqual(1, len(delivered))
            self.assertEqual("wayland portal drop payload", Path(delivered[0]).read_text(encoding="utf-8"))
            self.assertFalse(adapter_b.native_running.is_set())

    def test_carry_home_keeps_left_button_across_release_all_and_begins_home_drag(self):
        with tempfile.TemporaryDirectory(prefix="beamer-carry-home-") as tmp:
            root = Path(tmp)
            sample = root / "back.txt"
            sample.write_text("home", encoding="utf-8")

            sent = []
            files = FileTransfers(lambda peer, msg: True, lambda: {"files_receive": True, "files_destination": str(root)})
            files.peer_up(PEER_B, FULL_CAPS)
            self.addCleanup(files.close)

            inj = FakeInjector(track_buttons=True)
            inj.inject_mouse_button("left", True)
            app = _make_fake_app(files, lambda peer, msg: sent.append(msg) or True, {PEER_B: FULL_CAPS}, owner=None)
            adapter = drag.NativeFileDrag(
                app,
                backend="x11",
                portal_transfer=drag.PortalFileTransfer(portal=portal_module.Portal(FakeBus(version=0))),
                injector=inj,
                desktop=FakeDesktop(left_down=True),
            )
            self.addCleanup(adapter.close)
            wrapped = drag.DragInjector(inj, adapter)

            # While keeping is active, release_all() must not release the kept left button.
            adapter.keeping = True
            wrapped.release_all()
            self.assertIn("left", inj._buttons_down)
            adapter.keeping = False

            # Simulate XDND target already seeing the file during carry_home.
            adapter.xdnd_target.paths = [str(sample)]
            self.assertTrue(wrapped.keep_drag(PEER_B))
            self.assertNotIn("left", inj._buttons_down)
            self.assertTrue(adapter.service.active())
            self.assertIn(("key", "esc", True), inj.events)

    def test_hang_watchdog_abandons_stalled_drop_without_affecting_newer_drag(self):
        clock = [100.0]
        files = FileTransfers(lambda peer, msg: True, lambda: {"files_receive": True})
        self.addCleanup(files.close)
        app = _make_fake_app(files, lambda peer, msg: True, {PEER_B: FULL_CAPS})
        adapter = drag.NativeFileDrag(
            app,
            backend="x11",
            portal_transfer=drag.PortalFileTransfer(portal=portal_module.Portal(FakeBus(version=0))),
            injector=FakeInjector(),
            desktop=FakeDesktop(),
            clock=lambda: clock[0],
        )
        self.addCleanup(adapter.close)

        endings = []
        adapter.native_running.set()
        adapter._run = {
            "id": "stalled",
            "released": threading.Event(),
            "released_at": None,
            "decided": True,
            "read": False,
            "abandoned": False,
            "ended": endings.append,
            "pressed": True,
        }
        adapter._watch_hang(now=100.0)
        adapter._watch_hang(now=100.0 + drag.DROP_HANG_S)
        self.assertEqual([], endings)
        with self.assertLogs("Beamer", level="WARNING"):
            adapter._watch_hang(now=100.1 + drag.DROP_HANG_S)
        self.assertEqual([False], endings)
        self.assertFalse(adapter.native_running.is_set())


if __name__ == "__main__":
    unittest.main()
