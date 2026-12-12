"""A successful launcher cannot turn degraded audio into a passing receipt."""

import copy
import io
from types import SimpleNamespace
from unittest.mock import patch
import subprocess
import unittest

from silent_service_probe import passed, lan


class SilentProbeTests(unittest.TestCase):
    def test_remote_receiver_uses_requested_synthetic_profile(self):
        class Receiver:
            stdout = io.BytesIO()
            stderr = io.BytesIO()
            def poll(self):
                return 4
        args = SimpleNamespace(mode='lan', opus='opus.dll', python='python.exe',
            remote_source='source', remote_home="C:/fixture's/profile", local_ip='127.0.0.1',
            port=24847, seconds=30, helper='helper.exe', latency_budget_ms=200,
            trace=True, remote='fixture', host='127.0.0.1', receipt=None)
        with patch('silent_service_probe.subprocess.Popen', return_value=Receiver()) as launch, \
                patch('silent_service_probe.subprocess.run', side_effect=AssertionError('sender started')):
            lan(args)
        command = launch.call_args.args[0][-1]
        required = [f"$env:{key}='C:/fixture''s/profile{suffix}';" for key, suffix in
                    (('HOME', ''), ('USERPROFILE', ''), ('APPDATA', '/roaming'), ('LOCALAPPDATA', '/local'),
                     ('TEMP', '/tmp'), ('TMP', '/tmp'))]
        # Never print the command: it also contains the disposable pairing credential.
        self.assertTrue(all(value in command for value in required),
                        'Remote receiver synthetic profile was not configured')
        self.assertTrue("$env:QT_QPA_PLATFORM='offscreen';" in command)
        self.assertTrue(command.index('New-Item') < command.index("& 'python.exe'"))

    def test_timeout_retains_sender_and_never_formats_secret_command(self):
        class Receiver:
            stdout = io.BytesIO(b'ready\n')
            stderr = io.BytesIO()
            returncode = None
            def wait(self, timeout):
                raise subprocess.TimeoutExpired(['ssh', 'DO-NOT-EXPOSE-PAIRING'], timeout)
            def poll(self):
                return 0
        sender = subprocess.CompletedProcess([], 4, b'{"receiver_finished":false}\n', b'')
        args = SimpleNamespace(mode='lan', opus='opus.dll', python='python.exe',
            remote_source='source', local_ip='127.0.0.1', port=24847, seconds=30,
            helper='helper.exe', latency_budget_ms=200, trace=True, remote='fixture',
            host='127.0.0.1', receipt=None)
        with patch('silent_service_probe.subprocess.Popen', return_value=Receiver()), \
                patch('silent_service_probe.subprocess.run', return_value=sender):
            result = lan(args)
        self.assertEqual(result['status'], 'degraded')
        self.assertEqual(result['sender_exit'], 4)
        self.assertEqual(result['sender'], {'receiver_finished': False})
        self.assertIn('TimeoutExpired', result['launcher_error'])
        self.assertNotIn('DO-NOT-EXPOSE-PAIRING', str(result))

    def test_receiver_failure_preserves_both_reports_without_waiting_for_pipe_eof(self):
        class Receiver:
            stdout = io.BytesIO(b'ready\n{"status":"degraded","pause_ledger":{"retained":42}}\n')
            stderr = io.BytesIO()
            returncode = None
            def wait(self, timeout):
                self.timeout = timeout
                raise subprocess.TimeoutExpired(['ssh'], timeout)
            def poll(self):
                return 0
        receiver = Receiver()
        sender = subprocess.CompletedProcess([], 4, b'{"receiver_finished":false}\n', b'')
        args = SimpleNamespace(mode='lan', opus='opus.dll', python='python.exe',
            remote_source='source', local_ip='127.0.0.1', port=24847, seconds=30,
            helper='helper.exe', latency_budget_ms=200, trace=True, remote='fixture',
            host='127.0.0.1', receipt=None)
        with patch('silent_service_probe.subprocess.Popen', return_value=receiver), \
                patch('silent_service_probe.subprocess.run', return_value=sender):
            result = lan(args)
        self.assertEqual(result['receiver']['pause_ledger'], {'retained': 42})
        self.assertGreater(receiver.timeout, 30)

    def test_failed_readiness_never_launches_sender(self):
        class Receiver:
            stdout = io.BytesIO()
            stderr = io.BytesIO(b'receiver failed before ready\n')
            def poll(self):
                return 4
        args = SimpleNamespace(mode='lan', opus='opus.dll', python='python.exe',
            remote_source='source', local_ip='127.0.0.1', port=24847, seconds=30,
            helper='helper.exe', latency_budget_ms=200, trace=True, remote='fixture',
            host='127.0.0.1', receipt=None)
        with patch('silent_service_probe.subprocess.Popen', return_value=Receiver()), \
                patch('silent_service_probe.subprocess.run', side_effect=AssertionError('sender started')):
            result = lan(args)
        self.assertEqual(result['sender_exit'], None)
        self.assertEqual(result['receiver_exit'], 4)
        self.assertIn('readiness', result['launcher_error'])
        self.assertIn('receiver failed before ready', result['receiver_error'])

    def test_requires_native_receiver_and_explicit_sender_completion(self):
        good = dict(sender_exit=0, receiver_exit=0,
            receiver=dict(status='ok'), sender=dict(receiver_finished=True, service_error='',
                workers=[dict(sent=3000, dropped=0, error='')]))
        self.assertTrue(passed(good))
        for branch, key, value in (('receiver', 'status', 'degraded'),
                                  ('sender', 'receiver_finished', False),
                                  ('sender', 'workers', []),
                                  ('sender', 'service_error', 'failed')):
            bad = copy.deepcopy(good)
            bad[branch][key] = value
            self.assertFalse(passed(bad))
        for key, value in (('dropped', 1), ('error', 'failed'), ('sent', 0)):
            bad = copy.deepcopy(good)
            bad['sender']['workers'][0][key] = value
            self.assertFalse(passed(bad))
        for key in ('sender_exit', 'receiver_exit'):
            bad = copy.deepcopy(good)
            bad[key] = 4
            self.assertFalse(passed(bad))


if __name__ == '__main__':
    unittest.main()
