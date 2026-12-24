"""Deterministic faults around real encrypted loopback links and real destination writes.

BEAMER_STRESS_LARGE=1 also sends a 1 GiB sparse source in each negotiated wire mode.
BEAMER_STRESS_SEED selects the repeatable jitter sequence (default 180026).
Only native drag callbacks are simulated; no desktop bindings are imported.
"""
import hashlib
import os
from pathlib import Path
import random
import sys
import threading
import time
import traceback
import unittest
from unittest import mock

from core import protocol
from core.file_transfer import TERMINAL
from core.tests import made_up_time, test_file_drag_loopback, test_file_loopback, waiting
from core.tests.responder_harness import B, HERE, wait_for


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@made_up_time.each_test
class TransferStressTests(test_file_loopback.EncryptedFileLoopbackTests):
    def setUp(self):
        self.random = random.Random(int(os.environ.get("BEAMER_STRESS_SEED", "180026")))
        self.delay = 0
        self.refuse_offset = None
        self.refused = threading.Event()
        super().setUp()

    def send_first(self, peer, message):
        data = message.get("data", {})
        if data.get("kind") == "chunk":
            if self.delay:
                time.sleep(self.delay * self.random.uniform(.25, 1.75))
            if self.refuse_offset is not None and data["offset"] >= self.refuse_offset:
                self.refuse_offset = None
                self.refused.set()
                return False
        return super().send_first(peer, message)

    def source(self, size=1024 * 1024):
        path = self.root / "payload.bin"
        with path.open("wb") as stream:
            block = bytes(range(256)) * 256
            for _ in range(size // len(block)):
                stream.write(block)
            stream.write(block[:size % len(block)])
        return path

    def offer(self, source):
        ident = self.first.offer(B, [str(source)])
        try:
            self.wait_state(self.second, ident, "offered")
        except AssertionError:
            frames = sys._current_frames()
            for thread in threading.enumerate():
                if thread.name.startswith("beamer-file") and thread.ident in frames:
                    print(thread.name, "".join(traceback.format_stack(frames[thread.ident])), flush=True)
            raise
        self.assertEqual([], self.offsets, "consent must precede every byte")
        return ident

    def assert_snapshot(self, endpoint, ident):
        row = self.row(endpoint, ident)
        self.assertLessEqual(row["done"], row["total"], row)
        if row["state"] == "complete":
            self.assertEqual(row["total"], row["done"], row)
        elif row["direction"] == "receive":
            self.assertFalse(row.get("path"), row)
            self.assertFalse(row.get("paths"), row)
        if row["state"] in TERMINAL - {"complete"}:
            self.assertTrue(row["error"], row)
        return row

    def assert_no_public_payload(self):
        destination = Path(self.b_settings["files_destination"])
        self.assertEqual([], list(destination.glob("Beamer-*/Files/*")))

    def complete(self, ident, source, timeout=25):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            first = self.assert_snapshot(self.first, ident)
            second = self.assert_snapshot(self.second, ident)
            self.assertNotIn(first["state"], TERMINAL - {"complete"}, first)
            self.assertNotIn(second["state"], TERMINAL - {"complete"}, second)
            if first["state"] == second["state"] == "complete":
                break
            time.sleep(.01)
        else:
            self.fail((self.first.snapshot(), self.second.snapshot()))
        received = Path(second["path"]) / source.name
        if source.is_file():
            self.assertEqual(source.stat().st_size, received.stat().st_size)
            self.assertEqual(digest(source), digest(received))
        else:
            expected = sorted(str(path.relative_to(source)) for path in source.rglob("*"))
            self.assertEqual(expected, sorted(str(path.relative_to(received)) for path in received.rglob("*")))
            for path in source.rglob("*"):
                if path.is_file():
                    self.assertEqual(digest(path), digest(received / path.relative_to(source)))
        self.assertIsNone(self.second._states[ident].get("stage"))
        return received

    def cancelled(self, ident):
        self.assertTrue(wait_for(lambda: self.row(self.second, ident).get("state") in TERMINAL, 15))
        self.assertTrue(wait_for(lambda: self.row(self.first, ident).get("state") in TERMINAL, 15))
        for endpoint in (self.first, self.second):
            row = self.assert_snapshot(endpoint, ident)
            self.assertIn(row["state"], ("cancelled", "error", "rejected"), row)
        self.assert_no_public_payload()
        self.assertEqual([], list(Path(self.b_settings["files_destination"]).glob(".beamer-*")))

    def stall_writer(self):
        entered, release = threading.Event(), threading.Event()
        original = self.second._write_target

        def stalled(transfer, entry, offset, chunk):
            original(transfer, entry, offset, chunk)
            if not entered.is_set():
                entered.set()
                if not release.wait(20):
                    raise TimeoutError("test did not release the disk stall")

        patch = mock.patch.object(self.second, "_write_target", stalled)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(release.set)
        return entered, release

    def test_throttle_and_seeded_jitter_keep_destination_verified(self):
        self.delay = .002
        source = self.source(2 * 1024 * 1024 + 17)
        ident = self.offer(source)
        self.second.accept(ident)
        self.complete(ident, source)

    def test_refused_window_recovers_via_real_retry_timer(self):
        self.refuse_offset = 3 * 65536 if "files_v2" in self.file_capabilities else 16384
        source = self.source()
        ident = self.offer(source)
        self.second.accept(ident)
        self.assertTrue(waiting.happened(self.refused))
        self.wait_state(self.first, ident, "paused")
        self.assert_no_public_payload()
        self.complete(ident, source)

    def test_receiver_disk_stall_keeps_input_alive_and_hides_partial(self):
        entered, release = self.stall_writer()
        source = self.source()
        ident = self.offer(source)
        self.second.accept(ident)
        self.assertTrue(waiting.happened(entered))
        self.assert_no_public_payload()
        self.assert_snapshot(self.second, ident)
        self.assertTrue(self.link.post(protocol.focus_v6(1, B, reach=[])))
        self.assertTrue(wait_for(lambda: self.b.responder.owner == HERE))
        self.assertTrue(self.link.send_input(protocol.key_msg("keydown", "a")))
        self.assertTrue(self.link.send_input(protocol.key_msg("keyup", "a")))
        self.assertTrue(wait_for(lambda: ("key", "a", False) in self.b.injected()))
        release.set()
        self.complete(ident, source)

    def test_disconnect_reconnect_while_disk_stalled(self):
        entered, release = self.stall_writer()
        source = self.source()
        ident = self.offer(source)
        self.second.accept(ident)
        self.assertTrue(waiting.happened(entered))
        self.link.drop("DRAG3 disconnect during destination write")
        self.assertTrue(wait_for(lambda: self.reconnections >= 2))
        self.assert_no_public_payload()
        release.set()
        self.complete(ident, source)

    def test_receiver_stall_outlasts_retry_and_resumes_without_gaps(self):
        entered, release = self.stall_writer()
        source = self.source()
        ident = self.offer(source)
        self.second.accept(ident)
        self.assertTrue(waiting.happened(entered))
        # Exercise the production ten-second retry, including frames queued behind disk I/O.
        self.wait_state(self.first, ident, "paused")
        self.assert_snapshot(self.second, ident)
        self.assert_no_public_payload()
        release.set()
        self.complete(ident, source)

    def test_lost_completion_recovers_without_second_destination(self):
        original = self.second._send
        lost = threading.Event()

        def lose_complete(peer, message):
            if message["data"]["kind"] == "complete" and not lost.is_set():
                lost.set()
                return False
            return original(peer, message)

        with mock.patch.object(self.second, "_send", lose_complete):
            source = self.source()
            ident = self.offer(source)
            self.second.accept(ident)
            self.assertTrue(waiting.happened(lost))
            self.wait_state(self.second, ident, "complete")
            self.assertNotEqual("complete", self.row(self.first, ident)["state"])
            self.complete(ident, source)
            self.assertEqual(1, len(list(Path(self.b_settings["files_destination"]).glob("Beamer-*"))))

    def test_concurrent_transfers_isolate_cancelled_destination(self):
        sources, identifiers = [], []
        held, send = {}, self.second._send

        def hold_ack(peer, message):
            if message["data"]["kind"] == "ack":
                held[message["data"]["id"]] = (peer, message)
                return True
            return send(peer, message)

        # Withhold cumulative acknowledgements so each normal send window remains in flight.
        with mock.patch.object(self.second, "_send", side_effect=hold_ack):
            for index in range(4):
                source = self.root / f"concurrent-{index}.bin"
                source.write_bytes(bytes([index]) * (512 * 1024))
                sources.append(source)
                ident = self.first.offer(B, [str(source)])
                self.wait_state(self.second, ident, "offered")
                identifiers.append(ident)
                self.second.accept(ident)
                self.assertTrue(wait_for(lambda: ident in held and
                    held[ident][1]["data"]["offset"] == self.first._window_bytes(B)))
            for ident in identifiers:
                for endpoint in (self.first, self.second):
                    self.assertEqual("transferring", self.assert_snapshot(endpoint, ident)["state"])
            self.second.cancel(identifiers[1])
            self.wait_state(self.second, identifiers[1], "cancelled")
        for index in (0, 2, 3):
            peer, message = held[identifiers[index]]
            send(peer, message)
        for index in (0, 2, 3):
            self.complete(identifiers[index], sources[index])
        self.wait_state(self.first, identifiers[1], "cancelled")
        self.wait_state(self.second, identifiers[1], "cancelled")
        self.assert_snapshot(self.second, identifiers[1])
        self.assertEqual([], list(Path(self.b_settings["files_destination"]).rglob(sources[1].name)))

    def test_cancel_during_disk_stall_cleans_up_and_late_accept_cannot_revive(self):
        entered, release = self.stall_writer()
        ident = self.offer(self.source())
        self.second.accept(ident)
        self.assertTrue(waiting.happened(entered))
        self.second.cancel(ident)
        self.second.accept(ident)
        self.second.resume(ident)
        release.set()
        self.cancelled(ident)

    def test_accept_cancel_race_never_publishes_payload(self):
        entered, release = self.stall_writer()
        ident = self.offer(self.source())
        barrier = threading.Barrier(3)
        threads = [threading.Thread(target=lambda action=action: (barrier.wait(), action(ident)))
                   for action in (self.second.accept, self.second.cancel)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            waiting.ended(thread)
            self.assertFalse(thread.is_alive())
        release.set()
        self.cancelled(ident)

    def test_reject_before_accept_is_terminal(self):
        ident = self.offer(self.source())
        # Both desktop Reject controls call cancel; no separate public reject API exists.
        self.second.cancel(ident)
        self.cancelled(ident)
        self.second.accept(ident)
        self.first.resume(ident)
        self.assertTrue(wait_for(lambda: not self.first._local and not self.second._local))
        self.cancelled(ident)

    def test_destination_write_failure_leaves_nothing_and_reports_error(self):
        original = self.second._write_target

        def disk_full(transfer, entry, offset, chunk):
            original(transfer, entry, offset, chunk)
            raise OSError("DRAG3 simulated destination disk full")

        with mock.patch.object(self.second, "_write_target", disk_full):
            ident = self.offer(self.source())
            self.second.accept(ident)
            self.cancelled(ident)
            self.assertIn("disk full", self.row(self.second, ident)["error"])

    def test_corrupt_staging_is_not_published(self):
        original = self.second._write_target

        def corrupt(transfer, entry, offset, chunk):
            original(transfer, entry, offset, bytes([chunk[0] ^ 1]) + chunk[1:])

        with mock.patch.object(self.second, "_write_target", corrupt):
            ident = self.offer(self.source())
            self.second.accept(ident)
            self.cancelled(ident)
            self.assertIn("hash", self.row(self.second, ident)["error"])

    def test_many_small_files_and_empty_entries_are_all_verified(self):
        source = self.root / "many"
        (source / "empty").mkdir(parents=True)
        for index in range(256):
            (source / f"file-{index:03}.bin").write_bytes(bytes([index]) * (index * 13))
        ident = self.offer(source)
        self.second.accept(ident)
        self.complete(ident, source)

    @unittest.skipUnless(os.environ.get("BEAMER_STRESS_LARGE") == "1", "set BEAMER_STRESS_LARGE=1 for 1 GiB")
    def test_one_gib_sparse_source_is_verified_end_to_end(self):
        size = 1024 ** 3
        self.a_settings["files_max_mib"] = self.b_settings["files_max_mib"] = 1074
        source = self.root / "sparse.bin"
        with source.open("wb") as stream:
            stream.write(b"start")
            stream.seek(size - 3)
            stream.write(b"end")
        self.assertEqual(size, source.stat().st_size)
        if hasattr(source.stat(), "st_blocks"):
            self.assertLess(source.stat().st_blocks * 512, size)
        ident = self.offer(source)
        self.second.accept(ident)
        self.complete(ident, source, timeout=300)


class LegacyTransferStressTests(TransferStressTests):
    file_capabilities = ("files_v1",)


class DragStressTests(test_file_drag_loopback.FileDragLoopbackTests):
    def start_drag(self):
        source = self.root / "drag.bin"
        source.write_bytes(bytes(range(256)) * 4096)
        self.assertTrue(self.link.post(protocol.focus_v6(1, B, reach=[])))
        self.assertTrue(wait_for(lambda: self.b.responder.owner == HERE))
        self.assertTrue(self.source_drag.begin(B, [str(source)]))
        ident = self.source_drag._session["id"]
        self.wait_state(self.second, ident, "offered")
        self.assertTrue(wait_for(lambda: self.target_drag._session is not None))
        self.target_drag.tick()
        native = self.native.started[-1]
        native["started"]()
        self.assertTrue(wait_for(lambda: self.source_drag._session["phase"] == "dragging"))
        self.addCleanup(self.target_drag.close)
        self.addCleanup(self.source_drag.close)
        return source, ident, native

    def test_release_then_home_before_drop_callback_retains_committed_file(self):
        source, ident, native = self.start_drag()
        self.source_drag.source_input({"type": "mouseup", "data": {"button": "left"}})
        self.source_drag.source_home()
        native["ended"](True)
        self.target_drag.owner = lambda: B
        self.target_drag.tick()
        self.second.accept(ident)
        self.wait_state(self.first, ident, "complete")
        self.wait_state(self.second, ident, "complete")
        self.assertEqual(digest(source), digest(native["wait_file"](source.name)))

    @unittest.skipUnless(sys.platform == "darwin", "Finder destination publication requires macOS")
    def test_encrypted_drag_publishes_verified_file_to_desktop_destination(self):
        from core.file_promise import copy_promise

        source, ident, native = self.start_drag()
        self.source_drag.source_input({"type": "mouseup", "data": {"button": "left"}})
        native["ended"](True)
        self.source_drag.source_home()
        destination = self.root / "desktop" / source.name
        destination.parent.mkdir()
        self.assertFalse(destination.exists())
        self.second.accept(ident)
        promised = native["wait_file"](source.name)
        copy_promise(promised, destination, native["cancelled"])
        self.wait_state(self.first, ident, "complete")
        row = self.row(self.second, ident)
        self.assertEqual("complete", row["state"])
        self.assertEqual(row["total"], row["done"])
        self.assertEqual(digest(source), digest(destination))
        self.assertEqual(digest(source), digest(Path(row["path"]) / source.name))
        self.assertEqual([destination], list(destination.parent.iterdir()))

    def test_escape_racing_accept_cancels_promise_and_removes_partial(self):
        source, ident, native = self.start_drag()
        self.second.accept(ident)
        self.source_drag.source_input(protocol.key_msg("keydown", "esc"))
        self.wait_state(self.first, ident, "cancelled")
        self.wait_state(self.second, ident, "cancelled")
        with self.assertRaises(OSError):
            native["wait_file"](source.name)
        self.assertFalse(self.row(self.second, ident)["path"])
        self.assertEqual([], list((self.root / "b").glob("Beamer-*/Files/*")))
        self.assertEqual([], list((self.root / "b").glob(".beamer-*")))

    def test_disconnect_cancels_drag_even_when_file_link_reconnects(self):
        source, ident, native = self.start_drag()
        self.link.drop("DRAG3 interrupted native drag")
        # App shells forward these same link-down notifications to their drag coordinators.
        self.source_drag.peer_down(B)
        self.target_drag.peer_down(HERE)
        self.assertTrue(wait_for(lambda: self.reconnections >= 2))
        self.wait_state(self.first, ident, "cancelled")
        self.wait_state(self.second, ident, "cancelled")
        with self.assertRaises(OSError):
            native["wait_file"](source.name)
        self.assertFalse(self.row(self.second, ident)["path"])
        self.assertEqual([], list((self.root / "b").glob("Beamer-*/Files/*")))

    def test_home_before_native_drop_commit_cancels_without_a_complete_looking_file(self):
        source, ident, native = self.start_drag()
        self.source_drag.source_input({"type": "mouseup", "data": {"button": "left"}})
        self.source_drag.source_home()
        self.target_drag.owner = lambda: B
        self.target_drag.tick()
        native["ended"](True)
        self.second.accept(ident)
        self.wait_state(self.second, ident, "cancelled")
        self.wait_state(self.first, ident, "cancelled")
        with self.assertRaises(OSError):
            native["wait_file"](source.name)
        self.assertFalse(self.row(self.second, ident)["path"])
        self.assertEqual([], list((self.root / "b").glob("Beamer-*/Files/*")))
        self.assertEqual([], list((self.root / "b").glob(".beamer-*")))

    def test_rejected_native_drop_racing_accept_cleans_staging(self):
        source, ident, native = self.start_drag()
        self.second.accept(ident)
        native["ended"](False)
        self.wait_state(self.first, ident, "cancelled")
        self.wait_state(self.second, ident, "cancelled")
        with self.assertRaises(OSError):
            native["wait_file"](source.name)
        self.assertFalse(self.row(self.second, ident)["path"])
        self.assertEqual([], list((self.root / "b").glob("Beamer-*/Files/*")))
        self.assertEqual([], list((self.root / "b").glob(".beamer-*")))


@made_up_time.each_test
class OfferDiagnosticsTests(unittest.TestCase):
    def test_timeout_preserves_the_assertion_and_reports_the_transfer_worker_stack(self):
        release = threading.Event()
        thread = threading.Thread(target=release.wait, name="beamer-file-diagnostic", daemon=True)
        thread.start()
        try:
            error = AssertionError("Synthetic missing offer")
            fixture = mock.Mock()
            fixture.wait_state.side_effect = error
            with mock.patch("builtins.print") as report:
                with self.assertRaises(AssertionError) as raised:
                    TransferStressTests.offer(fixture, Path("unoffered.bin"))
            self.assertIs(raised.exception, error)
            self.assertTrue(any(call.args[0] == thread.name and call.args[1]
                                for call in report.call_args_list))
        finally:
            release.set()
            thread.join(2)


if __name__ == "__main__":
    unittest.main()
