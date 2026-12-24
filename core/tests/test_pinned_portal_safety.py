"""Pinned file drops observe session safety without captures or GUI-thread processes."""
import threading
import unittest

from win_app.pinned_portal_safety import SessionSafety
from core.tests import waiting


class SessionSafetyTests(unittest.TestCase):
    def test_default_off_never_queries_session_and_started_observation_expires(self):
        queried = threading.Event()
        now = [1.0]
        def check():
            queried.set()
            return True
        observer = SessionSafety(check, clock=lambda: now[0])
        self.addCleanup(observer.close)
        self.assertFalse(observer.safe())
        self.assertFalse(queried.is_set())
        observer.start()
        self.assertTrue(waiting.happened(queried))
        observer._thread.join(.01)
        self.assertTrue(observer.safe())
        now[0] += 2
        self.assertFalse(observer.safe())

    def test_stop_revokes_a_late_worker_observation(self):
        entered, release = threading.Event(), threading.Event()
        def check():
            entered.set()
            release.wait(1)
            return True
        observer = SessionSafety(check)
        self.addCleanup(observer.close)
        observer.start()
        self.assertTrue(waiting.happened(entered))
        observer.stop()
        release.set()
        observer._thread.join(1)
        self.assertFalse(observer.safe())

    def test_failed_or_inactive_observation_is_never_unlocked(self):
        queried = threading.Event()
        def check():
            queried.set()
            raise OSError("session unavailable")
        observer = SessionSafety(check)
        self.addCleanup(observer.close)
        observer.start()
        self.assertTrue(waiting.happened(queried))
        observer._thread.join(.01)
        self.assertFalse(observer.safe())


if __name__ == "__main__":
    unittest.main()
