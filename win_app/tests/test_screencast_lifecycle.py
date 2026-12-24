"""ScreenCast refusal and descriptor ownership with inert portal calls."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import portal_screencast as screencast


class ScreenCastLifecycleTests(unittest.TestCase):
    def capture(self, *, fd=17, streams=None):
        portal = Mock()
        portal.version.return_value = 4
        portal.token.return_value = "synthetic-session"
        portal.signals.return_value = []
        portal.call.return_value = (fd,)
        def request(interface, member, signature, arguments, session=None):
            arguments("synthetic-request")
            return ({"session_handle": "/synthetic/session"} if member == "CreateSession" else
                    {"streams": streams if streams is not None else [(4, {"position": (0, 0), "size": (1920, 1080), "source_type": 1})]}
                    if member == "Start" else {})
        portal.request.side_effect = request
        tokens = NS(read=lambda: "", write=Mock())
        close_fd = Mock()
        capture = screencast.ScreenCastCapture(connect=lambda: portal, tokens=tokens, consumer=object(),
                                               safety=lambda: True, close_fd=close_fd)
        self.addCleanup(capture.stop)
        return capture, portal, close_fd

    def test_invalid_descriptor_never_becomes_owned_or_reaches_close(self):
        for descriptor in (True, "17", -1):
            with self.subTest(descriptor=descriptor):
                capture, portal, close_fd = self.capture(fd=descriptor)
                self.assertFalse(capture.request_permission())
                self.assertFalse(capture.available())
                portal.close.assert_called_once()
                close_fd.assert_not_called()

    def test_missing_streams_revoke_session_without_leaking_portal(self):
        capture, portal, close_fd = self.capture(streams=[])
        self.assertFalse(capture.request_permission())
        self.assertEqual(capture._streams, [])
        portal.close.assert_called_once()
        close_fd.assert_not_called()

    def test_closed_signal_revokes_descriptor_once_and_capture_becomes_unavailable(self):
        capture, portal, close_fd = self.capture()
        self.assertTrue(capture.request_permission())
        portal.signals.return_value = [("/synthetic/session", screencast.SESSION, "Closed", ())]
        self.assertFalse(capture.available())
        self.assertFalse(capture.available())
        portal.close.assert_called_once()
        close_fd.assert_called_once_with(17)

    def test_disable_during_remote_open_rejects_late_success_and_closes_valid_descriptor(self):
        capture, portal, close_fd = self.capture()
        def open_remote(*args):
            capture.set_enabled(False)
            return (17,)
        portal.call.side_effect = open_remote
        self.assertFalse(capture.request_permission())
        self.assertFalse(capture.available())
        close_fd.assert_called_once_with(17)
        portal.close.assert_called_once()

    def test_safety_observation_failure_refuses_capture_without_touching_consumer(self):
        capture, portal, close_fd = self.capture()
        capture._consumer = Mock()
        capture._safety = Mock(side_effect=RuntimeError("observation unavailable"))
        self.assertTrue(capture.request_permission())
        self.assertFalse(capture.safe())
        self.assertIsNone(capture.capture((0, 0, 160, 96)))
        capture._consumer.capture.assert_not_called()
