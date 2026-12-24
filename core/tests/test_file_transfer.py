"""Pure-core transfers: no GUI, sockets, or platform bindings."""
import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from core.file_transfer import FileTransfers, validate_manifest
from core import file_transfer
from core.tests import made_up_time, waiting


@made_up_time.each_test
class ClipboardStatusTests(unittest.TestCase):
    def test_offer_explains_the_limit_even_when_the_size_rounds_down(self):
        offer = dict(direction="receive", state="offered", total=50_000_001, clipboard_over_limit=True)
        self.assertEqual(file_transfer.byte_count(offer["total"]), "50.0 MB")
        self.assertIn("Exceeds the copy-paste limit", file_transfer.clipboard_status_suffix(offer))
        offer["clipboard_limit"] = 50_000_000
        self.assertIn("Exceeds the 50.0 MB copy-paste limit", file_transfer.clipboard_status_suffix(offer))
        self.assertEqual(file_transfer.clipboard_status_suffix(dict(offer, direction="send")), "")
        self.assertEqual(file_transfer.clipboard_status_suffix(dict(offer, state="transferring")), "")

    def test_over_limit_offer_explains_when_both_sizes_round_to_the_same_label(self):
        offer = dict(direction="receive", state="offered", clipboard_limit=50_000_000,
                     clipboard_over_limit=True)
        for excess, label in ((1, "1 B"), (12_000, "12.0 KB")):
            with self.subTest(excess=excess):
                offer["total"] = offer["clipboard_limit"] + excess
                self.assertEqual(file_transfer.byte_count(offer["total"]), "50.0 MB")
                self.assertEqual(file_transfer.clipboard_status_suffix(offer),
                                 f"\nExceeds the 50.0 MB copy-paste limit by {label}. Accept to save instead.")
        offer["total"] = 51_000_000
        self.assertEqual(file_transfer.clipboard_status_suffix(offer),
                         "\nExceeds the 50.0 MB copy-paste limit. Accept to save instead.")

    def test_paste_requires_a_completed_receive_and_successful_clipboard_write(self):
        item = dict(direction="receive", state="complete", clipboard_populated=True)
        self.assertIn("Ready to paste", file_transfer.clipboard_status_suffix(item))
        for change in (dict(clipboard_populated=False), dict(state="offered"), dict(direction="send")):
            self.assertEqual(file_transfer.clipboard_status_suffix(dict(item, **change)), "")


@made_up_time.each_test
class PeerGenerationTests(unittest.TestCase):
    def setUp(self):
        self.endpoint = FileTransfers(lambda *_: True, lambda: {"files_receive": True})
        self.addCleanup(self.endpoint.close)
        self.enterContext(mock.patch.object(self.endpoint, "_start_worker"))

    def drain_local(self):
        while self.endpoint._local:
            key = next(iter(self.endpoint._local))
            action, args = self.endpoint._local.pop(key)
            action(*args)

    def test_sender_receives_paste_outcome_only_for_the_current_file_offer(self):
        peer, ident = b"p" * 16, "a" * 32
        self.endpoint.peer_up(peer, ["files_v1"])
        self.drain_local()
        notices = []
        self.endpoint._send_notice = notices.append
        transfer = self.endpoint._new(ident, peer, "send")
        transfer.update(clipboard=True, manifest=[{}], digest="b" * 64, state="awaiting_accept")
        for _ in range(2):
            self.endpoint._receive(peer, dict(kind="manifest_ack", id=ident, next=1, paste="limit"))
        transfer.update(accepted=True, state="transferring")
        for _ in range(2):
            self.endpoint._receive(peer, dict(kind="complete", id=ident, manifest="b" * 64, paste="failed"))
        self.assertEqual([row["state"] for row in notices], ["paste_limit", "paste_failed"])
        self.assertEqual(transfer["state"], "complete")

    def test_dragged_desktop_omits_implicit_metadata_but_keeps_explicit_selection(self):
        with tempfile.TemporaryDirectory() as work:
            desktop = Path(work) / "Desktop"
            desktop.mkdir()
            metadata = desktop / "desktop.ini"
            metadata.write_bytes(b"x" * 69)
            (desktop / ".DS_Store").touch()
            (desktop / "Thumbs.db").touch()
            (desktop / "Report.txt").write_text("dragged file")
            selected = threading.Event()
            entries, _ = FileTransfers._scan([desktop], 1024, selected, drag=True)
            self.assertEqual({entry["path"] for entry in entries}, {"Desktop", "Desktop/Report.txt"})
            entries, _ = FileTransfers._scan([metadata], 1024, selected, drag=True)
            self.assertEqual([(entry["path"], entry["size"]) for entry in entries], [("desktop.ini", 69)])

    def test_forgotten_peer_generations_do_not_accumulate(self):
        for number in range(file_transfer.MAX_PEERS * 4):
            peer = number.to_bytes(16, "big")
            self.endpoint.peer_up(peer, ["files_v1"])
            self.drain_local()
            self.endpoint.peer_down(peer)
            self.drain_local()
            self.endpoint.forget_peer(peer)
            self.drain_local()
            self.assertFalse(self.endpoint._known_peers)
            self.assertFalse(self.endpoint._peer_epochs)

    def test_old_queued_frame_is_rejected_after_forget_and_repair(self):
        peer = b"p" * 16
        self.endpoint.peer_up(peer, ["files_v1"])
        self.drain_local()
        frame = {"kind": "offer", "id": "1" * 32, "manifest": "2" * 64,
                 "count": 1, "total": 0, "name": "Synthetic empty folder"}
        self.endpoint.receive(peer, {"type": "file", "data": frame})
        queued, args = self.endpoint._queue.get_nowait()
        self.endpoint.forget_peer(peer)
        self.drain_local()
        self.endpoint.peer_up(peer, ["files_v1"])
        self.drain_local()
        queued(*args)
        self.assertFalse(self.endpoint._states)
        self.endpoint.receive(peer, {"type": "file", "data": frame})
        current, current_args = self.endpoint._queue.get_nowait()
        current(*current_args)
        self.assertIn(frame["id"], self.endpoint._states)

    def test_old_queued_drop_is_rejected_after_forget_and_repair(self):
        peer, ident = b"p" * 16, "3" * 32
        self.endpoint.peer_up(peer, ["files_v1"])
        self.drain_local()
        self.endpoint._events[ident] = threading.Event()
        self.endpoint.notify_drop(peer, ident)
        queued, args = self.endpoint._local.pop(("_notify_drop", ident))
        self.endpoint.forget_peer(peer)
        self.drain_local()
        self.endpoint.peer_up(peer, ["files_v1"])
        self.drain_local()
        with mock.patch.object(self.endpoint, "_settings") as settings:
            queued(*args)
        settings.assert_not_called()


@made_up_time.each_test
class TransfersTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="files-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.a_id, self.b_id = b"a" * 16, b"b" * 16
        self.frames = []
        self.hold = []
        self.drop_ack = False
        self.settings = {"files_receive": True, "files_max_mib": 2,
                         "files_destination": str(self.root / "received")}
        def send_a(peer, message):
            self.frames.append(message)
            if self.hold is not None and message["data"]["kind"] == "chunk":
                self.hold.append(message)
                return True
            self.b.receive(self.a_id, message)
            return True
        def send_b(peer, message):
            self.frames.append(message)
            if self.drop_ack and message["data"]["kind"] == "ack":
                return True
            self.a.receive(self.b_id, message)
            return True
        self.a = FileTransfers(send_a, lambda: self.settings.copy())
        self.b = FileTransfers(send_b, lambda: self.settings.copy())
        self.addCleanup(self.a.close)
        self.addCleanup(self.b.close)
        self.a.peer_up(self.b_id, ["files_v1"])
        self.b.peer_up(self.a_id, ["files_v1"])

    def test_temp_root_uses_system_temp_directory(self):
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.assertNotEqual(self.root.resolve().parent, Path(__file__).resolve().parent)

    def test_decimal_limits_preserve_profile_keys_and_cap_staging(self):
        self.assertEqual(self.a._limit(), 2_000_000)
        self.assertEqual(self.a._limit({"files_max_mib": 65536}), 65_536_000_000)
        self.assertEqual(self.a._clipboard_paste_limit(), 2_000_000)
        self.settings["clipboard_file_paste_max_mb"] = 1
        self.assertEqual(self.a._clipboard_paste_limit(), 1_000_000)

    def wait(self, predicate, timeout=6):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            result = predicate()
            if result:
                return result
            time.sleep(.01)
        self.fail(f"Timed out: a={self.a.snapshot()}, b={self.b.snapshot()}")

    def row(self, endpoint, ident):
        return next((x for x in endpoint.snapshot() if x["id"] == ident), {})

    def offer(self, path):
        ident = self.a.offer(self.b_id, [str(path)])
        self.wait(lambda: self.row(self.b, ident).get("state") == "offered")
        return ident

    def test_a_peer_cannot_park_offers_that_block_every_transfer(self):
        # Four unaccepted offers from one peer filled the four slots for both directions, for ever.
        paths = []
        for n in range(4):
            path = self.root / f"park-{n}.txt"
            path.write_bytes(b"x")
            paths.append(path)
        first, second = self.offer(paths[0]), self.offer(paths[1])
        third = self.a.offer(self.b_id, [str(paths[2])])
        self.wait(lambda: self.row(self.a, third).get("state") == "rejected")
        self.assertEqual(self.row(self.a, third)["error"], "Too many offers are waiting from this computer")
        self.assertEqual([self.row(self.b, ident)["state"] for ident in (first, second)], ["offered", "offered"])
        with mock.patch.object(file_transfer, "OFFER_TIMEOUT_SECONDS", 0.2):
            self.wait(lambda: all(self.row(end, ident).get("state") == "rejected"
                                  for end in (self.a, self.b) for ident in (first, second)))
        self.assertEqual(self.row(self.b, first)["error"], "The offer expired")
        fourth = self.offer(paths[3])
        self.assertEqual(self.row(self.b, fourth)["state"], "offered")

    def test_the_accept_row_is_named_from_the_manifest_not_the_offer(self):
        # A peer could label a `.command` file "Family photos (2 JPEGs)" and the Accept row showed it.
        path = self.root / "IMG_0001.jpg.command"
        path.write_bytes(b"echo hi\n")
        original = self.b.receive
        def spoofing_receive(peer, message):
            if message["data"]["kind"] == "offer":
                message = {**message, "data": {**message["data"], "name": "Family photos (2 JPEGs)"}}
            return original(peer, message)
        self.b.receive = spoofing_receive
        ident = self.offer(path)
        self.assertEqual(self.row(self.b, ident)["name"], "IMG_0001.jpg.command")
        self.assertEqual(self.row(self.a, ident)["name"], "IMG_0001.jpg.command")

    def test_replaying_a_manifest_does_not_renew_an_unanswered_offer(self):
        path = self.root / "replayed.txt"
        path.write_bytes(b"x")
        ident = self.offer(path)
        page = next(frame for frame in self.frames if frame["data"]["kind"] == "manifest")
        offered_at = self.b._states[ident]["offered_at"]
        self.b.receive(self.a_id, page)
        self.wait(lambda: sum(frame["data"]["kind"] == "manifest_ack" for frame in self.frames) >= 2)
        self.assertEqual(self.b._states[ident]["offered_at"], offered_at)

    def test_source_context_covers_scan_reopened_and_cached_reads(self):
        path = self.root / "context.txt"
        path.write_bytes(b"a" * (file_transfer.CHUNK_BYTES + 1))
        local = threading.local()
        entered = []
        @contextmanager
        def source_context():
            self.assertFalse(getattr(local, "active", False))
            local.active = True
            entered.append(threading.current_thread().name)
            try:
                yield
            finally:
                local.active = False
        original_open, original_fdopen = file_transfer._open_regular, os.fdopen
        def guarded_open(source, *args, **kwargs):
            if Path(source) == path:
                self.assertTrue(getattr(local, "active", False))
            return original_open(source, *args, **kwargs)
        class GuardedReader:
            def __init__(self, stream):
                self.stream = stream
            def __getattr__(self, name):
                return getattr(self.stream, name)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.stream.close()
            def read(reader, length):
                self.assertTrue(getattr(local, "active", False))
                return reader.stream.read(length)
        def guarded_fdopen(fd, mode, *args, **kwargs):
            stream = original_fdopen(fd, mode, *args, **kwargs)
            return GuardedReader(stream) if mode == "rb" else stream
        with mock.patch.object(file_transfer, "_open_regular", side_effect=guarded_open), \
                mock.patch.object(file_transfer.os, "fdopen", side_effect=guarded_fdopen):
            ident = self.a.offer(self.b_id, [str(path)], source_context=source_context)
            self.wait(lambda: self.row(self.b, ident).get("state") == "offered")
            self.b.accept(ident)
            self.wait(lambda: len(self.hold) == 1)
            first = self.hold.pop()
            self.b.receive(self.a_id, first)
            self.wait(lambda: len(self.hold) == 1)
            self.b.receive(self.a_id, self.hold.pop())
            self.wait(lambda: self.row(self.a, ident).get("state") == "complete")
        self.assertTrue(any("scan" in thread for thread in entered))
        self.assertGreaterEqual(len(entered), 4)

    def test_source_context_denial_after_offer_sends_no_file_bytes(self):
        path = self.root / "denied.txt"
        path.write_bytes(b"private")
        denied = threading.Event()
        @contextmanager
        def source_context():
            if denied.is_set():
                raise PermissionError("Source access denied")
            yield
        ident = self.a.offer(self.b_id, [str(path)], source_context=source_context)
        self.wait(lambda: self.row(self.b, ident).get("state") == "offered")
        denied.set()
        self.b.accept(ident)
        self.wait(lambda: self.row(self.a, ident).get("state") == "error")
        self.assertEqual([], self.hold)

    def test_source_context_covers_final_directory_check(self):
        folder = self.root / "empty"
        folder.mkdir()
        local = threading.local()
        checks = []
        @contextmanager
        def source_context():
            local.active = True
            try:
                yield
            finally:
                local.active = False
        original = Path.lstat
        def guarded_lstat(source, *args, **kwargs):
            if source == folder:
                self.assertTrue(getattr(local, "active", False))
                checks.append(threading.current_thread().name)
            return original(source, *args, **kwargs)
        with mock.patch.object(Path, "lstat", guarded_lstat):
            ident = self.a.offer(self.b_id, [str(folder)], source_context=source_context)
            self.wait(lambda: self.row(self.b, ident).get("state") == "offered")
            self.b.accept(ident)
            self.wait(lambda: self.row(self.a, ident).get("state") == "complete")
        self.assertGreaterEqual(len(checks), 3)

    def test_source_context_denial_closes_cached_source_handle(self):
        path = self.root / "revoked.txt"
        path.write_bytes(b"a" * (file_transfer.CHUNK_BYTES + 1))
        denied = threading.Event()
        @contextmanager
        def source_context():
            if denied.is_set():
                raise PermissionError("Source access denied")
            yield
        ident = self.a.offer(self.b_id, [str(path)], source_context=source_context)
        self.wait(lambda: self.row(self.b, ident).get("state") == "offered")
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        cached = self.a._states[ident]["source_handle"][1]
        denied.set()
        self.b.receive(self.a_id, self.hold.pop())
        self.wait(lambda: self.row(self.a, ident).get("state") == "error")
        self.assertTrue(cached.closed)
        self.assertEqual([], self.hold)

    def test_phone_source_policy_is_rechecked_by_asynchronous_scanner(self):
        folder = self.root / "folder"
        folder.mkdir()
        (folder / "private.txt").write_bytes(b"not a root file")
        ident = self.a.offer(self.b_id, [str(folder)], regular_files_only=True)
        self.wait(lambda: self.row(self.a, ident).get("state") == "error")
        self.assertIn("zip folders", self.row(self.a, ident)["error"])
        self.assertEqual([], self.frames)

    def test_regular_file_target_disconnect_during_preparation_does_not_queue_a_future_offer(self):
        path = self.root / "private.txt"
        path.write_bytes(b"abc")
        scanning, release = threading.Event(), threading.Event()
        original = self.a._scan
        def delayed(*args, **kwargs):
            scanning.set()
            release.wait(3)
            return original(*args, **kwargs)
        with mock.patch.object(self.a, "_scan", side_effect=delayed):
            ident = self.a.offer(self.b_id, [str(path)], regular_files_only=True)
            self.assertTrue(waiting.happened(scanning))
            self.a.peer_down(self.b_id)
            self.wait(lambda: self.row(self.a, ident).get("state") == "paused")
            release.set()
            self.wait(lambda: self.row(self.a, ident).get("state") == "error")
        self.a.peer_up(self.b_id, ["files_v1"])
        self.wait(lambda: self.a._peers.get(self.b_id))
        self.assertEqual("error", self.row(self.a, ident)["state"])
        expected_target = "Phone" if file_transfer.feature_flags.PHONE_FEATURES else "Destination"
        self.assertEqual(f"{expected_target} disconnected while preparing. Drop the files again.",
                         self.row(self.a, ident)["error"])
        self.assertFalse(any(frame["data"]["kind"] == "offer" for frame in self.frames))

    def test_source_preparation_failure_does_not_log_names_or_absolute_paths(self):
        missing = self.root / "confidential-report.txt"
        with self.assertLogs("Beamer.files", level="INFO") as logs:
            ident = self.a.offer(self.b_id, [str(missing)], regular_files_only=True)
            self.wait(lambda: self.row(self.a, ident).get("state") == "error")
        output = "\n".join(logs.output)
        self.assertNotIn("confidential-report.txt", output)
        self.assertNotIn(str(self.root), output)
        self.assertEqual([], self.frames)

    def test_explicit_accept_and_empty_folders_and_bounded_stop_wait(self):
        folder = self.root / "project"
        (folder / "empty").mkdir(parents=True)
        payload = bytes(range(256)) * 200
        (folder / "work.txt").write_bytes(payload)
        ident = self.offer(folder)
        self.assertEqual([], self.hold)
        self.assertFalse((self.root / "received").exists())
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        time.sleep(.08)
        self.assertEqual(1, len(self.hold))
        first = self.hold.pop()
        self.hold = None
        self.b.receive(self.a_id, first)
        self.wait(lambda: self.row(self.a, ident).get("state") == "complete")
        received = Path(self.row(self.b, ident)["path"])
        self.assertEqual(payload, (received / "project/work.txt").read_bytes())
        self.assertTrue((received / "project/empty").is_dir())
        self.assertEqual(len(payload), self.row(self.a, ident)["done"])
        self.assertTrue(all(len(json.dumps(f).encode()) <= 48 * 1024 for f in self.frames))
        self.assertTrue(all(len(base64.b64decode(f["data"]["bytes"])) <= 16384
                            for f in self.frames if f["data"]["kind"] == "chunk"))
        if os.name != "nt":
            self.assertEqual(0, (received / "project/work.txt").stat().st_mode & 0o111)

    def test_resume_uses_receiver_offset_after_lost_ack(self):
        source = self.root / "report.txt"
        source.write_bytes(b"x" * 50000)
        ident = self.offer(source)
        self.drop_ack = True
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        first = self.hold.pop()
        self.hold = None
        self.b.receive(self.a_id, first)
        self.wait(lambda: self.row(self.b, ident).get("done") == 16384)
        self.a.peer_down(self.b_id)
        self.b.peer_down(self.a_id)
        self.wait(lambda: self.row(self.a, ident).get("state") == "paused")
        self.drop_ack = False
        self.a.peer_up(self.b_id, ["files_v1"])
        self.b.peer_up(self.a_id, ["files_v1"])
        self.a.resume(ident)
        self.wait(lambda: self.row(self.a, ident).get("state") == "complete")
        self.assertEqual(b"x" * 50000, (Path(self.row(self.b, ident)["path"]) / "report.txt").read_bytes())

    def test_reconnect_restores_offer_still_waiting_for_consent(self):
        source = self.root / "data"
        source.write_text("test")
        ident = self.offer(source)
        self.a.peer_down(self.b_id)
        self.b.peer_down(self.a_id)
        self.wait(lambda: self.row(self.b, ident).get("state") == "paused")
        self.a.peer_up(self.b_id, ["files_v1"])
        self.b.peer_up(self.a_id, ["files_v1"])
        self.a.resume(ident)
        self.wait(lambda: self.row(self.b, ident).get("state") == "offered")
        self.hold = None
        self.b.accept(ident)
        self.wait(lambda: self.row(self.a, ident).get("state") == "complete")

    def test_cancel_is_terminal_and_removes_staging(self):
        source = self.root / "data"
        source.write_bytes(b"x" * 50000)
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        self.b.cancel(ident)
        self.wait(lambda: self.row(self.b, ident).get("state") == "cancelled")
        self.b.receive(self.a_id, self.hold[0])
        self.b.resume(ident)
        time.sleep(.05)
        self.assertEqual("cancelled", self.row(self.b, ident)["state"])
        self.assertEqual([], list((self.root / "received").iterdir()))
        self.assertTrue(source.exists())

    def test_source_changed_after_offer_is_rejected(self):
        source = self.root / "data"
        source.write_bytes(b"original")
        ident = self.offer(source)
        source.write_bytes(b"modified")
        self.hold = None
        self.b.accept(ident)
        self.wait(lambda: self.row(self.a, ident).get("state") == "error")
        self.wait(lambda: self.row(self.b, ident).get("state") == "error")
        self.assertEqual([], list((self.root / "received").iterdir()))

    def test_windows_path_and_descriptor_ctime_disagree_but_mutation_is_detected(self):
        from core import file_transfer
        source = self.root / "data"
        source.write_text("test")
        original_fstat = os.fstat
        change = [1_000_000]
        class DescriptorStat:
            def __init__(self, info):
                self.info = info
                self.st_ctime_ns = info.st_ctime_ns + change[0]
            def __getattr__(self, name):
                return getattr(self.info, name)
        with mock.patch("core.file_transfer.os.fstat", side_effect=lambda handle: DescriptorStat(original_fstat(handle))), \
                mock.patch("core.file_transfer.sys.platform", "win32"):
            entries, sources = FileTransfers._scan([str(source)], 1024, threading.Event())
            transfer = {"sources": sources, "event": threading.Event()}
            self.assertEqual(b"test", self.a._source(transfer, entries[0], 0, 4))
            change[0] += 1_000_000
            with self.assertRaises(ValueError):
                self.a._source(transfer, entries[0], 0, 4)

    def test_corrupted_content_is_never_published(self):
        source = self.root / "data"
        source.write_bytes(b"original")
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        frame = self.hold.pop()
        frame["data"]["bytes"] = base64.b64encode(b"corrupt!").decode()
        self.b.receive(self.a_id, frame)
        self.wait(lambda: self.row(self.b, ident).get("state") == "error")
        self.assertEqual([], list((self.root / "received").iterdir()))

    def test_disabled_receiving_and_old_peer_send_nothing(self):
        notices = []
        self.a._send_notice = notices.append
        source = self.root / "data"
        source.write_text("test")
        self.a.peer_up(self.b_id, [])
        ident = self.a.offer(self.b_id, [str(source)])
        self.wait(lambda: self.row(self.a, ident).get("state") == "error")
        self.assertEqual([], self.frames)
        self.a.peer_up(self.b_id, ["files_v1"])
        self.settings["files_receive"] = False
        ident = self.a.offer(self.b_id, [str(source)])
        self.wait(lambda: self.row(self.a, ident).get("state") == "rejected")
        self.assertFalse((self.root / "received").exists())
        self.wait(lambda: notices and notices[-1]["state"] == "rejected")
        self.assertEqual([row["state"] for row in notices], ["error", "awaiting_accept", "rejected"])
        self.assertIn("On Office, turn on Allow incoming file offers", file_transfer.send_status_text(
            "rejected", "Office", notices[-1]["error"]))

    def test_sender_notices_explain_limits_without_repeating_arbitrary_remote_text(self):
        for reason, words in (("Files exceed the configured size or entry limit", "smaller selection"),
                              ("Invalid file offer or size limit exceeded", "Incoming size limit"),
                              ("No destination folder", "Choose a folder"),
                              ("[Errno 5] Cannot protect received folder permissions", "another folder"),
                              ("There is not enough free space", "Free up space")):
            message = file_transfer.send_status_text("error", "Office", reason)
            self.assertIn("Office", message)
            self.assertIn(words, message)
        self.assertNotIn("private", file_transfer.send_status_text("error", "Office", "/private/file"))
        self.assertFalse(file_transfer.send_status_text("cancelled", "Office"))

    def test_when_off_decline_and_allow_once_leave_receiving_off(self):
        self.settings["files_receive"] = False
        incoming, outgoing = [], []
        self.b._receive_consent = incoming.append
        self.a._send_notice = outgoing.append
        self.hold = None
        source = self.root / "report.txt"
        source.write_bytes(b"data")
        declined = self.offer(source)
        self.wait(lambda: len(incoming) == 1 and len(outgoing) == 1)
        self.assertEqual((declined, "report.txt", 4), tuple(incoming[0][key] for key in ("id", "name", "total")))
        self.assertEqual("Waiting for Receiver to accept", file_transfer.send_status_text(outgoing[0]["state"], "Receiver"))
        self.a.resume(declined)
        self.b.accept(declined)
        flushed = threading.Event()
        self.b._put(flushed.set)
        self.assertTrue(waiting.happened(flushed))
        self.assertEqual("offered", self.row(self.b, declined)["state"])
        self.assertFalse((self.root / "received").exists())
        self.assertEqual(1, len(incoming))
        self.b.respond_to_offer(declined, False)
        self.wait(lambda: len(outgoing) == 2)
        self.assertEqual("Receiver declined", file_transfer.send_status_text(
            outgoing[-1]["state"], "Receiver", outgoing[-1]["error"]))
        allowed = self.offer(source)
        self.wait(lambda: len(incoming) == 2)
        self.b.respond_to_offer(allowed, True)
        self.wait(lambda: self.row(self.a, allowed).get("state") == "complete")
        self.assertFalse(self.settings["files_receive"])
        next_offer = self.offer(source)
        self.wait(lambda: len(incoming) == 3)
        self.assertEqual(next_offer, incoming[-1]["id"])

    def test_a_remembered_sender_skips_permission_prompt_but_still_needs_accept(self):
        self.settings.update(files_receive=False, files_receive_peers=[self.a_id.hex()])
        self.b._receive_consent = mock.Mock()
        self.b._offered = mock.Mock()
        source = self.root / "report.txt"
        source.write_bytes(b"data")
        ident = self.offer(source)
        self.wait(lambda: self.b._offered.called)
        self.b._receive_consent.assert_not_called()
        self.assertFalse((self.root / "received").exists())
        self.assertFalse(file_transfer._receive_enabled(self.settings, (b"c" * 16).hex()))
        self.hold = None
        self.b.accept(ident)
        self.wait(lambda: self.row(self.a, ident).get("state") == "complete")

    def test_symlink_source_and_destination_refused(self):
        source = self.root / "data"
        source.write_text("test")
        link = self.root / "link"
        link.symlink_to(source)
        ident = self.a.offer(self.b_id, [str(link)])
        self.wait(lambda: self.row(self.a, ident).get("state") == "error")
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / "received").symlink_to(outside, target_is_directory=True)
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: self.row(self.b, ident).get("state") == "error")
        self.assertEqual([], list(outside.iterdir()))

    def test_file_under_a_symlinked_folder_is_offered_and_received_there(self):
        self.hold = None
        real = self.root / "real"
        real.mkdir()
        (real / "a.txt").write_text("hi")
        (self.root / "link").symlink_to(real, target_is_directory=True)
        shared = self.root / "shared"
        shared.mkdir()
        (self.root / "via").symlink_to(shared, target_is_directory=True)
        self.settings["files_destination"] = str(self.root / "via" / "received")
        ident = self.offer(self.root / "link" / "a.txt")
        self.b.accept(ident)
        self.wait(lambda: self.row(self.b, ident).get("state") == "complete")
        received = Path(self.row(self.b, ident)["path"])
        self.assertEqual((shared / "received").resolve(), received.resolve().parent.parent)
        self.assertEqual("hi", (received / "a.txt").read_text())

    def test_cloud_placeholder_reparse_points_are_not_links(self):
        import stat as stat_module
        def info(mode, attributes=0, tag=0):
            return mock.Mock(st_mode=mode, st_file_attributes=attributes, st_reparse_tag=tag)
        regular = stat_module.S_IFREG | 0o600
        file_transfer._regular(info(regular, 0x400 | 0x1000, 0x9000001A))
        file_transfer._regular(info(regular, 0x400, 0))
        for tag in (0xA000000C, 0xA0000003):
            with self.subTest(tag=hex(tag)), self.assertRaises(ValueError):
                file_transfer._regular(info(regular, 0x400, tag))

    def test_manifest_rejects_portable_path_attacks_and_limits(self):
        entry = {"path": "valid", "kind": "file", "size": 1, "sha256": hashlib.sha256(b"a").hexdigest()}
        for path in ["../x", "/abs", "a/../b", "a\\b", "C:x", "NUL.txt", "a.", "a ",
                     "a//b", "a/./b", "x\x00y", "x\ny", "a/CON", "a/COM1.doc", "COM¹.txt", "CONIN$"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_manifest([dict(entry, path=path)], 1024)
        for entries in [[entry, dict(entry, path="VALID")], [entry, dict(entry, path="valid/child")],
                        [dict(entry, size=1025)], [dict(entry, size=True)], [dict(entry, kind="symlink")]]:
            with self.assertRaises(ValueError):
                validate_manifest(entries, 1024)

    def test_settings_revocation_cancels_and_cleans_active_receive(self):
        source = self.root / "data"
        source.write_bytes(b"x" * 50000)
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        self.settings["files_receive"] = False
        self.b.settings_changed()
        self.wait(lambda: self.row(self.b, ident).get("state") == "cancelled")
        self.assertEqual([], list((self.root / "received").iterdir()))

    def test_receive_flood_cannot_drop_local_policy_revocation(self):
        from core.protocol import file_msg
        source = self.root / "data"
        source.write_bytes(b"x" * 40000)
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        entered, release = threading.Event(), threading.Event()
        self.b._put(lambda: (entered.set(), release.wait(3)))
        self.assertTrue(waiting.happened(entered))
        try:
            for _ in range(1024):
                self.b.receive(self.a_id, file_msg("ack", id=ident, offset=0))
            self.settings["files_receive"] = False
            self.b.settings_changed()
        finally:
            release.set()
        self.wait(lambda: self.b._queue.empty())
        self.assertEqual("cancelled", self.row(self.b, ident)["state"])
        self.hold = None
        self.b.receive(self.a_id, next(f for f in self.frames if f["data"]["kind"] == "chunk"))
        time.sleep(.05)
        self.assertEqual("cancelled", self.row(self.b, ident)["state"])
        self.assertEqual([], list((self.root / "received").iterdir()))

    def test_receive_flood_cannot_drop_local_offer(self):
        from core.protocol import file_msg
        source = self.root / "data"
        source.write_text("test")
        entered, release = threading.Event(), threading.Event()
        self.a._put(lambda: (entered.set(), release.wait(3)))
        self.assertTrue(waiting.happened(entered))
        try:
            for _ in range(1024):
                self.a.receive(self.b_id, file_msg("ack", id="f" * 32, offset=0))
            ident = self.a.offer(self.b_id, [str(source)])
        finally:
            release.set()
        self.wait(lambda: self.row(self.b, ident).get("state") == "offered")

    def _revoke_during_finalisation(self, revoke):
        from core import file_transfer
        source = self.root / "data"
        source.write_text("test")
        ident = self.offer(source)
        entered, release = threading.Event(), threading.Event()
        original = file_transfer._mark_download
        def blocked_marker(handle, path):
            entered.set()
            release.wait(3)
            original(handle, path)
        self.hold = None
        with mock.patch("core.file_transfer._mark_download", side_effect=blocked_marker):
            self.b.accept(ident)
            try:
                self.assertTrue(waiting.happened(entered))
                revoke()
            finally:
                release.set()
            self.wait(lambda: self.row(self.b, ident).get("state") in ("complete", "cancelled", "error"))
        self.assertEqual("cancelled", self.row(self.b, ident)["state"])
        self.assertEqual([], list((self.root / "received").iterdir()))

    def test_disable_while_finalising_never_publishes(self):
        def disable():
            self.settings["files_receive"] = False
            self.b.settings_changed()
        self._revoke_during_finalisation(disable)

    def test_forget_while_finalising_never_publishes(self):
        self._revoke_during_finalisation(lambda: self.b.forget_peer(self.a_id))

    def test_unpair_cancels_instead_of_leaving_resumable_data(self):
        source = self.root / "data"
        source.write_bytes(b"x" * 50000)
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        self.b.forget_peer(self.a_id)
        self.wait(lambda: self.row(self.b, ident).get("state") == "cancelled")
        self.assertEqual([], list((self.root / "received").iterdir()))

    def test_protocol_envelope_rejects_unknown_kind_and_oversize(self):
        from core.protocol import FILE_V2_FRAME_BYTES, file_msg, read_file
        ident = "a" * 32
        self.assertEqual({"kind": "cancel", "id": ident}, read_file(file_msg("cancel", id=ident)))
        self.assertIsNone(read_file({"type": "file", "data": {"kind": "open", "id": ident}}))
        self.assertIsNone(read_file({"type": "file", "data": {"kind": "chunk", "id": ident, "bytes": "x" * 50000}}))
        b64_64k = base64.b64encode(b"a" * 65536).decode("ascii")
        self.assertIsNone(read_file(file_msg("chunk", id=ident, offset=0, bytes=b64_64k)))
        self.assertIsNotNone(
            read_file(file_msg("chunk", id=ident, offset=0, bytes=b64_64k), max_frame_bytes=FILE_V2_FRAME_BYTES)
        )
        b64_oversize = base64.b64encode(b"a" * (128 * 1024 + 1)).decode("ascii")
        self.assertIsNone(
            read_file(
                {"type": "file", "data": {"kind": "chunk", "id": ident, "offset": 0, "bytes": b64_oversize}},
                max_frame_bytes=FILE_V2_FRAME_BYTES,
            )
        )

    def test_completed_files_keep_os_download_marker(self):
        source = self.root / "script.sh"
        source.write_text("echo test")
        source.chmod(0o755)
        self.hold = None
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: self.row(self.a, ident).get("state") == "complete")
        target = Path(self.row(self.b, ident)["path"]) / "script.sh"
        if sys.platform == "darwin":
            marker = subprocess.run(["xattr", "-p", "com.apple.quarantine", str(target)], capture_output=True, check=True)
            self.assertIn(b"Beamer", marker.stdout)
        elif os.name == "nt":
            self.assertIn("ZoneId=3", Path(str(target) + ":Zone.Identifier").read_text())

    def test_many_entries_and_zero_byte_files_publish_without_overwriting(self):
        folder = self.root / "folder"
        folder.mkdir()
        for index in range(40):
            (folder / f"{index}.txt").touch()
        self.hold = None
        paths = []
        for _ in range(2):
            ident = self.offer(folder)
            self.b.accept(ident)
            self.wait(lambda: self.row(self.a, ident).get("state") == "complete")
            paths.append(Path(self.row(self.b, ident)["path"]))
        self.assertNotEqual(paths[0], paths[1])
        self.assertEqual(40, len(list((paths[0] / "folder").iterdir())))
        self.assertEqual(40, len(list((paths[1] / "folder").iterdir())))

    def test_unicode_manifest_pages_fit_encrypted_frame_budget(self):
        entries, parts = [], []
        for _ in range(4):
            parts.append("é" * 120)
            entries.append({"path": "/".join(parts), "kind": "dir"})
        for index in range(32):
            entries.append({"path": "/".join(parts) + "/" + "é" * 29 + str(index).zfill(2),
                            "kind": "file", "size": 0, "sha256": hashlib.sha256(b"").hexdigest()})
        self.assertEqual(0, validate_manifest(entries, 1024))
        ident = "c" * 32
        self.a._put(self.a._new, ident, self.b_id, "send")
        self.a._put(self.a._prepared, ident, (entries, {}), None)
        self.wait(lambda: self.row(self.b, ident).get("state") == "offered")
        pages = [frame for frame in self.frames if frame["data"]["kind"] == "manifest"]
        self.assertGreaterEqual(len(pages), 3)
        self.assertTrue(all(len(json.dumps(frame).encode()) + 24 <= 48 * 1024 for frame in pages))

    def test_duplicate_ready_does_not_queue_a_second_chunk(self):
        source = self.root / "data"
        source.write_bytes(b"x" * 50000)
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        ready = next(f for f in self.frames if f["data"]["kind"] == "ready")
        self.a.receive(self.b_id, ready)
        time.sleep(.05)
        self.assertEqual(1, len(self.hold))

    def test_offer_backlog_is_bounded_and_reports_errors(self):
        source = self.root / "data"
        source.write_text("test")
        identifiers = [self.a.offer(self.b_id, [str(source)]) for _ in range(100)]
        self.wait(lambda: len(self.a.snapshot()) >= 4)
        self.assertLessEqual(len(self.a.snapshot()), 64)
        self.assertTrue(any(row["state"] == "error" for row in self.a.snapshot()))

    def test_destination_parent_swap_does_not_write_outside_accepted_directory(self):
        if os.name == "nt":
            self.skipTest("Windows pins accepted directories against deletion")
        source = self.root / "data"
        source.write_text("secret")
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        destination = self.root / "received"
        moved = self.root / "moved"
        outside = self.root / "outside"
        outside.mkdir()
        destination.rename(moved)
        destination.symlink_to(outside, target_is_directory=True)
        self.hold = None
        self.b.receive(self.a_id, next(f for f in self.frames if f["data"]["kind"] == "chunk"))
        self.wait(lambda: self.row(self.b, ident).get("state") in ("error", "complete"))
        self.assertEqual([], list(outside.iterdir()))

    def test_files_v2_sliding_window_and_cumulative_acks(self):
        from core.protocol import file_msg
        self.a.peer_up(self.b_id, ["files_v1", "files_v2"])
        self.b.peer_up(self.a_id, ["files_v1", "files_v2"])
        payload = (bytes(range(251)) * 1400)[: 5 * 65536]
        source = self.root / "windowed.bin"
        source.write_bytes(payload)
        ident = self.offer(source)
        self.drop_ack = True
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 4)
        time.sleep(0.05)
        self.assertEqual([0, 65536, 131072, 196608], [f["data"]["offset"] for f in self.hold])
        for frame in list(self.hold):
            raw = base64.b64decode(frame["data"]["bytes"])
            self.assertEqual(65536, len(raw))
            self.assertLessEqual(len(json.dumps(frame).encode()) + 24, 256 * 1024)
            self.b.receive(self.a_id, frame)
        self.hold.clear()
        self.wait(lambda: self.row(self.b, ident).get("done") == 262144)
        self.assertEqual(0, self.row(self.a, ident).get("done"))
        self.a.receive(self.b_id, file_msg("ack", id=ident, offset=262144))
        self.wait(lambda: len(self.hold) == 1)
        self.assertEqual(262144, self.row(self.a, ident).get("done"))
        fifth = self.hold.pop()
        self.assertEqual(262144, fifth["data"]["offset"])
        self.drop_ack = False
        self.hold = None
        self.b.receive(self.a_id, fifth)
        self.wait(lambda: self.row(self.a, ident).get("state") == "complete")
        received = Path(self.row(self.b, ident)["path"]) / "windowed.bin"
        self.assertEqual(payload, received.read_bytes())

    def test_files_v2_resume_and_cancel_mid_window(self):
        self.a.peer_up(self.b_id, ["files_v1", "files_v2"])
        self.b.peer_up(self.a_id, ["files_v1", "files_v2"])
        payload = (bytes(range(251)) * 1400)[: 5 * 65536]
        source = self.root / "resume-v2.bin"
        source.write_bytes(payload)
        ident = self.offer(source)
        self.drop_ack = True
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 4)
        first_two = self.hold[:2]
        stale_two = self.hold[2:]
        self.hold.clear()
        for frame in first_two:
            self.b.receive(self.a_id, frame)
        self.wait(lambda: self.row(self.b, ident).get("done") == 131072)
        self.a.peer_down(self.b_id)
        self.b.peer_down(self.a_id)
        self.wait(lambda: self.row(self.a, ident).get("state") == "paused")
        self.drop_ack = False
        self.hold = []
        self.a.peer_up(self.b_id, ["files_v1", "files_v2"])
        self.b.peer_up(self.a_id, ["files_v1", "files_v2"])
        self.a.resume(ident)
        self.wait(lambda: len(self.hold) == 3)
        self.assertEqual([131072, 196608, 262144], [f["data"]["offset"] for f in self.hold])
        resumed = list(self.hold)
        self.hold = None
        for frame in resumed:
            self.b.receive(self.a_id, frame)
        self.wait(lambda: self.row(self.a, ident).get("state") == "complete")
        received = Path(self.row(self.b, ident)["path"]) / "resume-v2.bin"
        self.assertEqual(payload, received.read_bytes())

        source2 = self.root / "cancel-v2.bin"
        source2.write_bytes(payload)
        self.hold = []
        ident2 = self.offer(source2)
        self.b.accept(ident2)
        self.wait(lambda: len(self.hold) == 4)
        in_flight = list(self.hold)
        self.b.cancel(ident2)
        self.wait(lambda: self.row(self.b, ident2).get("state") == "cancelled")
        self.wait(lambda: self.row(self.a, ident2).get("state") == "cancelled")
        for frame in in_flight:
            self.b.receive(self.a_id, frame)
        time.sleep(0.05)
        self.assertEqual("cancelled", self.row(self.b, ident2).get("state"))

    def test_files_v2_rejected_chunk_cannot_be_skipped_by_queued_ack(self):
        self.a.peer_up(self.b_id, ["files_v1", "files_v2"])
        self.b.peer_up(self.a_id, ["files_v1", "files_v2"])
        payload = b"window recovery" * 32768
        source = self.root / "interrupted.bin"
        source.write_bytes(payload)
        send = self.a._send
        rejected = []

        def reject_once(peer, message):
            data = message["data"]
            if data["kind"] == "chunk" and data["offset"] == 196608 and not rejected:
                rejected.append(message)
                return False
            return send(peer, message)

        self.a._send = reject_once
        self.drop_ack = True
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: self.row(self.a, ident).get("state") == "paused")
        self.assertEqual([0, 65536, 131072], [f["data"]["offset"] for f in self.hold])
        for frame in list(self.hold):
            self.b.receive(self.a_id, frame)
        self.wait(lambda: self.row(self.b, ident).get("done") == 196608)
        self.assertEqual("", self.row(self.b, ident)["path"])

        handled = threading.Event()

        def delayed_ack():
            self.a._receive(self.b_id, dict(kind="ack", id=ident, offset=65536))
            handled.set()

        self.a._put(delayed_ack)
        self.assertTrue(waiting.happened(handled))
        self.assertEqual([0, 65536, 131072], [f["data"]["offset"] for f in self.hold],
                         "a queued acknowledgement must not skip the rejected chunk")
        self.drop_ack = False
        self.hold = None

        def retry():
            self.a._states[ident]["last_sent"] = time.monotonic() - 11
            self.a._tick()

        self.a._put(retry)
        self.wait(lambda: self.row(self.a, ident).get("state") == "complete")
        received = Path(self.row(self.b, ident)["path"]) / source.name
        self.assertEqual(payload, received.read_bytes())
        self.assertFalse(any(p.name.startswith(".beamer-") for p in received.parents[2].iterdir()))

    def test_midstream_failure_removes_partial_file_and_publishes_error(self):
        self.a.peer_up(self.b_id, ["files_v1", "files_v2"])
        self.b.peer_up(self.a_id, ["files_v1", "files_v2"])
        source = self.root / "cut.bin"
        source.write_bytes(b"x" * 524288)
        ident = self.offer(source)
        self.drop_ack = True
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 4)
        for frame in self.hold[:2]:
            self.b.receive(self.a_id, frame)
        self.wait(lambda: self.row(self.b, ident).get("done") == 131072)
        destination = self.root / "received"
        staged = list(destination.glob(".beamer-*/payload/cut.bin"))
        self.assertEqual(1, len(staged))
        self.assertEqual(131072, staged[0].stat().st_size)
        self.assertEqual("", self.row(self.b, ident)["path"])
        self.b.receive(self.a_id, {"type": "file", "data": {
            "kind": "error", "id": ident, "reason": "Source read failed mid-transfer"}})
        self.wait(lambda: self.row(self.b, ident).get("state") == "error")
        self.assertEqual("Source read failed mid-transfer", self.row(self.b, ident)["error"])
        self.assertEqual([], list(destination.iterdir()))
        for frame in self.hold[2:]:
            self.b.receive(self.a_id, frame)
        self.b.resume(ident)
        drained = threading.Event()
        self.b._queue.put((drained.set, ()))
        self.b._wake.set()
        self.assertTrue(waiting.happened(drained))
        self.assertEqual("error", self.row(self.b, ident)["state"])
        self.assertEqual("", self.row(self.b, ident)["path"])
        self.assertEqual([], list(destination.iterdir()))
        self.assertEqual(524288, source.stat().st_size)

    def test_files_v2_falls_back_to_v1_when_peer_only_advertises_v1(self):
        self.a.peer_up(self.b_id, ["files_v1"])
        self.b.peer_up(self.a_id, ["files_v1", "files_v2"])
        source = self.root / "fallback.bin"
        source.write_bytes(b"z" * 50000)
        ident = self.offer(source)
        self.b.accept(ident)
        self.wait(lambda: len(self.hold) == 1)
        time.sleep(0.05)
        self.assertEqual(1, len(self.hold))
        first = self.hold.pop()
        self.assertEqual(16384, len(base64.b64decode(first["data"]["bytes"])))
        self.hold = None
        self.b.receive(self.a_id, first)
        self.wait(lambda: self.row(self.a, ident).get("state") == "complete")
        received = Path(self.row(self.b, ident)["path"]) / "fallback.bin"
        self.assertEqual(b"z" * 50000, received.read_bytes())


if __name__ == "__main__":
    unittest.main()
