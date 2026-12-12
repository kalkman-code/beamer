import contextlib
import io
import json
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import feature_flags, protocol
from core.return_edge import Rect
from tools import beamer_control


class Backend:
    def __init__(self):
        self.calls = []
        self.away = False
        self.paused = False

    def status(self):
        return {
            "away": self.away,
            "driving": self.away,
            "redirecting": self.away,
            "paused": self.paused,
            "active_peer": None,
            "on": None,
            "linked_peers": [],
        }

    def home(self):
        self.calls.append(("home",))
        self.away = False
        return True

    def come_home(self):
        self.calls.append(("come_home",))
        self.away = False
        return True

    def center_home(self):
        self.calls.append(("center_home",))
        self.away = False
        return True

    def switch(self, peer):
        self.calls.append(("switch", peer))
        return False

    def pause(self, value=True):
        self.calls.append(("pause", value))
        self.paused = bool(value)
        return True

    def resume(self):
        self.calls.append(("resume",))
        self.paused = False
        return True

    def toggle_pause(self):
        self.calls.append(("toggle_pause",))
        self.paused = not self.paused
        return True


class ControlTests(unittest.TestCase):
    def setUp(self):
        from core import local_control
        self.control = local_control
        self.backend = Backend()

    def request(self, command, **args):
        return self.control.handle_request(
            dict(version=1, op="control", command=command, **args), self.backend)

    def shorthand(self, command, **args):
        return self.control.handle_request(dict(command=command, **args), self.backend)

    def test_default_off_never_calls_actions(self):
        with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", False):
            self.assertFalse(self.request("home")["ok"])
            self.assertFalse(self.shorthand("status")["ok"])
            self.assertFalse(self.shorthand("toggle_pause")["ok"])
        self.assertEqual(self.backend.calls, [])

    def test_capture_requires_source_launch_with_explicit_opt_in(self):
        capture = Mock()
        with patch.dict(os.environ, BEAMER_DEV_SELF_CAPTURE="0"), patch.object(sys, "frozen", False, create=True):
            self.backend = self.control.DesktopBackend(None, None, capture_window=capture)
            self.assertFalse(self.request("capture_window", directory=".", path="capture.png")["ok"])
        with patch.dict(os.environ, BEAMER_DEV_SELF_CAPTURE="1"), patch.object(sys, "frozen", True, create=True):
            self.backend = self.control.DesktopBackend(None, None, capture_window=capture)
            self.assertFalse(self.request("capture_window", directory=".", path="capture.png")["ok"])
        capture.assert_not_called()

    def test_capture_confines_output_and_never_replaces_an_existing_file(self):
        capture = Mock(return_value=(b"test PNG", (32, 40), 1.5, (48, 60)))
        with patch.dict(os.environ, BEAMER_DEV_SELF_CAPTURE="1"):
            self.backend = self.control.DesktopBackend(None, None, capture_window=capture)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            directory = root / "captures"
            directory.mkdir()
            protected = directory / "protected.png"
            protected.write_bytes(b"existing")
            invalid_paths = ["../escape.png", str(root / "escape.png"), "protected.png", "not-png.txt"]
            if os.name != "nt":
                (directory / "link").symlink_to(root, target_is_directory=True)
                (directory / "dangling.png").symlink_to(root / "escape.png")
                invalid_paths += ["link/escape.png", "dangling.png"]
            for path in invalid_paths:
                with self.subTest(path=path):
                    self.assertFalse(self.request("capture_window", directory=str(directory), path=path)["ok"])
            capture.assert_not_called()
            self.assertEqual(protected.read_bytes(), b"existing")
            self.assertFalse((root / "escape.png").exists())
            output = directory / "window.png"
            self.assertEqual(self.request("capture_window", directory=str(directory), path=str(output)),
                             dict(ok=True, path=str(output), logical_size=[32, 40],
                                  device_pixel_ratio=1.5, pixel_size=[48, 60]))
            self.assertEqual(output.read_bytes(), b"test PNG")
            capture.assert_called_once_with()

    def test_actions_have_exact_schemas_and_boolean_values(self):
        with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", True):
            self.assertEqual(self.request("home"), dict(ok=True))
            self.assertEqual(self.request("pause", enabled=True), dict(ok=True))
            self.assertFalse(self.request("pause", enabled=1)["ok"])
            self.assertFalse(self.request("home", paths=["/tmp/a"])["ok"])
            self.assertFalse(self.request("toggle_pause", enabled=True)["ok"])
            self.assertFalse(self.request("resume", enabled=False)["ok"])
            self.assertFalse(self.request("come_home", extra=1)["ok"])
            self.assertFalse(self.request("center_home", extra=1)["ok"])
            self.assertFalse(self.request("execute", command_line="test")["ok"])
        self.assertEqual(self.backend.calls, [("home",), ("pause", True)])

    def test_toggle_pause_resume_come_home_and_center_home_commands(self):
        self.backend.away = True
        with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", True):
            toggled = self.request("toggle_pause")
            self.assertTrue(toggled["ok"])
            self.assertTrue(toggled["paused"])

            resumed = self.request("resume")
            self.assertTrue(resumed["ok"])
            self.assertFalse(resumed["paused"])

            paused = self.request("pause")
            self.assertTrue(paused["ok"])
            self.assertTrue(paused["paused"])

            home = self.request("come_home")
            self.assertTrue(home["ok"])
            self.assertFalse(home["away"])
            self.assertFalse(home["driving"])

            self.backend.away = True
            centred = self.request("center_home")
            self.assertTrue(centred["ok"])
            self.assertFalse(centred["away"])
        self.assertEqual(self.backend.calls, [
            ("toggle_pause",), ("resume",), ("pause", True), ("come_home",), ("center_home",),
        ])

    def test_shorthand_stream_deck_commands_and_restrictions(self):
        self.backend.away = True
        with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", True):
            status = self.shorthand("status")
            self.assertTrue(status["ok"])
            self.assertTrue(status["away"])
            self.assertTrue(status["redirecting"])

            self.assertTrue(self.shorthand("pause")["paused"])
            self.assertFalse(self.shorthand("resume")["paused"])
            self.assertTrue(self.shorthand("toggle_pause")["paused"])
            self.assertFalse(self.shorthand("come_home")["away"])
            self.assertFalse(self.shorthand("center_home")["away"])
            self.assertFalse(self.shorthand("home")["away"])

            # Shorthand cannot invoke experimental/dev ops or accept stray fields.
            self.assertFalse(self.shorthand("lock_all")["ok"])
            self.assertFalse(self.shorthand("lens", enabled=True)["ok"])
            self.assertFalse(self.shorthand("capture_window", directory=".", path="a.png")["ok"])
            self.assertFalse(self.shorthand("status", extra=1)["ok"])

    def test_is_control_request_recognises_v1_and_shorthand_only(self):
        self.assertTrue(self.control.is_control_request({"version": 1, "op": "control", "command": "status"}))
        self.assertTrue(self.control.is_control_request({"command": "toggle_pause"}))
        self.assertFalse(self.control.is_control_request({"version": 1, "op": "peers"}))
        self.assertFalse(self.control.is_control_request({"activation_token": "tok"}))
        self.assertFalse(self.control.is_control_request(None))

    def test_fallback_commands_on_minimal_backend(self):
        state = {"paused": False, "away": True}
        minimal = SimpleNamespace(
            status=lambda: {"away": state["away"], "paused": state["paused"]},
            home=lambda: state.__setitem__("away", False) or True,
            pause=lambda value: state.__setitem__("paused", bool(value)) or True,
        )
        with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", True):
            self.assertTrue(self.control.handle_request({"command": "toggle_pause"}, minimal)["paused"])
            self.assertFalse(self.control.handle_request({"command": "resume"}, minimal)["paused"])
            self.assertFalse(self.control.handle_request({"command": "come_home"}, minimal)["away"])
            # center_home must not silently succeed when backend does not support it.
            self.assertFalse(self.control.handle_request({"command": "center_home"}, minimal)["ok"])
            self.assertFalse(self.control.handle_request({"command": "status"}, None)["ok"])

    def test_switch_reports_acceptance_instead_of_claiming_arrival(self):
        with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", True):
            result = self.request("switch", peer="a" * 32)
            self.assertFalse(result["ok"])
            self.assertFalse(self.request("switch", peer="no")["ok"])
            self.assertFalse(self.request("switch", peer=[])["ok"])
        self.assertEqual(self.backend.calls, [("switch", bytes.fromhex("a" * 32))])

    def test_status_never_returns_peer_tokens_or_arbitrary_backend_fields(self):
        peer_hex = (b"a" * 16).hex()
        self.backend.status = lambda: dict(
            away=True, paused=False, token="private", peers=[{"token": "secret"}],
            active_peer=peer_hex, on="Studio\x00Mac",
            linked_peers=[{"id": peer_hex, "name": "Studio Mac", "token": "secret", "ip": "192.0.2.5"}],
            version="1.6.0",
        )
        with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", True):
            response = self.request("status")
        self.assertEqual(response, dict(
            ok=True,
            away=True,
            driving=True,
            redirecting=True,
            paused=False,
            active_peer=peer_hex,
            on="Studio Mac",
            linked_peers=[dict(id=peer_hex, name="Studio Mac")],
            version="1.6.0",
        ))
        self.assertNotIn("token", json.dumps(response))
        self.assertNotIn("secret", json.dumps(response))
        self.assertNotIn("192.0.2.5", json.dumps(response))

    def test_other_experiments_need_their_own_flags(self):
        self.backend.lock_all = lambda: self.backend.calls.append(("lock",)) or {"local": True}
        self.backend.lens = lambda enabled: self.backend.calls.append(("lens", enabled)) or True
        with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", True):
            self.assertFalse(self.request("lock_all")["ok"])
            self.assertFalse(self.request("lens", enabled=True)["ok"])
            with patch.object(feature_flags, "LOCK_ALL_ENABLED", True):
                self.assertTrue(self.request("lock_all")["ok"])
            with patch.object(feature_flags, "PRESENTER_LENS_ENABLED", True):
                self.assertTrue(self.request("lens", enabled=True)["ok"])
        self.assertEqual(self.backend.calls, [("lock",), ("lens", True)])

    def test_backend_failure_has_bounded_public_error(self):
        def fail():
            raise OSError("a private path")
        self.backend.home = fail
        with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", True):
            result = self.request("home")
        self.assertFalse(result["ok"])
        self.assertNotIn("private", str(result))

    def test_malformed_payloads_have_no_effect(self):
        with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", True):
            for payload in (None, [], {"version": True, "op": "control", "command": "home"},
                            {"version": 1, "op": "control", "command": []},
                            {"command": ["status"]}, {"version": 2, "op": "control", "command": "status"}):
                self.assertFalse(self.control.handle_request(payload, self.backend)["ok"])
        self.assertEqual(self.backend.calls, [])

    def test_mac_backend_uses_wire_id_from_hex_ipc_peer(self):
        peer = b"a" * 16
        calls = []
        controller = SimpleNamespace(
            _ready=lambda text: text == protocol.id_text(peer),
            set_redirecting=lambda enabled, **kw: calls.append((enabled, kw)) or True)
        backend = self.control.DesktopBackend(controller, lambda: [
            dict(id=protocol.id_text(peer), platform="macos", port=24820)], mac=True)
        self.assertTrue(backend.switch(peer))
        self.assertEqual(calls, [(True, dict(peer=protocol.id_text(peer), reason="local control"))])

    def test_switch_respects_live_fresh_desktop_role_and_local_send_grant(self):
        peer = b"a" * 16
        calls = []
        controller = SimpleNamespace(go=lambda value: calls.append(value) or True)
        rows = [dict(id=protocol.id_text(peer), platform="windows", port=24820)]
        backend = self.control.DesktopBackend(controller, lambda: rows)
        self.assertTrue(backend.switch(peer))
        for change in (dict(platform="android"), dict(port=0), dict(send=False), dict(in_use=False),
                       dict(left_out=True)):
            rows[0] = dict(id=protocol.id_text(peer), platform="windows", port=24820)
            rows[0].update(change)
            self.assertFalse(backend.switch(peer))
        self.assertEqual(calls, [peer])

    def test_desktop_backend_rich_status_mac_and_windows(self):
        peer_a = b"a" * 16
        peer_b = b"b" * 16
        wire_a, wire_b = protocol.id_text(peer_a), protocol.id_text(peer_b)
        rows = [
            dict(id=wire_a, name="Work Mac", token="secret-a", platform="macos", port=24820),
            dict(id=wire_b, name="Windows PC", token="secret-b", platform="windows", port=24820),
        ]

        # Windows/Linux LinkSender shape (controller.owner is bytes, controller.links.up(bytes)).
        win_ctrl = SimpleNamespace(
            redirecting=True,
            crossing_paused=False,
            owner=peer_b,
            links=SimpleNamespace(up=lambda raw: raw == peer_b),
        )
        win_backend = self.control.DesktopBackend(win_ctrl, lambda: rows, version="1.6.0")
        self.assertEqual(win_backend.status(), dict(
            away=True, driving=True, redirecting=True, paused=False,
            active_peer=peer_b.hex(), on="Windows PC",
            linked_peers=[dict(id=peer_b.hex(), name="Windows PC")],
            version="1.6.0",
        ))

        # macOS KVMController shape (controller.owner.on is wire text, _peers_up holds live links).
        mac_ctrl = SimpleNamespace(
            redirecting=True,
            crossing_paused=True,
            owner=SimpleNamespace(on=wire_a),
            _peers_up={
                wire_a: SimpleNamespace(live=lambda: True),
                wire_b: SimpleNamespace(live=lambda: False),
            },
        )
        mac_backend = self.control.DesktopBackend(mac_ctrl, lambda: rows, mac=True, version="1.6.0")
        self.assertEqual(mac_backend.status(), dict(
            away=True, driving=True, redirecting=True, paused=True,
            active_peer=peer_a.hex(), on="Work Mac",
            linked_peers=[dict(id=peer_a.hex(), name="Work Mac")],
            version="1.6.0",
        ))

        # At home: active_peer and on are None even if owner retains a stale attribute.
        win_ctrl.redirecting = False
        self.assertIsNone(win_backend.status()["active_peer"])
        self.assertIsNone(win_backend.status()["on"])

    def test_desktop_backend_pause_resume_toggle_and_center_home(self):
        class FakeController:
            def __init__(self):
                self.redirecting = True
                self.crossing_paused = False
                self.toggle_calls = 0
                self._desktop = SimpleNamespace(
                    monitors=lambda: [Rect(-1920, 0, 1920, 1080), Rect(0, 0, 2560, 1440)],
                    set_cursor_position=Mock(),
                )

            def set_redirecting(self, value):
                self.redirecting = bool(value)

            def toggle_pause(self):
                self.toggle_calls += 1
                self.crossing_paused = not self.crossing_paused

        controller = FakeController()
        backend = self.control.DesktopBackend(controller, lambda: [])

        # pause/resume are idempotent.
        self.assertTrue(backend.pause(True))
        self.assertTrue(backend.pause(True))
        self.assertEqual(controller.toggle_calls, 1)
        self.assertTrue(backend.resume())
        self.assertTrue(backend.resume())
        self.assertEqual(controller.toggle_calls, 2)
        self.assertTrue(backend.toggle_pause())
        self.assertTrue(controller.crossing_paused)
        self.assertEqual(controller.toggle_calls, 3)

        # center_home brings input home and centres pointer on the primary display.
        self.assertTrue(backend.center_home())
        self.assertFalse(controller.redirecting)
        controller._desktop.set_cursor_position.assert_called_once_with(1280, 720)

        # Explicit center_pointer callback overrides desktop fallback.
        centred = []
        controller.redirecting = True
        custom_backend = self.control.DesktopBackend(
            controller, lambda: [], center_pointer=lambda: centred.append("centred"))
        self.assertTrue(custom_backend.center_home())
        self.assertEqual(centred, ["centred"])

    def test_desktop_backend_center_home_skips_centering_when_home_fails(self):
        centred = []
        controller = SimpleNamespace(redirecting=True, set_redirecting=lambda _v: None)
        backend = self.control.DesktopBackend(
            controller, lambda: [], center_pointer=lambda: centred.append(True))
        self.assertFalse(backend.center_home())
        self.assertEqual(centred, [])

    def test_desktop_backend_toggle_pause_accepts_pending_remote_hold(self):
        owner = SimpleNamespace(crossing_hold_pending=False)

        def toggle():
            owner.crossing_hold_pending = True

        controller = SimpleNamespace(crossing_paused=False, owner=owner, toggle_pause=toggle)
        backend = self.control.DesktopBackend(controller, lambda: [])
        self.assertTrue(backend.toggle_pause())
        self.assertTrue(backend.pause(True))

    def test_main_display_center_selection(self):
        self.assertEqual(
            self.control.main_display_center([Rect(-1920, 0, 1920, 1080), Rect(0, 0, 2560, 1440)]),
            (1280, 720),
        )
        self.assertEqual(
            self.control.main_display_center([{"x": 100, "y": 50, "width": 800, "height": 600}]),
            (500, 350),
        )
        self.assertIsNone(self.control.main_display_center([]))
        self.assertIsNone(self.control.main_display_center([Rect(0, 0, 0, 100)]))


class SocketAndCliTests(unittest.TestCase):
    def setUp(self):
        from core import local_control
        self.control = local_control

    def test_cli_build_payload_for_all_subcommands(self):
        peer = "0123456789abcdef" * 2
        self.assertEqual(beamer_control.build_payload(["status"]),
                         dict(version=1, op="control", command="status"))
        self.assertEqual(beamer_control.build_payload(["home"]),
                         dict(version=1, op="control", command="home"))
        self.assertEqual(beamer_control.build_payload(["come_home"]),
                         dict(version=1, op="control", command="come_home"))
        self.assertEqual(beamer_control.build_payload(["center_home"]),
                         dict(version=1, op="control", command="center_home"))
        self.assertEqual(beamer_control.build_payload(["toggle_pause"]),
                         dict(version=1, op="control", command="toggle_pause"))
        self.assertEqual(beamer_control.build_payload(["resume"]),
                         dict(version=1, op="control", command="resume"))
        self.assertEqual(beamer_control.build_payload(["pause"]),
                         dict(version=1, op="control", command="pause", enabled=True))
        self.assertEqual(beamer_control.build_payload(["pause", "on"]),
                         dict(version=1, op="control", command="pause", enabled=True))
        self.assertEqual(beamer_control.build_payload(["pause", "off"]),
                         dict(version=1, op="control", command="pause", enabled=False))
        self.assertEqual(beamer_control.build_payload(["switch", peer]),
                         dict(version=1, op="control", command="switch", peer=peer))
        self.assertEqual(beamer_control.build_payload(["lens", "on"]),
                         dict(version=1, op="control", command="lens", enabled=True))
        self.assertEqual(beamer_control.build_payload(["lock_all"]),
                         dict(version=1, op="control", command="lock_all"))

        for bad in (["switch", "short"], ["pause", "maybe"], ["lens"], ["resume", "extra"]):
            with self.subTest(bad=bad), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                beamer_control.build_payload(bad)

    def test_cli_main_prints_json_and_sets_exit_code(self):
        out = io.StringIO()
        with patch.object(beamer_control, "request", return_value={"ok": True, "paused": False}):
            with contextlib.redirect_stdout(out):
                code = beamer_control.main(["status"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()), {"ok": True, "paused": False})

        err_out = io.StringIO()
        with patch.object(beamer_control, "request", side_effect=OSError("not running")):
            with contextlib.redirect_stdout(err_out):
                code = beamer_control.main(["status"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(err_out.getvalue())["ok"])

    def test_status_caps_linked_peers_and_handles_missing_controller(self):
        peers = [dict(id=protocol.id_text(bytes([i]) + b"p" * 15), name=f"Peer {i}") for i in range(1, 80)]
        win_ctrl = SimpleNamespace(
            redirecting=False, crossing_paused=False, owner=None,
            links=SimpleNamespace(up=lambda _raw: True),
        )
        backend = self.control.DesktopBackend(win_ctrl, lambda: peers, version="1.6.0")
        self.assertEqual(len(backend.status()["linked_peers"]), self.control.MAX_PEERS)

        empty_backend = self.control.DesktopBackend(None, None, version="1.6.0")
        self.assertEqual(empty_backend.status(), dict(
            away=False, driving=False, redirecting=False, paused=False,
            active_peer=None, on=None, linked_peers=[], version="1.6.0",
        ))

    @unittest.skipIf(os.name == "nt", "POSIX Unix domain socket permissions test")
    def test_same_user_socket_verification_and_bounds(self):
        # macOS AF_UNIX path limit is 104 bytes, so keep the temp directory short.
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            sock_path = Path(folder) / "beamer.sock"
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                server.bind(str(sock_path))
                server.listen(4)
                os.chmod(sock_path, 0o600)
                self.assertEqual(self.control.verify_same_user_socket(sock_path), sock_path)

                # Group/other accessible socket is rejected.
                os.chmod(sock_path, 0o644)
                with self.assertRaises(PermissionError):
                    self.control.verify_same_user_socket(sock_path)
                os.chmod(sock_path, 0o600)

                # Symlink to a valid socket is rejected.
                link_path = Path(folder) / "link.sock"
                link_path.symlink_to(sock_path)
                with self.assertRaises(PermissionError):
                    self.control.verify_same_user_socket(link_path)

                # Non-socket regular file is rejected.
                regular = Path(folder) / "regular"
                regular.write_text("not a socket", encoding="utf-8")
                os.chmod(regular, 0o600)
                with self.assertRaises(PermissionError):
                    self.control.verify_same_user_socket(regular)

                # Different UID is rejected.
                fake_stat = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600, st_uid=os.getuid() + 1)
                with patch("os.lstat", return_value=fake_stat):
                    with self.assertRaises(PermissionError):
                        self.control.verify_same_user_socket(sock_path)

                # End-to-end bounded request/response over the verified 0o600 socket.
                backend = Backend()
                responses_to_send = []

                def serve(count):
                    for _ in range(count):
                        conn, _ = server.accept()
                        with conn:
                            line = conn.makefile("rb").readline(self.control.MAX_REQUEST_BYTES + 1)
                            if responses_to_send:
                                conn.sendall(responses_to_send.pop(0))
                            else:
                                req = json.loads(line)
                                resp = self.control.handle_request(req, backend)
                                conn.sendall(json.dumps(resp).encode("utf-8") + b"\n")

                worker = threading.Thread(target=serve, args=(3,), daemon=True)
                worker.start()
                with patch.object(feature_flags, "LOCAL_CONTROL_ENABLED", True):
                    reply = beamer_control.request(
                        beamer_control.build_payload(["toggle_pause"]), socket_path=sock_path)
                    self.assertTrue(reply["ok"])
                    self.assertTrue(reply["paused"])

                    # Oversized response is rejected.
                    responses_to_send.append(b'{"ok":true,"pad":"' + b"x" * self.control.MAX_RESPONSE_BYTES + b'"}\n')
                    with self.assertRaises(ValueError):
                        beamer_control.request(
                            beamer_control.build_payload(["status"]), socket_path=sock_path)

                    # Response without trailing newline is rejected.
                    responses_to_send.append(b'{"ok":true}')
                    with self.assertRaises(ValueError):
                        beamer_control.request(
                            beamer_control.build_payload(["status"]), socket_path=sock_path)
                worker.join(timeout=2.0)

                # Oversized request is rejected before connecting.
                with self.assertRaises(ValueError):
                    beamer_control.request({"pad": "x" * self.control.MAX_REQUEST_BYTES}, socket_path=sock_path)
            finally:
                server.close()
