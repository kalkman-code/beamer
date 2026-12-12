"""Require installed-bundle qualification to execute a test."""
import contextlib
import io
import unittest
from unittest import mock

from tools import run_installed_mac


class InstalledMacRunnerTests(unittest.TestCase):
    def run_suite(self, suite):
        bundle = mock.Mock()
        bundle.identity.return_value = {"version": "synthetic"}
        with mock.patch.object(run_installed_mac, 'install', return_value=bundle), \
             mock.patch.object(run_installed_mac.sys, 'argv', ['runner', 'synthetic.module']), \
             mock.patch.object(unittest.defaultTestLoader, 'loadTestsFromName', return_value=suite), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return run_installed_mac.main()

    def test_empty_module_fails_qualification(self):
        self.assertNotEqual(self.run_suite(unittest.TestSuite()), 0)

    def test_executed_passing_test_succeeds(self):
        self.assertEqual(self.run_suite(unittest.TestSuite([unittest.FunctionTestCase(lambda: None)])), 0)

    def test_executed_failing_test_fails(self):
        def fail():
            raise AssertionError('synthetic failure')
        self.assertNotEqual(self.run_suite(unittest.TestSuite([unittest.FunctionTestCase(fail)])), 0)
