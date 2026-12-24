"""Carry-home state and Qt timers with native input mocked."""

import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from tests.native_drag_fixture import drag_module
from core.tests import waiting

drag = drag_module()

PEER = b"p" * 16


class HomeTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        adapter = self.adapter = drag.NativeFileDrag.__new__(drag.NativeFileDrag)
        QObject.__init__(adapter)
        adapter.native_running, adapter._shielded = threading.Event(), False
        adapter.handing_off = adapter.keeping = False
        adapter.paths, adapter._probe = [], None
        adapter.keep_lock = threading.Lock()
        adapter.service = mock.Mock()
        adapter.service.capable.side_effect = lambda peer: peer == PEER
        adapter.home.connect(adapter._carry_home)
        self.events, self.held = [], {"left"}
        self.patches = [
            mock.patch.object(drag.input_injector, "_buttons_down", self.held),
            mock.patch.object(drag.input_injector, "inject_key",
                              side_effect=lambda key, down: self.events.append((key, down))),
            mock.patch.object(drag.input_injector, "inject_mouse_button", side_effect=self._button),
            mock.patch.object(drag.input_injector, "inject_mouse_move", side_effect=self._move),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.files_after = None

    def _button(self, name, down):
        self.events.append((name, down))
        (self.held.add if down else self.held.discard)(name)

    def _move(self, dx, dy):
        self.events.append("move")
        if self.files_after is not None and self.events.count("move") >= self.files_after:
            # What EdgeTarget.dragEnterEvent records once OLE finds the probe.
            self.adapter.paths = ["C:\\Users\\test-user\\a.txt"]

    def settle(self):
        deadline = time.monotonic() + waiting.HANG_SECONDS
        while (self.adapter.keeping or self.adapter.handing_off) and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.assertFalse(self.adapter.keeping)

    def test_only_a_capable_owner_with_nothing_else_in_flight_leaves_its_press(self):
        adapter = self.adapter
        self.assertFalse(adapter.carry_home(b"o" * 16))
        adapter.native_running.set()
        self.assertFalse(adapter.carry_home(PEER))
        adapter.native_running.clear()
        adapter.handing_off = True
        self.assertFalse(adapter.carry_home(PEER))
        adapter.handing_off = False
        injector = drag.DragInjector(mock.Mock(), adapter)
        self.assertTrue(injector.keep_drag(PEER))
        self.assertTrue(adapter.keeping)
        self.assertFalse(adapter.carry_home(PEER), "one carry at a time")
        self.settle()

    def test_the_backstop_release_leaves_a_kept_press_held(self):
        released = []
        delegate = mock.Mock()
        delegate.release_all.side_effect = lambda: released.append(set(self.held))
        injector = drag.DragInjector(delegate, self.adapter)
        self.adapter.keeping = True
        injector.release_all()
        self.assertEqual([set()], released)
        self.assertEqual({"left"}, self.held)
        self.adapter.keeping = False
        injector.release_all()
        self.assertEqual({"left"}, released[-1])

    def test_a_file_under_the_press_is_escaped_then_released_then_carried_home(self):
        self.files_after = 2
        self.assertTrue(self.adapter.carry_home(PEER))
        self.settle()
        actions = [event for event in self.events if event != "move"]
        self.assertEqual([("esc", True), ("esc", False), ("left", False)], actions)
        self.adapter.service.begin.assert_called_once_with(PEER, ["C:\\Users\\test-user\\a.txt"], home=True)
        self.assertEqual([], self.adapter.paths)
        self.assertFalse(self.adapter._probe.isVisible())

    def test_a_drag_without_files_is_only_released(self):
        self.assertTrue(self.adapter.carry_home(PEER))
        self.settle()
        self.assertEqual([("left", False)], [event for event in self.events if event != "move"])
        self.adapter.service.begin.assert_not_called()

    def close_adapter(self):
        self.adapter.timer = mock.Mock()
        self.adapter.targets = []
        self.adapter.phone_zone = self.adapter.active_cancel = None
        self.adapter.close()

    def test_quit_while_probing_releases_the_kept_press_without_more_input(self):
        self.files_after = 1
        with mock.patch.object(drag, "QTimer") as timer:
            self.assertTrue(self.adapter.carry_home(PEER))
            look = timer.singleShot.call_args.args[1]
            self.close_adapter()
            look()
        self.assertEqual(self.events, ["move", ("left", False)])
        self.assertFalse(self.adapter.keeping)
        self.adapter.service.begin.assert_not_called()
        self.assertFalse(self.adapter.carry_home(PEER))

    def test_quit_after_escape_does_not_transfer_files_or_release_a_later_press(self):
        self.files_after = 1
        with mock.patch.object(drag, "QTimer") as timer:
            self.assertTrue(self.adapter.carry_home(PEER))
            timer.singleShot.call_args.args[1]()
            release = timer.singleShot.call_args.args[1]
            self.close_adapter()
            self.held.add("left")
            release()
        self.adapter.service.begin.assert_not_called()
        self.assertEqual(self.held, {"left"})
        self.assertEqual(self.events, ["move", ("esc", True), ("esc", False), ("left", False)])

    def test_quit_cancels_the_queued_switch_to_the_other_computer(self):
        self.adapter.app = mock.Mock()
        self.adapter.app.sender.go.return_value = False
        self.adapter.targets = []
        with mock.patch.object(drag, "QTimer") as timer:
            self.adapter._handoff((PEER, "left", 0.2, "0", "right", ["file"]))
            switch = timer.singleShot.call_args.args[1]
            self.close_adapter()
            switch()
        self.adapter.app.sender.go.assert_not_called()
        self.adapter.service.begin.assert_not_called()

    def test_quit_while_checking_the_peer_cannot_claim_a_new_press(self):
        def capable(peer):
            self.close_adapter()
            return True
        self.adapter.service.capable.side_effect = capable
        self.assertFalse(self.adapter.carry_home(PEER))
        self.assertFalse(self.adapter.keeping)
        self.assertEqual(self.events, [])

    def test_a_press_already_gone_is_not_released_again(self):
        self.files_after = 1
        self.held.clear()
        self.assertTrue(self.adapter.carry_home(PEER))
        self.settle()
        self.assertNotIn(("left", False), self.events)
        self.adapter.service.begin.assert_called_once()


if __name__ == "__main__":
    unittest.main()
