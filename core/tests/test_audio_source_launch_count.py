import json
import os
import subprocess
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core import audio_macos, audio_product
from core.audio_macos import MacAudioAdapter
from core.audio_programmes import ProgrammeCapture
from core.audio_service import AudioService
from core.tests.audio_page_fixture import PEER

ROW = dict(id='4242', app_id='macos:com.example.Player', name='Player', audio=False,
           window=True, capture=False, available=True)


class SyntheticSourceHelper:

    def __init__(self, command, *, replies=None, hang=False):
        self.command = list(command)
        self.requests = 0
        self.replies = replies
        stdin_r, stdin_w = os.pipe()
        stdout_r, stdout_w = os.pipe()
        stderr_r, self._stderr_w = os.pipe()
        self.stdin = os.fdopen(stdin_w, 'wb', buffering=0)
        self.stdout = os.fdopen(stdout_r, 'rb', buffering=0)
        self.stderr = os.fdopen(stderr_r, 'rb', buffering=0)
        self._in, self._out = stdin_r, stdout_w
        self.returncode = None
        self.pid = 1_000_000 + id(self) % 1000
        self._done = threading.Event()
        os.write(self._out, b'ready\n')
        self._thread = threading.Thread(target=self._serve, args=(hang,), daemon=True)
        self._thread.start()

    def _serve(self, hang):
        try:
            while True:
                request = os.read(self._in, 1)
                if not request:
                    break
                self.requests += 1
                if hang:
                    self._done.wait()
                    break
                os.write(self._out, json.dumps([ROW]).encode() + b'\n')
                if self.replies is not None and self.requests >= self.replies:
                    break  # The helper dies after this many replies.
        except OSError:
            pass
        finally:
            for fd in (self._in, self._out, self._stderr_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
            self.returncode = 0

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self._thread.join(timeout)
        if self._thread.is_alive():
            raise subprocess.TimeoutExpired(self.command, timeout)
        return self.returncode

    def terminate(self):
        self._done.set()
        try:
            self.stdin.close()
        except OSError:
            pass

    kill = terminate

    def send_signal(self, _signal):
        self.terminate()


@unittest.skipIf(os.name == 'nt', 'the Mac helper is polled over POSIX pipes')
class SourceLaunchCountTests(unittest.TestCase):
    def setUp(self):
        self.launches = []
        self.one_shot = []
        self.helpers = []
        self.helper_options = {}
        patches = (
            patch('core.audio_macos.subprocess.Popen', side_effect=self._start),
            patch('core.audio_macos.subprocess.run', side_effect=self._run),
            patch('core.audio_macos.child_identity', side_effect=lambda process: ('synthetic', process.pid)),
        )
        for active in patches:
            active.start()
            self.addCleanup(active.stop)
        self.adapter = MacAudioAdapter(helper='/synthetic/beamer-audio', supported=True)
        self.addCleanup(self._finish)

    def _finish(self):
        self.adapter.close()
        for helper in self.helpers:
            helper.terminate()
            helper.wait(2)
            for pipe in (helper.stdin, helper.stdout, helper.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass

    def _start(self, command, **_options):
        self.launches.append(list(command))
        helper = SyntheticSourceHelper(command, **self.helper_options)
        self.helpers.append(helper)
        return helper

    def _run(self, command, **_options):
        self.one_shot.append(list(command))
        return subprocess.CompletedProcess(command, 0, json.dumps([ROW]).encode(), b'')

    def settings_poll(self):
        service = SimpleNamespace(adapter=self.adapter, lock=threading.RLock(), stop=threading.Event(),
                                  _sources=[], _sources_at=0.0, _sources_thread=object())
        AudioService._refresh_sources(service)
        return service._sources

    def test_a_minute_of_settings_and_mixer_polls_starts_one_helper(self):
        mix = ProgrammeCapture(self.adapter, 'macos', PEER,
                               audio_product.set_local_mix(dict(local_route=PEER)))
        self.addCleanup(mix.close)
        for tick in range(120):  # 60 s: the mixer every 0.5 s, Settings every 1 s.
            mix.refresh()
            if tick % 2 == 0:
                self.assertEqual([row['name'] for row in self.settings_poll()], ['Player'])
        self.assertEqual([row['id'] for row in self.adapter.enumerate_sources()], ['4242'])
        self.assertEqual(self.one_shot, [])
        self.assertEqual(self.launches, [['/synthetic/beamer-audio', 'sources-watch']])
        self.assertEqual(self.helpers[0].requests, 120 + 60 + 1)

    def test_a_helper_that_keeps_dying_is_restarted_once_per_back_off_not_per_poll(self):
        self.helper_options = dict(replies=1)
        clock = [1000.0]
        with patch('core.audio_macos.time.monotonic', side_effect=lambda: clock[0]):
            for tick in range(120):  # 60 s of polls twice a second.
                clock[0] = 1000.0 + tick * .5
                try:
                    self.adapter.mixer_sources()
                except OSError:
                    pass
                self.settings_poll()
                for helper in self.helpers:
                    helper.wait(2)  # Let a dying helper finish before the next poll.
        self.assertEqual(self.one_shot, [])
        self.assertLessEqual(len(self.launches), 3)
        self.assertGreaterEqual(len(self.launches), 2)

    def test_a_hung_helper_is_ended_and_not_replaced_by_a_launch_per_poll(self):
        self.helper_options = dict(hang=True)
        with patch.object(audio_macos, 'SOURCE_REQUEST_TIMEOUT_SECONDS', .05, create=True):
            for _ in range(20):
                with self.assertRaises(OSError):
                    self.adapter.poll_sources()
                self.assertEqual(self.settings_poll(), [])
        self.assertEqual(len(self.launches), 1)
        self.assertTrue(self.helpers[0].stdin.closed)
        self.assertEqual(self.one_shot, [])

    def test_the_mixer_never_waits_behind_a_settings_request(self):
        self.assertEqual([row['id'] for row in self.adapter.poll_sources()], ['4242'])
        results = []

        def mixer_pass():
            try:
                results.append([row['id'] for row in self.adapter.mixer_sources()])
            except OSError as error:
                results.append(error)

        self.adapter._source_lock.acquire()  # A Settings request is in flight.
        try:
            for reuse in (2.0, 0):
                with patch.object(audio_macos, 'SOURCE_REUSE_SECONDS', reuse, create=True):
                    control = threading.Thread(target=mixer_pass, daemon=True)
                    control.start()
                    control.join(.5)
                    self.assertFalse(control.is_alive(), 'the mixer waited behind Settings')
        finally:
            self.adapter._source_lock.release()
        self.assertEqual(results[0], ['4242'])
        self.assertIsInstance(results[1], OSError)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.helpers[0].requests, 1)

    def test_quit_ends_a_hung_request_at_once_and_starts_nothing_afterwards(self):
        self.helper_options = dict(hang=True)
        failed = []

        def request():
            try:
                self.adapter.poll_sources()
            except OSError as error:
                failed.append(error)

        with patch.object(audio_macos, 'SOURCE_REQUEST_TIMEOUT_SECONDS', 30, create=True):
            worker = threading.Thread(target=request)
            worker.start()
            deadline = time.monotonic() + 2
            while not (self.helpers and self.helpers[0].requests) and time.monotonic() < deadline:
                time.sleep(.01)
            began = time.monotonic()
            self.adapter.close()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic() - began, 3)
        self.assertEqual(len(failed), 1)
        self.assertEqual(self.adapter.poll_sources(), [])
        self.assertEqual(self.adapter.mixer_sources(), [])
        self.assertEqual(len(self.launches), 1)


if __name__ == '__main__':
    unittest.main()
