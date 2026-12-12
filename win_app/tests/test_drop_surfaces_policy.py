"""Drop surface generations and queue failure handling without native handles or windows."""
import importlib
import queue
import struct
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QMimeData, QPoint, QRect, QUrl
from PySide6.QtWidgets import QApplication
import file_drag_selection


event = NS(WaitForSingleObject=Mock(return_value=258), INFINITE=-1)
modules = {name: Mock() for name in ("win32api", "win32file", "win32pipe", "win32security")}
modules.update({"pywintypes": NS(error=OSError), "win32con": NS(WAIT_TIMEOUT=258), "win32event": event,
                "drop_helper_ipc": NS(Channel=Mock(), pipe_pid=Mock(), token_identity=Mock())})
with patch.dict("sys.modules", modules):
    helper = importlib.import_module("drop_helper_main")


class DropSurfacePolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def surfaces(self):
        with patch.object(helper.threading, "Thread"):
            surfaces = helper.Surfaces(Mock(), Mock(), "inert-parent")
        event.WaitForSingleObject.return_value = 258
        return surfaces

    def test_drag_enter_uses_shell_selection_instead_of_generic_url(self):
        parent = b"\x03\x00D\0\0"
        child = b"\x03\x00F\0\0"
        mime = QMimeData()
        mime.setUrls([QUrl("file:///C:/Users/test/Desktop/desktop.ini")])
        mime.setData('application/x-qt-windows-mime;value="Shell IDList Array"',
                     struct.pack("<III", 1, 12, 12 + len(parent)) + parent + child)
        event = Mock()
        event.mimeData.return_value = mime
        owner = Mock()
        target = helper.Target(owner)
        with patch.object(file_drag_selection, "_shell_path",
                   return_value=r"C:\Users\test\Desktop\Report.txt") as resolve:
            target.dragEnterEvent(event)
        owner.paths.assert_called_once_with([r"C:\Users\test\Desktop\Report.txt"])
        resolve.assert_called_once_with(parent[:-2] + child)
        event.accept.assert_called_once()

    def test_shell_selection_preserves_all_explicit_items_including_system_files(self):
        parent, first, second = b"\0\0", b"\x03\x00F\0\0", b"\x03\x00I\0\0"
        mime = QMimeData()
        mime.setData(file_drag_selection.SHELL_SELECTION,
                     struct.pack("<IIII", 2, 16, 18, 23) + parent + first + second)
        selected = [r"C:\Users\test\Desktop\Report.txt", r"C:\Users\test\Desktop\desktop.ini"]
        with patch.object(file_drag_selection, "_shell_path", side_effect=selected) as resolve:
            self.assertEqual(file_drag_selection.windows_drag_paths(mime), selected)
        self.assertEqual([call.args for call in resolve.call_args_list], [(first,), (second,)])

    def test_corrupt_shell_selection_cannot_fall_back_to_a_generic_file_url(self):
        mime = QMimeData()
        mime.setData(file_drag_selection.SHELL_SELECTION, struct.pack("<III", 1, 12, 24))
        mime.setUrls([QUrl("file:///C:/Users/test/Desktop/Report.txt")])
        with patch.object(file_drag_selection, "_shell_path") as resolve:
            self.assertEqual(file_drag_selection.windows_drag_paths(mime), [])
        resolve.assert_not_called()

    def test_paths_have_current_generation_and_queue_overflow_fails_closed(self):
        surfaces = self.surfaces()
        surfaces.generation = 7
        self.assertTrue(surfaces.paths([r"C:\synthetic.txt"]))
        self.assertEqual(surfaces.outgoing.get_nowait(), {"kind": "paths", "generation": 7, "paths": [r"C:\synthetic.txt"]})
        for _ in range(32):
            surfaces.outgoing.put_nowait({"kind": "state"})
        self.assertFalse(surfaces.paths([]))
        self.assertTrue(surfaces.failed.is_set())

    def test_large_selection_replaces_stale_queue_with_explicit_notice(self):
        surfaces = self.surfaces()
        surfaces.outgoing = queue.Queue(maxsize=1)
        surfaces.outgoing.put_nowait({"kind": "paths", "generation": 0, "paths": []})
        paths = ["C:\\" + "x" * 20000 for _ in range(4)]
        self.assertFalse(surfaces.paths(paths))
        self.assertEqual(surfaces.outgoing.get_nowait(), {"kind": "notice", "generation": 0, "reason": "selection_too_large"})
        self.assertFalse(surfaces.failed.is_set())

    def test_tick_coalesces_state_and_carries_entered_paths_to_new_generation(self):
        surfaces = self.surfaces()
        target = Mock(entered=[r"C:\synthetic.txt"])
        target.geometry.return_value = QRect(0, 0, 20, 20)
        target.isVisible.return_value = True
        surfaces.incoming.put_nowait({"generation": 1, "rects": [[0, 0, 10, 10]], "probe": None})
        surfaces.incoming.put_nowait({"generation": 2, "rects": [], "probe": [0, 0, 20, 20]})
        with patch.object(helper, "Target", return_value=target), \
                patch.object(helper.QCursor, "pos", return_value=QPoint(5, 5)):
            surfaces.tick()
        target.setGeometry.assert_called_once_with(0, 0, 20, 20)
        self.assertEqual(surfaces.generation, 2)
        self.assertEqual(surfaces.outgoing.get_nowait()["paths"], [r"C:\synthetic.txt"])
        surfaces.incoming.put_nowait({"generation": 2, "rects": [], "probe": None})
        surfaces.tick()
        target.hide.assert_called_once()
        self.assertEqual(target.entered, [])

    def test_parent_exit_or_failed_transport_quits_without_constructing_targets(self):
        for failed, parent in ((True, 258), (False, 0)):
            surfaces = self.surfaces()
            if failed:
                surfaces.failed.set()
            event.WaitForSingleObject.return_value = parent
            with patch.object(helper, "Target") as target:
                surfaces.tick()
            surfaces.app.quit.assert_called_once()
            target.assert_not_called()

    def test_reader_rejects_malformed_state_and_wakes_failure(self):
        surfaces = self.surfaces()
        surfaces.channel.read.return_value = {"kind": "untrusted"}
        surfaces.read()
        self.assertTrue(surfaces.failed.is_set())
        self.assertIsNone(surfaces.outgoing.get_nowait())

    def test_invalid_helper_invocation_returns_before_opening_a_process(self):
        with patch.object(helper.sys, "argv", ["helper", "untrusted-pipe", "42"]):
            self.assertEqual(helper.main(), 2)
        helper.win32api.OpenProcess.assert_not_called()
