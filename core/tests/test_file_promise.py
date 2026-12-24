"""GUI-free tests for atomic publication of native file promises."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from core import file_promise
from core.tests import made_up_time, waiting


@made_up_time.each_test
@unittest.skipUnless(sys.platform == "darwin", "Finder promise publication uses macOS renamex_np")
class FilePromiseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="file-promise-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / "drop").mkdir()

    def test_temp_root_uses_system_temp_directory(self):
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.assertNotEqual(self.root.resolve().parent, Path(__file__).resolve().parent)

    def test_final_path_is_absent_until_copy_finishes(self):
        source = self.root / "source.bin"
        payload = b"a" * (1024 * 1024) + b"trailer"
        source.write_bytes(payload)
        destination = self.root / "drop" / "source.bin"
        entered, release = threading.Event(), threading.Event()
        original = io.open

        class PausedReader:
            def __init__(self, reader):
                self.reader = reader

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.reader.close()

            def read(self, size):
                if self.reader.tell():
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("test did not release the source read")
                return self.reader.read(size)

        def open_file(path, *args, **kwargs):
            reader = original(path, *args, **kwargs)
            return PausedReader(reader) if Path(path) == source and args[0] == "rb" else reader

        errors = []
        with mock.patch("io.open", open_file), mock.patch("builtins.open", open_file):
            worker = threading.Thread(target=lambda: self._copy(errors, source, destination))
            worker.start()
            try:
                self.assertTrue(waiting.happened(entered))
                copied = list((self.root / "drop").rglob("source.bin"))
                self.assertEqual([b"a" * (1024 * 1024)], [path.read_bytes() for path in copied])
                self.assertNotEqual([destination], copied)
                self.assertFalse(destination.exists())
            finally:
                release.set()
                waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertEqual([], errors)
        self.assertEqual(payload, destination.read_bytes())

    def test_failed_folder_copy_removes_staging_and_destination(self):
        source = self.root / "folder"
        source.mkdir()
        (source / "first.txt").write_text("first")
        (source / "second.txt").write_text("second")
        destination = self.root / "drop" / "folder"
        original = shutil.copystat
        calls = []

        def fail_second(source_path, staged_path, **kwargs):
            if Path(source_path).is_file():
                calls.append(Path(source_path).name)
                if len(calls) == 2:
                    raise OSError("synthetic copy failure")
            return original(source_path, staged_path, **kwargs)

        with mock.patch.object(shutil, "copystat", side_effect=fail_second):
            with self.assertRaisesRegex(OSError, "synthetic copy failure"):
                file_promise.copy_promise(source, destination)
        self.assertFalse(destination.exists())
        self.assertEqual(["first.txt", "second.txt"], calls)
        self.assertEqual([], list((self.root / "drop").glob(".beamer-promise-*")))

    def test_commit_race_never_replaces_a_destination(self):
        source = self.root / "source.txt"
        source.write_text("source")
        destination = self.root / "drop" / "source.txt"
        entered, release = threading.Event(), threading.Event()
        original = file_promise._rename_exclusive
        errors = []

        def race(staged_path, final_path):
            entered.set()
            if not release.wait(2):
                raise TimeoutError("test did not release the commit")
            return original(staged_path, final_path)

        with mock.patch.object(file_promise, "_rename_exclusive", side_effect=race):
            worker = threading.Thread(target=lambda: self._copy(errors, source, destination))
            worker.start()
            self.assertTrue(waiting.happened(entered))
            destination.write_text("other writer")
            release.set()
            waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertEqual(1, len(errors))
        self.assertEqual("other writer", destination.read_text())
        self.assertEqual([], list((destination.parent).glob(".beamer-promise-*")))

    def test_existing_destination_is_never_replaced(self):
        source = self.root / "source.txt"
        source.write_text("source")
        destination = self.root / "drop" / "source.txt"
        destination.write_text("existing")
        with self.assertRaises(OSError):
            file_promise.copy_promise(source, destination)
        self.assertEqual("existing", destination.read_text())

    def test_copy_preserves_file_metadata_and_quarantine_xattr(self):
        source = self.root / "source.txt"
        source.write_text("payload")
        source.chmod(0o640)
        quarantine = b"0081;00000000;Beamer;"
        subprocess.run(["xattr", "-w", "com.apple.quarantine", quarantine.decode(), str(source)],
                       check=True, capture_output=True)
        destination = self.root / "drop" / "source.txt"
        file_promise.copy_promise(source, destination)
        self.assertEqual(b"payload", destination.read_bytes())
        self.assertEqual(source.stat().st_mode & 0o777, destination.stat().st_mode & 0o777)
        copied = subprocess.run(["xattr", "-p", "com.apple.quarantine", str(destination)],
                                capture_output=True)
        self.assertEqual(0, copied.returncode, copied.stderr.decode())
        self.assertEqual(quarantine, copied.stdout.rstrip(b"\n"))

    def test_cancelled_copy_leaves_no_destination(self):
        source = self.root / "source.txt"
        source.write_bytes(b"payload")
        destination = self.root / "drop" / "source.txt"
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaisesRegex(OSError, "cancelled"):
            file_promise.copy_promise(source, destination, cancelled)
        self.assertFalse(destination.exists())

    def test_cancellation_after_staged_bytes_removes_the_whole_folder(self):
        source = self.root / "folder"
        source.mkdir()
        (source / "first").write_bytes(b"first")
        (source / "second").write_bytes(b"second")
        destination = self.root / "drop" / "folder"
        cancelled = threading.Event()
        fsync = os.fsync

        def cancel_after_write(descriptor):
            fsync(descriptor)
            cancelled.set()

        with mock.patch.object(file_promise.os, "fsync", cancel_after_write):
            with self.assertRaisesRegex(OSError, "cancelled"):
                file_promise.copy_promise(source, destination, cancelled)
        self.assertFalse(destination.exists())
        self.assertEqual([], list(destination.parent.iterdir()))

    def test_nested_folder_success_publishes_every_file_and_empty_directory(self):
        source = self.root / "folder"
        (source / "nested" / "empty").mkdir(parents=True)
        (source / "nested" / "data").write_bytes(b"verified contents")
        (source / "zero").touch()
        destination = self.root / "drop" / "folder"
        file_promise.copy_promise(source, destination)
        self.assertEqual(b"verified contents", (destination / "nested" / "data").read_bytes())
        self.assertTrue((destination / "nested" / "empty").is_dir())
        self.assertEqual(b"", (destination / "zero").read_bytes())
        self.assertEqual([destination], list(destination.parent.iterdir()))

    @staticmethod
    def _copy(errors, source, destination):
        try:
            file_promise.copy_promise(source, destination)
        except Exception as error:
            errors.append(error)


if __name__ == "__main__":
    unittest.main()
