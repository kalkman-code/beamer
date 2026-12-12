"""The remote shell must retain the receiver's degraded verdict exit code."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from silent_service_probe import lan


class ReceiverExitTests(unittest.TestCase):
    def test_remote_shell_explicitly_returns_native_exit_code(self):
        args = SimpleNamespace(mode='lan', opus='synthetic-opus.dll', python='python.exe',
            remote_source='C:/synthetic-source', local_ip='127.0.0.1', port=24847,
            seconds=30, helper='synthetic-helper.exe', latency_budget_ms=200,
            trace=True, remote='synthetic-host')
        with patch('silent_service_probe.subprocess.Popen', side_effect=RuntimeError('stop before launch')) as start:
            with self.assertRaisesRegex(RuntimeError, 'stop before launch'):
                lan(args)
        command = start.call_args.args[0]
        self.assertTrue(command[-1].endswith('; exit $LASTEXITCODE"'))


if __name__ == '__main__':
    unittest.main()
