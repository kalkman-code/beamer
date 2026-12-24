"""Foundation-only transport checks; no AppKit import, app launch, install or registration."""
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import socket
import subprocess
import sys
import tempfile
import threading
import unittest


ROOT = Path(__file__).resolve().parents[3]
NATIVE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def source_module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "mac_app" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.working = tempfile.TemporaryDirectory(prefix=".ipc-test-", dir=NATIVE)
        cls.binary = str(Path(cls.working.name) / "probe")
        coverage_dir = os.environ.get("BEAMER_NATIVE_COVERAGE_DIR")
        coverage_flags = []
        if coverage_dir:
            cls.binary = str(Path(coverage_dir) / "ipc-probe")
            coverage_flags = ["-fprofile-instr-generate", "-fcoverage-mapping"]
        subprocess.run(["xcrun", "clang", "-fobjc-arc", "-fblocks", "-O1", *coverage_flags, "-framework", "Foundation",
                        str(NATIVE / "BeamIPC.m"), str(NATIVE / "tests/probe.m"), "-o", cls.binary], check=True)
        cls.instance = source_module("instance_signal")

    @classmethod
    def tearDownClass(cls):
        cls.working.cleanup()

    def probe(self, path, payload=None):
        result = subprocess.run([self.binary, str(path), json.dumps(payload or {"version": 1, "op": "peers"})],
                                capture_output=True, timeout=5, check=False)
        return result.returncode, json.loads(result.stdout)

    def test_native_client_talks_to_actual_instance_server_and_keeps_activate(self):
        path = Path(".beamto-native-test.sock")
        activated = threading.Event()
        requests = []

        def handle(payload):
            requests.append(payload)
            return {"ok": True, "peers": [{"id": "1" * 32, "name": "Office ✓", "available": True}]}

        server = self.instance.InstanceSignalServer(path, activated.set, handle)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            code, reply = self.probe(path)
            self.assertEqual(code, 0)
            self.assertEqual(reply["peers"][0]["name"], "Office ✓")
            self.assertEqual(requests, [{"version": 1, "op": "peers"}])
            self.assertTrue(self.instance.request_running_instance(path))
            self.assertTrue(activated.wait(1))
        finally:
            server.close()
            worker.join(1)

    def test_stopped_app_is_actionable_and_does_not_create_anything(self):
        path = Path(".beamto-absent.sock")
        code, reply = self.probe(path)
        self.assertEqual(code, 1)
        self.assertIn("Open Beamer", reply["error"])
        self.assertFalse(path.exists())

    def test_crash_left_socket_is_not_readiness_and_rebind_recovers(self):
        path = Path(".beamto-stale.sock")
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            stale.bind(str(path))
        finally:
            stale.close()
        self.assertTrue(path.exists())
        try:
            code, reply = self.probe(path)
            self.assertEqual(code, 1)
            self.assertFalse(reply["ok"])
            server = self.instance.InstanceSignalServer(
                path, lambda: None, lambda payload: {"ok": True, "peers": []})
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                self.assertEqual(self.probe(path), (0, {"ok": True, "peers": []}))
            finally:
                server.close()
                worker.join(1)
        finally:
            path.unlink(missing_ok=True)

    def test_malformed_truncated_oversize_and_nonboolean_response_are_rejected(self):
        for response in (b"not-json\n", b'{"ok":true}', b"x" * 1048577,
                         b'{"ok":1,"peers":[]}\n', b'{"ok":true}\n{}\n'):
            with self.subTest(length=len(response)):
                path = Path(".beamto-invalid-native.sock")
                listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                listener.bind(str(path))
                listener.listen(1)

                def respond():
                    with listener.accept()[0] as peer:
                        peer.recv(1024)
                        try:
                            peer.sendall(response)
                        except (BrokenPipeError, ConnectionResetError):
                            pass

                worker = threading.Thread(target=respond, daemon=True)
                worker.start()
                try:
                    code, reply = self.probe(path)
                    self.assertEqual(code, 1)
                    self.assertFalse(reply["ok"])
                finally:
                    listener.close()
                    worker.join(1)
                    path.unlink(missing_ok=True)

    def test_same_user_socket_has_private_mode_and_bad_request_never_reaches_app(self):
        path = Path(".beamto-input-native.sock")
        seen = []
        server = self.instance.InstanceSignalServer(path, lambda: None, lambda payload: seen.append(payload))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            for raw in (b"not-json\n", b'{"version":1,"version":1,"op":"peers"}\n', b"{}"):
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.connect(str(path))
                    client.sendall(raw)
                    client.shutdown(socket.SHUT_WR)
                    self.assertFalse(json.loads(client.makefile("rb").readline())["ok"])
            self.assertEqual(seen, [])
        finally:
            server.close()
            worker.join(1)

    def test_packaging_declares_finder_files_and_signs_nested_bundle_before_parent(self):
        info = plistlib.loads((NATIVE / "Info.plist").read_bytes())
        service, = info["NSServices"]
        self.assertEqual(service["NSMessage"], "beamTo")
        self.assertEqual(service["NSSendFileTypes"], ["public.item"])
        self.assertEqual(service["NSRequiredContext"], {"NSApplicationIdentifier": "com.apple.finder"})
        self.assertTrue(service["NSRestricted"])
        build = (ROOT / "mac_app/build_dmg.sh").read_text()
        self.assertIn('"$SCRIPT_DIR/sign_app.sh" "$APP"', build)
        sign = (ROOT / "mac_app/sign_app.sh").read_text()
        self.assertIn('"$APP/Contents/MacOS/BeamerFinder.app" || return 1', sign)
        self.assertLess(sign.index('"$APP/Contents/MacOS/BeamerFinder.app" || return 1'),
                        sign.index('--entitlements "$entitlements" --identifier "$BUNDLE_ID" "$APP"'))


if __name__ == "__main__":
    unittest.main()
