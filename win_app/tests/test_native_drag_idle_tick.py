"""The native file-drag tick stops while no drag is possible and restarts when one becomes possible (WEIGHT171b)."""

import os
import queue
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QObject, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from tests.native_drag_fixture import drag_module

drag = drag_module()
PEER = bytes(range(8))


class IdleTickTests(unittest.TestCase):
    def setUp(self):
        self.qapp = QApplication.instance() or QApplication([])
        adapter = self.adapter = drag.NativeFileDrag.__new__(drag.NativeFileDrag)
        QObject.__init__(adapter)
        adapter.paths, adapter.targets = [], []
        adapter.handing_off = adapter.keeping = False
        adapter.native_running = threading.Event()
        adapter.active_cancel = None
        adapter._run = None
        adapter._shielded = False
        adapter.phone_zone = None
        adapter._helper_generation = 0
        adapter._helper_probe = None
        adapter.drop_helper = mock.Mock(closed=threading.Event(), events=queue.Queue())
        self.capable = False
        adapter.service = mock.Mock()
        adapter.service.active.return_value = False
        adapter.service.capable.side_effect = lambda peer: self.capable
        adapter.app = mock.Mock(_files_peer_caps={})
        adapter.app.sender = mock.Mock(redirecting=False, input_mode="both", edges_held=False, _models=[])
        adapter.app.sender._desktop_module.return_value = mock.Mock(button_down=lambda name: False)
        adapter.timer = QTimer(adapter)
        adapter.timer.setInterval(30)
        adapter.timer.timeout.connect(adapter.tick)
        adapter.woken.connect(adapter._resume)

    def tearDown(self):
        self.adapter.timer.stop()
        self.adapter.deleteLater()
        self.qapp.processEvents()

    def pair_a_file_peer(self):
        self.capable = True
        self.adapter.app._files_peer_caps = {PEER: frozenset({"files_v1"})}

    def test_idle_with_no_capable_peer_stops_the_timer(self):
        self.adapter.timer.start()
        self.adapter.tick()
        self.assertFalse(self.adapter.timer.isActive())

    def test_idle_timer_fires_at_most_once_in_a_second(self):
        self.adapter.timer.setInterval(150)
        self.adapter.timer.start()
        QTest.qWait(1000)
        self.assertLessEqual(self.adapter.service.tick.call_count, 1)

    def test_a_capable_peer_keeps_the_timer_running(self):
        self.pair_a_file_peer()
        self.adapter.timer.start()
        self.adapter.tick()
        self.assertTrue(self.adapter.timer.isActive())

    def test_a_phone_zone_keeps_the_timer_running(self):
        self.adapter.phone_zone = mock.Mock(owns_drag=False)
        self.adapter.phone_zone.tick.return_value = False
        self.adapter.timer.start()
        self.adapter.tick()
        self.assertTrue(self.adapter.timer.isActive())

    def test_work_in_flight_keeps_the_timer_running(self):
        for name in ("handing_off", "keeping"):
            with self.subTest(name):
                setattr(self.adapter, name, True)
                self.adapter.timer.start()
                self.adapter.tick()
                self.assertTrue(self.adapter.timer.isActive())
                setattr(self.adapter, name, False)
        self.adapter.native_running.set()
        self.adapter.tick()
        self.assertTrue(self.adapter.timer.isActive())
        self.adapter.native_running.clear()
        self.adapter.service.active.return_value = True
        self.adapter.tick()
        self.assertTrue(self.adapter.timer.isActive())

    def test_a_file_peer_arriving_on_another_thread_restarts_the_tick(self):
        self.adapter.timer.start()
        self.adapter.tick()
        self.assertFalse(self.adapter.timer.isActive())
        self.pair_a_file_peer()
        worker = threading.Thread(target=self.adapter.wake)
        worker.start()
        worker.join()
        QTest.qWait(50)
        self.assertTrue(self.adapter.timer.isActive())
        ticks = self.adapter.service.tick.call_count
        QTest.qWait(200)
        self.assertGreater(self.adapter.service.tick.call_count, ticks)

    def test_a_wake_after_close_does_not_restart_the_tick(self):
        self.adapter._closed = True
        self.adapter.wake()
        QTest.qWait(50)
        self.assertFalse(self.adapter.timer.isActive())

    def test_peer_losing_the_capability_lets_the_tick_stop_again(self):
        self.pair_a_file_peer()
        self.adapter.timer.start()
        self.adapter.tick()
        self.assertTrue(self.adapter.timer.isActive())
        self.capable = False
        self.adapter.app._files_peer_caps = {}
        self.adapter.tick()
        self.assertFalse(self.adapter.timer.isActive())


if __name__ == "__main__":
    unittest.main()
