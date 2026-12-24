"""Synthetic portal replies; these tests never contact the desktop portal."""

import os
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QThread, QTimer
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

import flatpak_startup_qt
import portal
import theme
from win_app.tests.portal_fakes import FakeBus
from core.tests import waiting


class BackgroundBus(FakeBus):
    REQUESTS = FakeBus.REQUESTS | {"RequestBackground"}

    def receive(self, timeout):
        if self.aborted:
            raise OSError("cancelled")
        return super().receive(timeout)


class FlatpakStartupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()

    def page(self, answer=(0, {"autostart": True}), **kwargs):
        bus = BackgroundBus()
        bus.answers["RequestBackground"] = answer
        self.addCleanup(os.close, bus._read)
        self.addCleanup(os.close, bus._write)
        connect_threads = []

        def connect():
            connect_threads.append(threading.get_ident())
            return bus

        page = flatpak_startup_qt.FlatpakStartupModule(connect=connect, **kwargs)
        self.addCleanup(self.dispose, page)
        page.setStyleSheet(theme.stylesheet())
        return page, bus, connect_threads

    def dispose(self, page):
        page.shutdown()
        if page._worker is not None:
            page._worker.join(waiting.HANG_SECONDS)
        if isValid(page):
            page.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def until(self, predicate):
        end = time.monotonic() + waiting.HANG_SECONDS
        while not predicate() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.002)
        self.assertTrue(predicate(), "worker did not reach the expected state")

    def test_render_and_refresh_never_request_consent_and_start_unknown(self):
        page, bus, threads = self.page()
        page.resize(330, 260)
        page.show()
        self.app.processEvents()
        page.grab()
        page._reflect()
        self.assertIsNone(page.confirmed)
        self.assertIn("unknown", page.status.text())
        self.assertTrue(page.enable.isEnabled())
        self.assertTrue(page.disable.isEnabled())
        self.assertTrue(page.cancel.isHidden())
        self.assertEqual(bus.calls, [])
        self.assertEqual(threads, [])

    def test_explicit_enable_keeps_event_loop_running_and_applies_on_qt_thread(self):
        page, bus, threads = self.page(answer=None)
        reflected_threads = []
        reflect = page._reflect

        def record(message=""):
            reflected_threads.append(QThread.currentThread())
            reflect(message)

        page._reflect = record
        page.enable.click()
        self.until(lambda: bool(bus.made("RequestBackground")))
        pulses = []
        QTimer.singleShot(0, lambda: pulses.append(True))
        self.app.processEvents()
        self.assertEqual(pulses, [True])
        self.assertFalse(page.enable.isEnabled())
        self.assertFalse(page.disable.isEnabled())
        self.assertNotEqual(threads, [threading.get_ident()])
        request = bus.made("RequestBackground")[0]
        self.assertEqual(request[1]["commandline"], ("as", ["beamer", "--hidden"]))
        bus.emit("/org/freedesktop/portal/desktop/request/1_42/beamer1", portal.REQUEST,
                 "Response", (0, {"autostart": True}))
        self.until(lambda: page._worker is None)
        self.assertTrue(page.confirmed)
        self.assertTrue(bus.closed)
        self.assertTrue(all(thread == self.app.thread() for thread in reflected_threads))

    def test_disable_is_available_from_unknown_and_requires_confirmation(self):
        page, bus, _ = self.page(answer=(0, {"autostart": False}))
        page.disable.click()
        self.until(lambda: page._worker is None)
        self.assertIs(page.confirmed, False)
        self.assertEqual(bus.made("RequestBackground")[0][1]["autostart"], ("b", False))
        self.assertIn("disabled", page.status.text())

    def test_denial_cancellation_and_bad_reply_restore_confirmed_controls(self):
        for answer in ((1, {}), (2, {}), (0, {}), (0, {"autostart": True})):
            with self.subTest(answer=answer):
                page, bus, _ = self.page(answer=answer)
                page.confirmed = True
                page._reflect()
                page.disable.click()
                self.until(lambda: page._worker is None)
                self.assertIs(page.confirmed, True)
                self.assertFalse(page.enable.isEnabled())
                self.assertTrue(page.disable.isEnabled())
                self.assertIn("could not change", page.status.text())
                self.assertTrue(bus.closed)

    def test_missing_portal_reports_error_without_claiming_disabled(self):
        page, bus, _ = self.page()
        bus.failures["RequestBackground"] = portal.PortalError("No background portal")
        page.enable.click()
        self.until(lambda: page._worker is None)
        self.assertIsNone(page.confirmed)
        self.assertIn("could not change startup", page.status.text())
        self.assertNotIn("No background portal", page.status.text())
        self.assertIn("unknown", page.status.text())

    def test_cancel_aborts_worker_and_returns_to_unknown_without_retry(self):
        page, bus, _ = self.page(answer=None)
        page.enable.click()
        self.until(lambda: bool(bus.made("RequestBackground")))
        worker = page._worker
        page.cancel.click()
        self.until(lambda: page._worker is None)
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertTrue(bus.aborted)
        self.assertTrue(bus.closed)
        self.assertIsNone(page.confirmed)
        self.assertTrue(page.enable.isEnabled())
        self.assertTrue(page.disable.isEnabled())
        self.assertEqual(len(bus.made("RequestBackground")), 1)

    def test_destroying_parent_cancels_without_touching_deleted_widgets(self):
        parent = QWidget()
        page, bus, _ = self.page(answer=None, parent=parent)
        page.enable.click()
        self.until(lambda: bool(bus.made("RequestBackground")))
        worker = page._worker
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertTrue(bus.aborted)
        self.app.processEvents()

    def test_teardown_during_connect_closes_late_bus_without_request(self):
        page, bus, _ = self.page()
        entered, release = threading.Event(), threading.Event()

        def connect():
            entered.set()
            release.wait(waiting.HANG_SECONDS)
            return bus

        page._connect = connect
        page.enable.click()
        self.assertTrue(waiting.happened(entered))
        worker = page._worker
        page.shutdown()
        page.request(False)
        release.set()
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertTrue(bus.closed)
        self.assertEqual(bus.calls, [])


if __name__ == "__main__":
    unittest.main()
