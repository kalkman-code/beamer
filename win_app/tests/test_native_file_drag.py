"""Native OLE contracts and portable file-descriptor and drag-decision tests."""

from pathlib import Path
import ctypes.wintypes
import struct
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if sys.platform == "win32":
    import pythoncom
    from win32com.server.exception import COMException
    from win32com.server.util import wrap

from tests.native_drag_fixture import drag_module
from core.tests import waiting

drag = drag_module()
windows_ole = unittest.skipUnless(
    sys.platform == "win32", "Requires real pywin32 OLE wrappers and Windows STA/capture; covered on the Windows rig.")


class DescriptorTests(unittest.TestCase):
    def test_descriptors_include_utf16_names_file_flags_and_64_bit_sizes(self):
        manifest = [
            {"path": "folder/é.txt", "kind": "file", "size": (1 << 32) + 7},
            {"path": "empty", "kind": "dir", "size": 0},
        ]
        payload = drag.descriptors(manifest)
        self.assertEqual(2, struct.unpack_from("<I", payload)[0])
        record_size = struct.calcsize("<I16s4iI6I2I520s")
        self.assertEqual(4 + 2 * record_size, len(payload))

        first = payload[4:4 + record_size]
        self.assertEqual(0x80, struct.unpack_from("<I", first, 36)[0])
        self.assertEqual((1, 7), struct.unpack_from("<2I", first, 64))
        self.assertEqual("folder\\é.txt", first[72:].decode("utf-16-le").rstrip("\0"))
        second = payload[4 + record_size:]
        self.assertEqual(0x10, struct.unpack_from("<I", second, 36)[0])
        self.assertEqual("empty", second[72:].decode("utf-16-le").rstrip("\0"))

    def test_filename_bound_is_measured_in_utf16_units(self):
        accepted = [{"path": "a" * 259, "kind": "file", "size": 0}]
        self.assertEqual(1, struct.unpack_from("<I", drag.descriptors(accepted))[0])
        with self.assertRaisesRegex(ValueError, "259 UTF-16 units"):
            drag.descriptors([{"path": "a" * 260, "kind": "file", "size": 0}])


@windows_ole
class DataObjectTests(unittest.TestCase):
    def setUp(self):
        pythoncom.CoInitialize()
        self.addCleanup(pythoncom.CoUninitialize)
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.temp.cleanup)
        self.payload = Path(self.temp.name) / "source.bin"
        self.payload.write_bytes(b"abcdef")
        self.entry = {"path": "item.txt", "kind": "file", "size": 6}
        self.wait_file = mock.Mock(return_value=self.payload)
        self.dropped = mock.Mock()
        self.data = wrap(drag.VirtualFiles([self.entry], self.wait_file, self.dropped),
                         pythoncom.IID_IDataObject)

    def test_wrapped_data_object_returns_file_contents_as_a_seekable_stream(self):
        fmt = (drag.CONTENTS, None, pythoncom.DVASPECT_CONTENT, 0, pythoncom.TYMED_ISTREAM)
        medium = self.data.GetData(fmt)
        self.assertEqual(pythoncom.TYMED_ISTREAM, medium.tymed)
        stream = medium.data
        self.assertEqual(b"ab", stream.Read(2))
        self.assertEqual(1, stream.Seek(-1, 1))
        self.assertEqual(b"bc", stream.Read(2))
        self.assertEqual(4, stream.Seek(-2, 2))
        self.assertEqual(b"ef", stream.Read(2))
        self.assertEqual(6, stream.Stat(0)[2])  # pywin32 never returns pwcsName to a client
        self.assertEqual(0, stream.Seek(0, 0))
        clone = stream.Clone()
        self.assertEqual(b"abc", clone.Read(3))
        self.assertEqual(0, stream.Seek(0, 1))
        self.wait_file.assert_called_with("item.txt")
        self.dropped.assert_called_with(True)

    def test_wrapped_data_object_exposes_descriptor_and_rejects_bad_formats(self):
        descriptor = self.data.GetData((drag.DESCRIPTOR, None, pythoncom.DVASPECT_CONTENT, -1,
                                        pythoncom.TYMED_HGLOBAL))
        self.assertEqual(pythoncom.TYMED_HGLOBAL, descriptor.tymed)
        invalid = (drag.CONTENTS, None, pythoncom.DVASPECT_CONTENT, 2, pythoncom.TYMED_ISTREAM)
        server = drag.VirtualFiles([self.entry], self.wait_file, self.dropped)
        stream = drag.PromiseStream(self.entry, self.wait_file, self.dropped)
        large = dict(self.entry, size=17 * 1024 * 1024)
        oversized = drag.PromiseStream(large, self.wait_file, self.dropped)
        for name, operation, status in (
                ('format', lambda: server.QueryGetData(invalid), -2147221404),
                ('enumeration', lambda: server.EnumFormatEtc(pythoncom.DATADIR_SET), -2147467263),
                ('read-here', lambda: server.GetDataHere(), -2147467263),
                ('read-limit', lambda: oversized.Read(large['size']), -2147287010),
                ('read-only', lambda: stream.Write(b''), -2147287035)):
            with self.subTest(operation=name):
                with self.assertRaises(COMException) as refused:
                    operation()
                self.assertEqual(refused.exception.scode, status)
        with self.assertRaises(pythoncom.com_error) as refused:
            self.data.GetData((drag.CONTENTS, None, pythoncom.DVASPECT_CONTENT, 2,
                               pythoncom.TYMED_ISTREAM))
        self.assertEqual(refused.exception.hresult, -2147221404)
        self.wait_file.assert_not_called()
        self.dropped.assert_not_called()

    def test_a_target_setting_its_drop_effect_is_taken_not_refused(self):
        # Qt sets two HGLOBAL formats on every Drop. A refusal double-freed them.
        medium = pythoncom.STGMEDIUM()
        medium.set(pythoncom.TYMED_HGLOBAL, struct.pack("<I", 1))
        self.data.SetData((drag.DESCRIPTOR, None, pythoncom.DVASPECT_CONTENT, -1, pythoncom.TYMED_HGLOBAL),
                          medium, True)
        self.wait_file.assert_not_called()

    def test_in_shell_drag_loop_flag_tracks_physical_release(self):
        released = threading.Event()
        wait_file = mock.Mock()
        data = wrap(drag.VirtualFiles([self.entry], wait_file, self.dropped, released),
                    pythoncom.IID_IDataObject)
        fmt = (drag.IN_DRAG_LOOP, None, pythoncom.DVASPECT_CONTENT, -1, pythoncom.TYMED_HGLOBAL)

        before_release = data.GetData(fmt)
        self.assertEqual(pythoncom.TYMED_HGLOBAL, before_release.tymed)
        self.assertEqual(1, struct.unpack_from("<I", before_release.data)[0])
        released.set()
        after_release = data.GetData(fmt)
        self.assertEqual(pythoncom.TYMED_HGLOBAL, after_release.tymed)
        self.assertEqual(0, struct.unpack_from("<I", after_release.data)[0])
        wait_file.assert_not_called()


class DropSourceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(drag, "_input_state", return_value="synthetic input state"))

    def test_escape_and_cancel_event_cancel_but_physical_release_drops(self):
        cancelled, released = threading.Event(), threading.Event()
        source = drag.DropSource(cancelled, released)
        self.assertEqual(0, source.QueryContinueDrag(False, 0))
        self.assertEqual(drag.CANCEL, source.QueryContinueDrag(True, 0))
        cancelled.set()
        self.assertEqual(drag.CANCEL, source.QueryContinueDrag(False, 0))
        cancelled.clear()
        released.set()
        self.assertEqual(drag.DROP, source.QueryContinueDrag(False, 0))

    def test_the_press_window_goes_only_once_the_press_is_seen(self):
        source = drag.DropSource(threading.Event(), threading.Event())
        gone = mock.Mock()
        source.first_query = gone
        source.QueryContinueDrag(False, 0)
        gone.assert_not_called()
        source.QueryContinueDrag(False, drag.MK_LBUTTON)
        source.QueryContinueDrag(False, drag.MK_LBUTTON)
        gone.assert_called_once_with()

    def test_the_drop_escape_and_a_cancel_each_decide_exactly_once(self):
        for press in ("release", "escape", "cancel"):
            cancelled, released = threading.Event(), threading.Event()
            source = drag.DropSource(cancelled, released)
            source.decided = decided = mock.Mock()
            source.QueryContinueDrag(False, drag.MK_LBUTTON)
            decided.assert_not_called()
            (released.set if press == "release" else cancelled.set if press == "cancel" else lambda: None)()
            self.assertIn(source.QueryContinueDrag(press == "escape", 0), (drag.DROP, drag.CANCEL))
            source.QueryContinueDrag(press == "escape", 0)
            decided.assert_called_once_with()


@windows_ole
class NativeStartTests(unittest.TestCase):
    """Windows never sees the Mac's held press, so the receiving side makes its own."""

    def run_start(self, effect_of, attach=lambda adapter: (1, 2), wait=True, on_detach=None):
        """effect_of(adapter, source, events) stands in for DoDragDrop, on the drag's own STA."""
        events, held = [], set()
        adapter = drag.NativeFileDrag.__new__(drag.NativeFileDrag)
        drag.QObject.__init__(adapter)
        adapter.held, adapter.events = held, events
        adapter._shielded = False

        def button(name, down):
            events.append((name, down))
            (held.add if down else held.discard)(name)
        adapter.native_running = threading.Event()
        cancelled, finished = threading.Event(), threading.Event()
        adapter.endings = []

        def do_drag(data, source, effects):
            events.append("drag")
            return effect_of(adapter, source, events)

        def ended(dropped):
            adapter.endings.append(dropped)
            finished.set()

        def detach(pair):
            events.append("detach")
            if on_detach is not None:
                on_detach()

        patches = [mock.patch.object(drag, "_attach_foreground_input", side_effect=lambda: attach(adapter)),
                   mock.patch.object(drag, "_detach_input", side_effect=detach),
                   mock.patch.object(drag, "_press_window", return_value=7),
                   mock.patch.object(drag, "_destroy_window"),
                   mock.patch.object(drag, "_input_state", return_value=""),
                   mock.patch.object(drag.pythoncom, "DoDragDrop", side_effect=do_drag),
                   mock.patch.object(drag.input_injector, "_buttons_down", held),
                   mock.patch.object(drag.input_injector, "inject_mouse_button", side_effect=button)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        drag.NativeFileDrag.start(adapter, "id", [{"path": "a.txt", "kind": "file", "size": 1}], cancelled,
                                  lambda: events.append("started"), ended, None)
        if wait:
            self.assertTrue(waiting.happened(finished))
            self.wait_until(lambda: not adapter.native_running.is_set())
        return events if wait else adapter

    def wait_until(self, condition):
        for _ in range(500):
            if condition():
                return
            threading.Event().wait(.01)
        self.fail("timed out")

    def test_presses_before_the_drag_and_holds_through_a_drop(self):
        def dropped(adapter, source, events):
            # The forwarded release, as DragInjector passes it on.
            adapter.released.set()
            adapter.held.discard("left")
            return drag.COPY
        self.assertEqual([("left", True), "started", "drag", "detach"], self.run_start(dropped))

    def test_a_release_before_the_press_presses_nothing(self):
        def released_while_starting(adapter):
            adapter.released.set()
            return (1, 2)
        events = self.run_start(lambda *_: drag.COPY, attach=released_while_starting)
        self.assertNotIn(("left", True), events)
        self.assertNotIn(("left", False), events)

    def test_a_cancelled_drag_lets_go_of_its_press(self):
        self.assertEqual([("left", True), "started", "drag", "detach", ("left", False)],
                         self.run_start(lambda *_: 0))

    def test_terminal_query_releases_native_capture_before_detaching_and_entering_drop(self):
        # No desktop input: a hidden STA window stands in for OLE's capture window.
        for cancel in (False, True):
            captures, detached_captures = [], []

            def drop(adapter, source, events):
                user32 = drag._user32()
                user32.GetCapture.restype = ctypes.wintypes.HWND
                user32.SetCapture.argtypes = [ctypes.wintypes.HWND]
                user32.SetCapture.restype = ctypes.wintypes.HWND
                hwnd = user32.CreateWindowExW(0, "STATIC", None, drag.WS_POPUP,
                                              0, 0, 1, 1, None, None, None, None)
                try:
                    user32.SetCapture(hwnd)
                    captures.append(user32.GetCapture())
                    (adapter.active_cancel if cancel else adapter.released).set()
                    source.QueryContinueDrag(False, 0)
                    captures.append(user32.GetCapture())
                    events.append("target drop")
                    adapter.held.discard("left")
                    return 0 if cancel else drag.COPY
                finally:
                    user32.ReleaseCapture()
                    user32.DestroyWindow(hwnd)

            with self.subTest(cancel=cancel):
                self.run_start(drop, on_detach=lambda: detached_captures.append(drag._user32().GetCapture()))
                self.assertEqual(2, len(captures))
                self.assertTrue(captures[0], "the native capture was established")
                self.assertEqual(1, len(detached_captures))
                self.assertFalse(detached_captures[0], "release capture on the STA before splitting queues")
                self.assertFalse(captures[1], "OLE capture must end before queues detach and Drop starts")

    def test_every_decided_end_leaves_the_input_queue_before_the_target_returns(self):
        # Cover an accepted drop, a refused drop, a target that never reads, Escape, and a cancel
        # (owner change, timeout or remote cancel all set the same event).
        for end in ("accepted", "refused", "unread", "escape", "cancel"):
            def decide(adapter, source, events, end=end):
                if end == "cancel":
                    adapter.active_cancel.set()
                elif end != "escape":
                    adapter.released.set()
                source.QueryContinueDrag(end == "escape", drag.MK_LBUTTON)
                events.append("target returns")
                adapter.held.discard("left")
                return drag.COPY if end in ("accepted", "unread") else 0
            events = self.run_start(decide)
            with self.subTest(end):
                self.assertEqual(["drag", "detach", "target returns"], events[2:5])
                self.assertEqual(1, events.count("detach"))

    def test_an_unread_drop_gets_one_lone_release_and_a_read_drop_none(self):
        # Explorer waits for a release on its own thread before reading the contents.
        for read in (False, True):
            def drop(adapter, source, events, read=read):
                adapter.released.set()
                adapter.held.discard("left")
                source.QueryContinueDrag(False, 0)
                if read:
                    adapter._run["read"] = True
                threading.Event().wait(drag.DROP_NUDGE_S + .3)
                events.append("target returns")
                return drag.COPY
            events = self.run_start(drop)
            during = events[events.index("drag"):events.index("target returns")]
            with self.subTest(read=read):
                self.assertEqual([] if read else [("left", False)], [e for e in during if isinstance(e, tuple)])

    def test_a_target_that_never_returns_ends_the_drag_and_leaves_a_newer_one_alone(self):
        gate = threading.Event()

        def hang(adapter, source, events):
            adapter.released.set()
            adapter.held.discard("left")
            source.QueryContinueDrag(False, 0)
            gate.wait(waiting.HANG_SECONDS)
            return drag.COPY
        adapter = self.run_start(hang, wait=False)
        self.wait_until(lambda: "detach" in adapter.events)
        adapter._watch_hang(now=100.0)
        adapter._watch_hang(now=100.0 + drag.DROP_HANG_S)
        self.assertEqual([], adapter.endings, "still within the grace")
        with self.assertLogs("Beamer", level="WARNING"):
            adapter._watch_hang(now=100.1 + drag.DROP_HANG_S)
        self.assertEqual([False], adapter.endings)
        self.assertFalse(adapter.native_running.is_set())
        adapter.native_running.set()
        adapter.held.add("left")
        gate.set()
        self.wait_until(lambda: len(adapter.endings) == 2)
        threading.Event().wait(.1)
        self.assertTrue(adapter.native_running.is_set(), "the newer drag's flag stays")
        self.assertNotIn(("left", False), adapter.events, "the newer drag's press stays")

    def test_a_target_blocking_before_ole_decides_is_never_abandoned(self):
        gate = threading.Event()

        def blocks_in_drag_over(adapter, source, events):
            adapter.released.set()
            adapter.held.discard("left")
            gate.wait(waiting.HANG_SECONDS)
            return 0
        adapter = self.run_start(blocks_in_drag_over, wait=False)
        self.wait_until(lambda: adapter.released.is_set())
        adapter._watch_hang(now=0.0)
        adapter._watch_hang(now=1000.0)
        self.assertEqual([], adapter.endings)
        self.assertTrue(adapter.native_running.is_set(), "the shield stays up")
        gate.set()
        self.wait_until(lambda: adapter.endings == [False])

    def test_a_target_that_reads_is_never_called_hung(self):
        gate = threading.Event()

        def reads(adapter, source, events):
            adapter.released.set()
            source.QueryContinueDrag(False, 0)
            adapter._run["read"] = True
            gate.wait(waiting.HANG_SECONDS)
            return drag.COPY
        adapter = self.run_start(reads, wait=False)
        self.wait_until(lambda: adapter._run is not None and adapter._run["read"])
        adapter._watch_hang(now=0.0)
        adapter._watch_hang(now=1000.0)
        self.assertEqual([], adapter.endings)
        gate.set()
        self.wait_until(lambda: adapter.endings == [True])


if __name__ == "__main__":
    unittest.main()
