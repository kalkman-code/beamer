"""Portable promise-stream byte and format policy; no COM wrappers or OLE calls."""
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import Mock

from tests.native_drag_fixture import _load


promise = _load("file_drag_win", ("PromiseStream", "VirtualFiles"))


class RefusedFormat(Exception):
    def __init__(self, *args, scode=None, desc=None):
        super().__init__(*(args if scode is None else (scode, desc)))
        self.scode = args[0] if scode is None and args else scode


class Medium:
    def set(self, kind, value):
        self.kind, self.value = kind, value


promise.pythoncom = NS(com_error=RefusedFormat, IID_NULL=None, IID_IStream="stream",
                       TYMED_HGLOBAL=1, TYMED_ISTREAM=4, DVASPECT_CONTENT=1, DATADIR_GET=1, STGMEDIUM=Medium)
promise.COMException = RefusedFormat
promise.DESCRIPTOR, promise.CONTENTS, promise.IN_DRAG_LOOP = 10, 11, 12
promise.wrap = lambda value, interface: value
promise.NewEnum = lambda values, **kwargs: values
promise.pythoncom.IID_IEnumFORMATETC = "formats"


class FilePromisePolicyTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "synthetic.bin"
        self.path.write_bytes(b"abcdef")
        self.entry = {"path": "synthetic.bin", "kind": "file", "size": 6}
        self.dropped = Mock()
        self.stream = promise.PromiseStream(self.entry, lambda _: self.path, self.dropped)

    def test_read_seek_and_copy_are_bounded_to_promised_size(self):
        self.assertEqual(self.stream.Read(2), b"ab")
        self.assertEqual(self.stream.Seek(-1, 1), 1)
        self.assertEqual(self.stream.Read(2), b"bc")
        self.assertEqual(self.stream.Seek(-2, 2), 4)
        self.assertEqual(self.stream.Read(100), b"ef")
        self.assertEqual(self.stream.Read(1), b"")
        self.stream.Seek(0, 0)
        target = Mock()
        target.Write.side_effect = len
        self.assertEqual(self.stream.CopyTo(target, 100), (6, 6))
        target.Write.assert_called_once_with(b"abcdef")

    def test_invalid_seek_large_read_and_read_only_write_fail_explicitly(self):
        for offset, origin in ((-1, 0), (0, 3)):
            with self.assertRaises(ValueError):
                self.stream.Seek(offset, origin)
        with self.assertRaises(ValueError):
            self.stream.Read(-1)
        self.assertEqual(self.stream.Read(0), b"")
        self.dropped.assert_not_called()
        self.stream.entry = dict(self.entry, size=20 * 1024 * 1024)
        with self.assertRaises(RefusedFormat) as refused:
            self.stream.Read(20 * 1024 * 1024)
        self.assertEqual(refused.exception.scode, -2147287010)
        with self.assertRaises(RefusedFormat) as refused:
            self.stream.SetSize(10)
        self.assertEqual(refused.exception.scode, -2147287035)

    def test_failed_materialisation_revokes_drop_and_short_target_write_fails(self):
        self.stream.wait_file = Mock(side_effect=OSError("unavailable"))
        with self.assertRaises(OSError):
            self.stream.Read(1)
        self.assertEqual([call.args for call in self.dropped.call_args_list], [(True,), (False,)])
        self.assertEqual(self.stream.position, 0)
        self.stream.wait_file = lambda _: self.path
        with self.assertRaisesRegex(OSError, "could not write"):
            self.stream.CopyTo(NS(Write=lambda data: 0), 6)

    def test_clone_has_independent_position_and_stat_uses_promised_metadata(self):
        self.stream.Seek(2, 0)
        clone = self.stream.Clone()
        self.assertEqual(clone.Read(2), b"cd")
        self.assertEqual(self.stream.position, 2)
        self.assertEqual(self.stream.Stat(0)[:3], ("synthetic.bin", 2, 6))
        self.assertIsNone(self.stream.Stat(1)[0])

    def test_formats_expose_only_descriptor_and_file_streams(self):
        data = promise.VirtualFiles([self.entry, {"path": "empty", "kind": "dir", "size": 0}], lambda _: self.path, self.dropped)
        formats = data.EnumFormatEtc(1)
        self.assertEqual(len(formats), 3)
        for fmt in formats:
            self.assertEqual(data.QueryGetData(fmt), 0)
        for fmt in ((11, None, 1, 1, 4), (11, None, 1, 0, 1), (10, None, 1, 0, 1), (10, "target", 1, -1, 1)):
            with self.assertRaises(RefusedFormat) as refused:
                data.QueryGetData(fmt)
            self.assertEqual(refused.exception.scode, -2147221404)
        with self.assertRaises(RefusedFormat) as refused:
            data.EnumFormatEtc(2)
        self.assertEqual(refused.exception.scode, -2147467263)

    def test_drag_loop_status_changes_after_release_without_materialising_contents(self):
        data = promise.VirtualFiles([self.entry], lambda _: self.path, self.dropped)
        descriptor = data.GetData((10, None, 1, -1, 1))
        self.assertEqual(descriptor.value, promise.descriptors([self.entry]))
        self.assertEqual(data.GetData((12, None, 1, -1, 1)).value, b"\x01\0\0\0")
        data.released.set()
        self.assertEqual(data.GetData((12, None, 1, -1, 1)).value, b"\0\0\0\0")
        stream = data.GetData((11, None, 1, 0, 4))
        self.dropped.assert_not_called()
        self.assertEqual(stream.value.Read(2), b"ab")
