"""A missing native prerequisite must never qualify a partially executed module."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from core.tests import waiting


RUNNER = Path(__file__).resolve().parents[1] / "linux_unittest.py"


class QualificationVerdictTests(unittest.TestCase):
    def run_fixture(self, skip):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "native_fixture.py").write_text(
                "import unittest\nclass Native(unittest.TestCase):\n"
                " def test_executed(self): pass\n"
                f" @unittest.skipIf({skip!r}, 'native prerequisite unavailable')\n"
                " def test_requires_native(self): pass\n")
            result = root / "result.json"
            child = subprocess.run([sys.executable, "-B", str(RUNNER), "native_fixture", "--result", str(result)],
                                   env=dict(os.environ, PYTHONPATH=str(root)), capture_output=True, timeout=waiting.HANG_SECONDS)
            return child.returncode, json.loads(result.read_text())

    def test_one_pass_and_one_skip_refuses_qualification(self):
        code, result = self.run_fixture(True)
        self.assertNotEqual(code, 0)
        self.assertEqual(result["executed"], 1)
        self.assertEqual(len(result["skipped"]), 1)
        self.assertFalse(result["passed"])

    def test_fully_executed_module_qualifies(self):
        code, result = self.run_fixture(False)
        self.assertEqual(code, 0)
        self.assertEqual(result["executed"], 2)
        self.assertTrue(result["passed"])
