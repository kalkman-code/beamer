import tempfile
import unittest
from pathlib import Path

from core import picture_in_picture as pip
from core.tests import made_up_time
from core.tests.test_picture_in_picture import Capture


@made_up_time.each_test
class ScreenViewSessionTests(unittest.TestCase):
    def test_approved_request_has_no_session_deadline(self):
        now = 0
        capture = Capture()
        sent = []
        service = pip.Service(capture, clock=lambda: now)
        service.attach('link', 'peer', 'Computer', {pip.CAPABILITY}, lambda m: sent.append(m) or True)
        service.handle('link', dict(type=pip.MESSAGE, action='request', request='1' * 32))
        capture.approve(True)
        now = 125
        service.tick()
        service._worker.join(2)
        self.assertEqual(sent[-1]['action'], 'frame')
        service.cancel('peer')
        self.assertFalse(service.needs_tick())

    def test_saved_display_survives_restart_but_not_new_pairing(self):
        class Source(Capture):
            def request_for_pair(self, name, callback, remembered):
                self.remembered = remembered
                callback(True, 'display-uuid' if remembered is None else None)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            for index, (pairing, expected) in enumerate(((b'a', None), (b'a', 'display-uuid'), (b'b', None))):
                source = Source()
                service = pip.Service(source, approvals=pip.approval_store(path))
                service.attach('link', 'peer', 'Computer', {pip.CAPABILITY}, lambda _: True, pairing=pairing)
                service.handle('link', dict(type=pip.MESSAGE, action='request', request=str(index) * 32))
                self.assertEqual(source.remembered, expected)
                service.close()

    def test_capture_failure_reports_unavailable_to_viewer(self):
        capture = Capture()
        capture.capture = lambda: None
        sent = []
        service = pip.Service(capture)
        service.attach('link', 'peer', 'Computer', {pip.CAPABILITY}, lambda m: sent.append(m) or True)
        service.handle('link', dict(type=pip.MESSAGE, action='request', request='1' * 32))
        capture.approve(True)
        service.tick()
        service._worker.join(2)
        self.assertEqual(sent[-1]['status'], 'unavailable')
