"""Seamless cross-computer copy-paste file transfer tests (Issue #29).

Exercises staged clipboard file auto-accept, size-cap manual prompt fallback, trusted-peer gating,
loop prevention across core + Mac/Windows/URI-list clipboard adapters, and temp staging cleanup.
Runs entirely in pure non-GUI Python.
"""
import ctypes
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from core import clipboard as clipboard_module
from core.clipboard import (
    ClipboardFilePaste,
    apply_file_paths,
    local_files_from_uri_list,
    read_bundle,
    uri_list_from_local_files,
)
from core.file_transfer import FileTransfers
from core.tests import made_up_time


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


class FakeClipboardAdapter:
    """In-memory clipboard adapter matching clipboard_mac / clipboard_win / clipboard_x11."""

    def __init__(self):
        self.stamp = 1
        self.written_stamp = None
        self.received_file_stamp = None
        self.files = []
        self.representations = {}
        self.writes = []

    def change_stamp(self):
        return self.stamp

    def write_stamp(self):
        return self.written_stamp

    def is_received_file_stamp(self, stamp=None):
        if self.received_file_stamp is None:
            return False
        current = self.stamp if stamp is None else stamp
        return current == self.received_file_stamp

    def get_bundle(self, exclusions=()):
        return {"representations": dict(self.representations), "files": list(self.files),
                "blocked": False, "reason": ""}

    def set_file_paths(self, paths):
        self.stamp += 1
        self.written_stamp = self.stamp
        self.received_file_stamp = self.stamp
        self.files = list(paths)
        self.representations = {}
        self.writes.append(list(paths))
        return True

    def set_file_paths_if_unchanged(self, paths, expected_stamp, allowed=lambda: True):
        if not allowed() or self.stamp != expected_stamp:
            return False
        return self.set_file_paths(paths)

    def local_copy_files(self, paths):
        """Simulate the user pressing Ctrl+C / Cmd+C locally on new files."""
        self.stamp += 1
        self.received_file_stamp = None
        self.files = list(paths)
        self.representations = {}


@made_up_time.each_test
class ClipboardFilePasteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="clip-paste-test-", dir=Path(__file__).parent))
        self.a_id, self.b_id = b"a" * 16, b"b" * 16
        self.clock = FakeClock()
        self.a_settings = {
            "files_receive": True,
            "files_max_mib": 10,
            "files_destination": str(self.root / "a-received"),
            "clipboard_file_paste": True,
            "clipboard_file_paste_max_mb": 1,
        }
        self.b_settings = {
            "files_receive": True,
            "files_max_mib": 10,
            "files_destination": str(self.root / "b-received"),
            "clipboard_file_paste": True,
            "clipboard_file_paste_max_mb": 1,
            "clipboard_file_paste_max_staged": 2,
            "clipboard_file_paste_ttl_seconds": 60,
        }
        self.b_adapter = FakeClipboardAdapter()
        self.b_paste_populated = []
        self.b_paste = ClipboardFilePaste(
            self.b_adapter,
            allowed=lambda peer: self.b_settings.get("clipboard_file_paste", False),
            on_populated=lambda peer, paths, stamp: self.b_paste_populated.append((peer, paths, stamp)),
        )
        self.b_offers = []
        self.trusted = True
        self.hold_b_chunks = None

        def send_a(peer, message):
            if self.hold_b_chunks is not None and message["data"]["kind"] == "chunk":
                self.hold_b_chunks.append(message)
                return True
            self.b.receive(self.a_id, message)
            return True

        def send_b(peer, message):
            self.a.receive(self.b_id, message)
            return True

        self.a = FileTransfers(send_a, lambda: self.a_settings.copy(), clock=self.clock)
        self.b = FileTransfers(
            send_b,
            lambda: self.b_settings.copy(),
            offered=self.b_offers.append,
            clipboard_ready=self.b_paste.populate,
            trusted_peer=lambda peer: self.trusted,
            clock=self.clock,
        )
        self.a.peer_up(self.b_id, ["files_v1", "files_v2"])
        self.b.peer_up(self.a_id, ["files_v1", "files_v2"])

    def tearDown(self):
        self.a.close()
        self.b.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def wait(self, predicate, timeout=6.0):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            result = predicate()
            if result:
                return result
            time.sleep(0.01)
        self.fail(f"Timed out: a={self.a.snapshot()}, b={self.b.snapshot()}")

    def make_source(self, name, data):
        path = self.root / "src" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_staged_clipboard_offer_auto_accepts_within_budget_and_populates_clipboard(self):
        src = self.make_source("notes.txt", b"hello cross-computer paste")
        ident = self.a.offer_clipboard(self.b_id, [str(src)])

        row = self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == ident and item["state"] == "complete"),
            None,
        ))
        self.assertTrue(row.get("clipboard"))
        self.assertTrue(row.get("clipboard_auto"))
        self.assertTrue(row.get("clipboard_populated"))
        self.assertEqual(self.b_offers, [])

        self.assertEqual(len(self.b_paste_populated), 1)
        peer, paths, stamp = self.b_paste_populated[0]
        self.assertEqual(peer, self.a_id)
        self.assertEqual(len(paths), 1)
        staged = Path(paths[0])
        self.assertTrue(staged.exists())
        self.assertEqual(staged.name, "notes.txt")
        self.assertEqual(staged.read_bytes(), b"hello cross-computer paste")
        self.assertEqual(self.b_adapter.files, paths)
        self.assertEqual(stamp, self.b_adapter.write_stamp())
        self.assertIn(".beamer-clipboard", str(staged))
        self.assertTrue(any(part.startswith("Beamer-clip-") for part in staged.parts))

    def test_clipboard_paste_works_even_when_general_files_receive_is_off(self):
        self.b_settings["files_receive"] = False
        src = self.make_source("receipt.txt", b"small receipt")
        ident = self.a.offer_clipboard(self.b_id, [str(src)])
        row = self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == ident and item["state"] == "complete"),
            None,
        ))
        self.assertTrue(row.get("clipboard_populated"))
        self.assertEqual(Path(self.b_adapter.files[0]).read_bytes(), b"small receipt")

        # Non-clipboard offers are still rejected when files_receive is off.
        manual_src = self.make_source("manual.txt", b"manual send")
        manual_id = self.a.offer(self.b_id, [str(manual_src)])
        rejected = self.wait(lambda: next(
            (item for item in self.a.snapshot() if item["id"] == manual_id and item["state"] == "rejected"),
            None,
        ))
        self.assertIn("switched off", rejected["error"])

    def test_paste_failure_reports_saved_files_to_sender(self):
        notices = []
        self.a._send_notice = notices.append
        self.b._clipboard_ready = lambda *_: False
        ident = self.a.offer_clipboard(self.b_id, [str(self.make_source("notes.txt", b"hello"))])
        self.wait(lambda: notices)
        self.assertEqual([(row["id"], row["state"]) for row in notices], [(ident, "paste_failed")])
        self.assertTrue(any(item["id"] == ident and item["state"] == "complete" for item in self.a.snapshot()))

    def test_size_cap_falls_back_to_manual_accept_prompt_and_permanent_destination(self):
        notices = []
        self.a._send_notice = notices.append
        # One byte over the 1 MB clipboard cap, within the 10 MB transfer limit.
        payload = b"X" * 1_000_001
        src = self.make_source("big-video.bin", payload)
        ident = self.a.offer_clipboard(self.b_id, [str(src)])

        offered = self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == ident and item["state"] == "offered"),
            None,
        ))
        self.assertTrue(offered.get("clipboard"))
        self.assertFalse(offered.get("clipboard_auto", False))
        self.assertTrue(offered.get("clipboard_over_limit"))
        self.assertEqual(offered.get("clipboard_limit"), 1_000_000)
        self.assertEqual(self.b_adapter.writes, [])
        self.wait(lambda: len(self.b_offers) == 1)
        self.assertTrue(self.b_offers[0].get("clipboard_over_limit"))
        self.wait(lambda: notices)
        self.assertEqual(notices[0]["state"], "paste_limit")

        # User clicks Accept in Files UI -> completes into permanent files_destination, not clipboard temp dir.
        self.b.accept(ident)
        done = self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == ident and item["state"] == "complete"),
            None,
        ))
        saved = Path(done["paths"][0])
        self.assertEqual(saved.read_bytes(), payload)
        self.assertNotIn(".beamer-clipboard", str(saved))
        self.assertEqual(self.b_adapter.writes, [])

    def test_untrusted_peer_and_disabled_setting_require_manual_accept(self):
        self.trusted = False
        src = self.make_source("untrusted.txt", b"hello")
        ident = self.a.offer_clipboard(self.b_id, [str(src)])
        offered = self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == ident and item["state"] == "offered"),
            None,
        ))
        self.assertFalse(offered.get("clipboard_auto", False))
        self.assertEqual(self.b_adapter.writes, [])

        self.trusted = True
        self.b_settings["clipboard_file_paste"] = False
        src2 = self.make_source("disabled.txt", b"world")
        ident2 = self.a.offer_clipboard(self.b_id, [str(src2)])
        offered2 = self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == ident2 and item["state"] == "offered"),
            None,
        ))
        self.assertFalse(offered2.get("clipboard_auto", False))
        self.assertEqual(self.b_adapter.writes, [])

    def test_loop_prevention_stops_receiver_clipboard_from_re_offering_back_to_sender(self):
        src = self.make_source("report.pdf", b"%PDF-1.7 sample")
        ident = self.a.offer_clipboard(self.b_id, [str(src)])
        self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == ident and item["state"] == "complete"),
            None,
        ))
        staged_paths = list(self.b_adapter.files)
        stamp = self.b_adapter.change_stamp()

        # Crossing back to Machine A must NOT re-offer the staged files we just received.
        self.assertTrue(self.b_adapter.is_received_file_stamp(stamp))
        self.assertFalse(self.b_paste.should_offer(self.a_id, staged_paths, stamp=stamp))
        # Even if stamp was reset or unknown after a reconnect, the same staged paths do not loop back.
        self.assertFalse(self.b_paste.should_offer(self.a_id, staged_paths, stamp=None))
        self.assertFalse(self.b_paste.should_offer(self.a_id, staged_paths, stamp=stamp + 99))

        # core.clipboard.read_bundle() also suppresses received files automatically.
        bundle = read_bundle(self.b_adapter, {"send_enabled": True, "excluded_apps": ()})
        self.assertEqual(bundle["files"], [])

        # A fresh local copy of a different file on Machine B IS offered normally.
        fresh = self.make_source("local-reply.txt", b"fresh local copy")
        self.b_adapter.local_copy_files([str(fresh)])
        new_stamp = self.b_adapter.change_stamp()
        self.assertFalse(self.b_adapter.is_received_file_stamp(new_stamp))
        self.assertTrue(self.b_paste.should_offer(self.a_id, [str(fresh)], stamp=new_stamp))
        fresh_bundle = read_bundle(self.b_adapter, {"send_enabled": True, "excluded_apps": ()})
        self.assertEqual(fresh_bundle["files"], [str(fresh)])

    def test_temp_staging_cleanup_evicts_excess_ttl_and_on_close_without_touching_downloads(self):
        # Also create one permanent manual download so we prove cleanup never deletes it.
        manual_src = self.make_source("keep-me.txt", b"permanent")
        manual_id = self.a.offer(self.b_id, [str(manual_src)])
        self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == manual_id and item["state"] == "offered"),
            None,
        ))
        self.b.accept(manual_id)
        manual_done = self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == manual_id and item["state"] == "complete"),
            None,
        ))
        manual_saved = Path(manual_done["paths"][0])
        self.assertTrue(manual_saved.exists())

        # Send 3 auto-paste batches with max_staged = 2 -> batch 1 must be pruned once batch 3 completes.
        staged_dirs = []
        for index in range(3):
            src = self.make_source(f"batch-{index}.txt", f"payload-{index}".encode())
            ident = self.a.offer_clipboard(self.b_id, [str(src)])
            done = self.wait(lambda i=ident: next(
                (item for item in self.b.snapshot() if item["id"] == i and item["state"] == "complete"),
                None,
            ))
            staged_dirs.append(Path(done["path"]).parent)

        self.assertFalse(staged_dirs[0].exists())
        self.assertTrue(staged_dirs[1].exists())
        self.assertTrue(staged_dirs[2].exists())

        # Advance clock past TTL (60s) and trigger cleanup -> remaining temp batches are evicted.
        self.clock.advance(65.0)
        self.b.cleanup_clipboard_staging()
        self.assertFalse(staged_dirs[1].exists())
        self.assertFalse(staged_dirs[2].exists())

        # Send one more batch, then close() -> close() cleans up temp staging but keeps manual download.
        src4 = self.make_source("batch-3.txt", b"payload-3")
        ident4 = self.a.offer_clipboard(self.b_id, [str(src4)])
        done4 = self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == ident4 and item["state"] == "complete"),
            None,
        ))
        staged4 = Path(done4["path"]).parent
        self.assertTrue(staged4.exists())
        self.b.close()
        self.assertFalse(staged4.exists())
        self.assertTrue(manual_saved.exists())

    def test_revoking_clipboard_file_paste_cancels_in_flight_auto_transfer(self):
        self.hold_b_chunks = []
        src = self.make_source("inflight.bin", b"A" * (96 * 1024))
        ident = self.a.offer_clipboard(self.b_id, [str(src)])
        self.wait(lambda: len(self.hold_b_chunks) >= 1)
        self.b_settings["clipboard_file_paste"] = False
        self.b.settings_changed()
        cancelled = self.wait(lambda: next(
            (item for item in self.b.snapshot() if item["id"] == ident and item["state"] == "cancelled"),
            None,
        ))
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(self.b_adapter.writes, [])


@made_up_time.each_test
class NativeClipboardFileEncodingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="clip-native-")
        self.addCleanup(self.temp.cleanup)
        self.file_a = Path(self.temp.name) / "alpha doc.txt"
        self.file_a.write_text("alpha", encoding="utf-8")
        self.file_b = Path(self.temp.name) / "café.txt"
        self.file_b.write_text("beta", encoding="utf-8")

    @unittest.skipIf(os.name == "nt", "text/uri-list encodes POSIX paths for the Linux clipboards; Windows uses CF_HDROP")
    def test_uri_list_round_trips_spaces_and_unicode_and_rejects_bad_paths(self):
        encoded = uri_list_from_local_files([str(self.file_a), str(self.file_b)])
        self.assertIn(b"alpha%20doc.txt", encoded)
        self.assertEqual(local_files_from_uri_list(encoded), [str(self.file_a), str(self.file_b)])
        self.assertEqual(uri_list_from_local_files(["relative/path.txt"]), b"")
        self.assertEqual(uri_list_from_local_files(["/bad\x00path"]), b"")
        self.assertEqual(uri_list_from_local_files([]), b"")

    def test_apply_file_paths_rejects_missing_and_symlink_paths(self):
        adapter = FakeClipboardAdapter()
        link = Path(self.temp.name) / "link.txt"
        link.symlink_to(self.file_a)
        self.assertFalse(apply_file_paths(adapter, [str(Path(self.temp.name) / "missing.txt")]))
        self.assertFalse(apply_file_paths(adapter, [str(link)]))
        self.assertTrue(apply_file_paths(adapter, [str(self.file_a)], expected_stamp=adapter.stamp))
        self.assertFalse(apply_file_paths(adapter, [str(self.file_b)], expected_stamp=adapter.stamp - 1))
        self.assertEqual(adapter.files, [str(self.file_a)])

    def test_mac_clipboard_set_file_paths_sets_write_stamp_and_guards_newer_copy(self):
        mac_dir = str(Path(__file__).resolve().parents[2] / "mac_app")
        if mac_dir not in sys.path:
            sys.path.insert(0, mac_dir)
        import clipboard_mac

        class FakeBoard:
            def __init__(self):
                self.count = 10
                self.objects = []

            def changeCount(self):
                return self.count

            def clearContents(self):
                self.objects = []
                self.count += 1
                return self.count

            def writeObjects_(self, objects):
                self.objects = list(objects)
                self.count += 1
                return True

        board = FakeBoard()
        fake_appkit = types.SimpleNamespace(
            NSPasteboard=types.SimpleNamespace(generalPasteboard=lambda: board),
            NSURL=types.SimpleNamespace(fileURLWithPath_=lambda path: ("file-url", path)),
        )
        with mock.patch.object(clipboard_mac, "AppKit", fake_appkit):
            clipboard_mac.forget_sync()
            self.assertFalse(clipboard_mac.set_file_paths_if_unchanged([str(self.file_a)], expected_stamp=9))
            self.assertTrue(clipboard_mac.set_file_paths_if_unchanged([str(self.file_a)], expected_stamp=10))
            self.assertEqual(board.objects, [("file-url", str(self.file_a))])
            self.assertEqual(clipboard_mac.write_stamp(), board.count)
            self.assertTrue(clipboard_mac.is_received_file_stamp())
            self.assertEqual(clipboard_mac.received_file_paths(), [str(self.file_a)])
            board.count += 1
            self.assertFalse(clipboard_mac.is_received_file_stamp())
            self.assertEqual(clipboard_mac.received_file_paths(), [])

    def test_windows_hdrop_encoding_and_clipboard_write_with_drop_effect(self):
        win_dir = str(Path(__file__).resolve().parents[2] / "win_app")
        if win_dir not in sys.path:
            sys.path.insert(0, win_dir)
        import clipboard_win

        paths = [r"C:\Users\Example\Downloads\report.pdf", r"D:\Work\café.txt"]
        hdrop = clipboard_win.encode_hdrop(paths)
        self.assertIsNotNone(hdrop)
        self.assertEqual(clipboard_win._hdrop_paths(hdrop), paths)
        self.assertIsNone(clipboard_win.encode_hdrop([r"\\server\share\secret.txt"]))
        self.assertIsNone(clipboard_win.encode_hdrop(["relative\\file.txt"]))

        # Exercise _set_file_paths over a fake Win32 clipboard backed by real ctypes buffers.
        allocations = {}
        next_handle = [1]
        written_formats = {}
        sequence = [5]

        class FakeMem32:
            def GlobalAlloc(self, flags, size):
                handle = next_handle[0]
                next_handle[0] += 1
                allocations[handle] = ctypes.create_string_buffer(size)
                return handle

            def GlobalLock(self, handle):
                return ctypes.addressof(allocations[handle])

            def GlobalUnlock(self, handle):
                return 1

            def GlobalFree(self, handle):
                allocations.pop(handle, None)
                return 0

        class FakeWin32:
            def OpenClipboard(self, owner):
                return 1

            def CloseClipboard(self):
                return 1

            def EmptyClipboard(self):
                written_formats.clear()
                return 1

            def GetClipboardSequenceNumber(self):
                return sequence[0]

            def RegisterClipboardFormatW(self, name):
                return 0xC100 if name == clipboard_win.PREFERRED_DROPEFFECT_FORMAT else 0

            def SetClipboardData(self, fmt, handle):
                written_formats[fmt] = allocations[handle].raw
                sequence[0] += 1
                return handle

        recorded = []
        self.assertFalse(clipboard_win._set_file_paths(
            FakeWin32(), FakeMem32(), paths, expected_stamp=4, written=recorded.append))
        self.assertEqual(recorded, [])
        self.assertTrue(clipboard_win._set_file_paths(
            FakeWin32(), FakeMem32(), paths, expected_stamp=5, written=recorded.append))
        self.assertEqual(clipboard_win._hdrop_paths(written_formats[clipboard_win.CF_HDROP]), paths)
        self.assertEqual(struct.unpack("<I", written_formats[0xC100])[0], clipboard_win.DROPEFFECT_COPY)
        self.assertEqual(recorded, [sequence[0]])


if __name__ == "__main__":
    unittest.main()
