"""Two isolated beta copies: 200 acknowledged cycles per production data path.

BEAMER_STRESS_RECEIPTS optionally retains JSON measurements outside the temporary profiles.
No desktop toolkit, installed settings, clipboard or real input is used.
"""

import hashlib
import errno
from contextlib import ExitStack
import json
import os
from pathlib import Path
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock
import uuid

from core import return_edge
from core.file_transfer import MAX_RECORDS
from core.tests.test_clipboard import _png_with_padding
from core.tests.app_methods import load_methods


ROOT = Path(__file__).resolve().parents[2]
CYCLES = 200


class Copy:
    def __init__(self, test, index, root):
        self.test = test
        self.root = root
        root.mkdir()
        env = dict(os.environ)
        # Each child installs the unchanged guard before selecting its own profile.
        env.update(json.loads(env.get("BEAMER_TEST_INSTALLED_PROFILE", "{}")))
        for suffix in ("home", "roaming", "local", "temp"):
            directory = root / suffix
            directory.mkdir(exist_ok=True)
        env["PYTHONPATH"] = str(ROOT)
        env["QT_QPA_PLATFORM"] = "offscreen"
        self.responses = queue.Queue()
        self.requests = queue.Queue()
        self.errors = (root / "stderr.log").open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            [sys.executable, "-u", "-m", "core.tests.stress_peer", str(index), str(root)],
            cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=self.errors, text=True, encoding="utf-8", bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        test.addCleanup(self.close)
        self.reader = threading.Thread(target=self.read, name=f"stress-copy-{index}", daemon=True)
        self.writer = threading.Thread(target=self.write, name=f"stress-write-{index}", daemon=True)
        self.reader.start()
        self.writer.start()
        ready = self.reply()
        self.port, self.version = ready["port"], ready["version"]

    def read(self):
        for line in self.process.stdout:
            self.responses.put(line)
        self.responses.put(None)

    def write(self):
        try:
            for line in iter(self.requests.get, None):
                self.process.stdin.write(line)
                self.process.stdin.flush()
        except (OSError, ValueError) as error:
            self.responses.put(json.dumps({"ok": False, "error": str(error)}))

    def reply(self):
        try:
            line = self.responses.get(timeout=15)
        except queue.Empty:
            self.process.kill()
            self.process.wait(timeout=5)
            self.test.fail(f"Stress copy hung; PID {self.process.pid}; {self.diagnostics()}")
        self.test.assertIsNotNone(line, f"Stress copy exited: {self.diagnostics()}")
        result = json.loads(line)
        self.test.assertTrue(result["ok"], result.get("error"))
        return result["value"]

    def call(self, op, **fields):
        self.requests.put(json.dumps({"op": op, **fields}) + "\n")
        return self.reply()

    def diagnostics(self):
        return (self.root / "stderr.log").read_text(encoding="utf-8")[-12000:]

    def close(self):
        if self.errors.closed:
            return
        try:
            if self.process.poll() is None:
                result = self.call("close")
                self.test.assertEqual(result["threads"], ["MainThread"], result)
                self.process.wait(timeout=10)
            self.test.assertEqual(self.process.returncode, 0, self.diagnostics())
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait(timeout=5)
            self.requests.put(None)
            self.writer.join(timeout=2)
            self.reader.join(timeout=2)
            with ExitStack() as closing:
                closing.callback(self.errors.close)
                closing.callback(self.process.stdout.close)
                closing.callback(self.process.stdin.close)
        self.test.assertFalse(self.writer.is_alive(), "Stress stdin writer leaked")
        self.test.assertFalse(self.reader.is_alive(), "Stress stdout reader leaked")


class HarnessSafetyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).parent / f"pair-stress-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)

    def test_connector_rejects_other_ports_and_hosts_before_socket_access(self):
        peer = load_methods("core/tests/stress_peer.py", "Peer", ["dial"],
                            {"errno": errno, "socket": socket})()
        peer.endpoint = ("127.0.0.1", 40001)
        with mock.patch.object(socket, "create_connection") as connect:
            for address in (("127.0.0.1", 24822), ("127.0.0.1", 24820), ("192.0.2.1", 40001)):
                with self.assertRaises(OSError):
                    peer.dial(address, timeout=.1)
            connect.assert_not_called()
            self.assertIs(peer.dial(peer.endpoint, timeout=.1), connect.return_value)
            connect.assert_called_once_with(peer.endpoint, .1)

    def test_response_deadline_kills_copy_even_when_stdin_is_blocked(self):
        copy = Copy(self, 0, self.root / "0")
        get = copy.responses.get
        with mock.patch.object(copy.process.stdin, "write", side_effect=lambda line: copy.process.wait(timeout=2)), \
                mock.patch.object(copy.responses, "get", side_effect=lambda **kwargs: get(timeout=.05)):
            with self.assertRaisesRegex(AssertionError, "Stress copy hung"):
                copy.call("status")
        self.assertIsNotNone(copy.process.poll())
        with self.assertRaises(AssertionError):
            copy.close()
        self.assertTrue(copy.process.stdin.closed)
        self.assertTrue(copy.process.stdout.closed)
        self.assertTrue(copy.errors.closed)
        self.assertFalse(copy.writer.is_alive())
        self.assertFalse(copy.reader.is_alive())

    def test_failed_close_still_releases_process_pipes_and_threads(self):
        copy = Copy(self, 0, self.root / "0")
        with mock.patch.object(copy, "call", side_effect=AssertionError("synthetic close failure")):
            with self.assertRaisesRegex(AssertionError, "synthetic close failure"):
                copy.close()
        self.assertIsNotNone(copy.process.poll())
        self.assertTrue(copy.process.stdin.closed)
        self.assertTrue(copy.process.stdout.closed)
        self.assertTrue(copy.errors.closed)
        self.assertFalse(copy.writer.is_alive())
        self.assertFalse(copy.reader.is_alive())

    def test_broken_stdin_close_still_closes_stdout_and_log(self):
        copy = Copy(self, 0, self.root / "0")
        close = copy.process.stdin.close

        def broken_close():
            close()
            raise BrokenPipeError("synthetic flush failure")

        with mock.patch.object(copy.process.stdin, "close", side_effect=broken_close):
            with self.assertRaisesRegex(BrokenPipeError, "synthetic flush failure"):
                copy.close()
        self.assertTrue(copy.process.stdout.closed)
        self.assertTrue(copy.errors.closed)


class PairStressTests(unittest.TestCase):
    def setUp(self):
        # Python 3.14's Windows mode 0700 excludes the restricted test process from its own folder.
        self.root = Path(__file__).parent / f"pair-stress-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.copies = [Copy(self, index, self.root / str(index)) for index in range(2)]
        self.assertNotEqual(self.copies[0].port, self.copies[1].port)
        for one, other in (self.copies, self.copies[::-1]):
            self.assertEqual(one.version, (ROOT / "VERSION").read_text().strip())
            one.call("connect", port=other.port)
        for copy in self.copies:
            self.until(lambda copy=copy: (status := copy.call("status"))["live"] and status["inbound"] == 1)
        self.samples = []
        self.latencies = []

    def until(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(.005)
        self.fail(f"Stress operation timed out: {[copy.call('status') for copy in self.copies]}")

    def sample(self, index):
        for copy in self.copies:
            status = copy.call("status")
            self.assertEqual(status["errors"], [])
            self.assertTrue(status["live"])
            self.assertTrue(all(count <= MAX_RECORDS for count in status["records"].values()), status)
            copy.call("clear")
        if index in (49, 99, 149, 199):
            self.samples.append({"cycle": index + 1, "copies": [copy.call("sample") for copy in self.copies]})

    def receipt(self, kind):
        for index in range(2):
            first, last = [sample["copies"][index] for sample in (self.samples[0], self.samples[-1])]
            self.assertLessEqual(len(last["threads"]), len(first["threads"]) + 1, self.samples)
            if sys.platform == "win32":
                self.assertLessEqual(last["handles"], first["handles"] + 2, self.samples)
                self.assertLess(last["private_bytes"] - first["private_bytes"], 16 * 1024 * 1024, self.samples)
        result = {"kind": kind, "cycles": CYCLES, "version": self.copies[0].version,
                  "ports": [copy.port for copy in self.copies], "resources": self.samples,
                  "latency_ms": {"max": round(max(self.latencies) * 1000, 2),
                                 "p95": round(sorted(self.latencies)[int(.95 * len(self.latencies))] * 1000, 2)}}
        if directory := os.environ.get("BEAMER_STRESS_RECEIPTS"):
            path = Path(directory)
            path.mkdir(parents=True, exist_ok=True)
            (path / f"{kind}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result), flush=True)

    def focus(self, source, target):
        source.call("go")
        self.until(lambda: target.call("status")["driven"])

    def home(self, source, target):
        source.call("home")
        self.until(lambda: not target.call("status")["driven"] and source.call("status")["on"] is None)

    def test_200_crossing_round_trips(self):
        sides = list(return_edge.EDGES)
        for index in range(CYCLES):
            with self.subTest(cycle=index):
                source, target = self.copies if (index // 4) % 2 == 0 else self.copies[::-1]
                side, along = sides[index % 4], (.2, .5, .8)[index % 3]
                back = return_edge.OPPOSITE[side]
                target.call("arm", side=back)
                started = time.monotonic()
                source.call("cross", side=side, along=along)
                self.until(lambda: target.call("status")["driven"])
                self.until(lambda: target.call("status")["arrivals"] > 0)
                x, y = int(1920 * along), int(1080 * along)
                expected = {"left": [0, y], "right": [1919, y],
                            "top": [x, 0], "bottom": [x, 1079]}[back]
                self.assertEqual(target.call("status")["cursor"], expected)
                target.call("point", side=back, along=along)
                # Keep pushing through the production arrival grace, as a held pointer does.
                def returned():
                    source.call("move", side=back)
                    return source.call("status")["on"] is None
                self.until(returned)
                self.until(lambda: not target.call("status")["driven"])
                self.latencies.append(time.monotonic() - started)
                self.sample(index)
        self.receipt("crossing")

    def test_200_rich_clipboard_copies(self):
        image = _png_with_padding(70000)
        for index in range(CYCLES):
            with self.subTest(cycle=index):
                source, target = self.copies if index % 2 == 0 else self.copies[::-1]
                self.focus(source, target)
                text = (f"STRESS {index}: café 日本語 Україна\n" * (1 + index % 5)).encode()
                reps = {"text/plain": text, "text/html": b"<p>" + text + b"</p>",
                        "text/rtf": b"{\\rtf1 STRESS}", "image/png": image}
                expected = {mime: hashlib.sha256(raw).hexdigest() for mime, raw in reps.items()}
                applies = target.call("status")["applies"]
                started = time.monotonic()
                source.call("clipboard", reps={mime: raw.hex() for mime, raw in reps.items()})
                self.until(lambda: source.call("status")["clipboard"]["state"] == "complete")
                status = target.call("status")
                self.assertEqual(status["hashes"], expected)
                self.assertEqual(status["applies"], applies + 1)
                self.latencies.append(time.monotonic() - started)
                self.home(source, target)
                self.sample(index)
        self.receipt("clipboard")

    def test_200_file_transfers(self):
        for index in range(CYCLES):
            with self.subTest(cycle=index):
                source, target = self.copies if index % 2 == 0 else self.copies[::-1]
                path = source.root / f"payload-{index}-日本語.bin"
                size = (0, 1, 16385, 65537, 131089)[index % 5]
                payload = (bytes(range(256)) * (size // 256 + 1))[:size]
                path.write_bytes(payload)
                started = time.monotonic()
                ident = source.call("offer", paths=[str(path)])
                def row(copy):
                    return next((row for row in copy.call("status")["files"] if row["id"] == ident), {})
                self.until(lambda: row(target).get("state") == "offered")
                self.assertFalse(list((target.root / "received").rglob(path.name)), "Bytes published before consent")
                target.call("accept", id=ident)
                self.until(lambda: row(source).get("state") == row(target).get("state") == "complete")
                received = row(target)
                saved = Path(received["path"]) / path.name
                self.assertEqual(saved.stat().st_size, size)
                self.assertEqual(hashlib.sha256(saved.read_bytes()).digest(), hashlib.sha256(payload).digest())
                self.assertEqual(received["done"], received["total"])
                self.assertEqual(list((target.root / "received").glob(".beamer-*")), [])
                self.latencies.append(time.monotonic() - started)
                self.sample(index)
        self.receipt("files")


if __name__ == "__main__":
    unittest.main()
