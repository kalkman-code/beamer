"""Ownership checks for the disposable Linux display proof children."""

import os
from pathlib import Path
import subprocess
import sys
import json
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from linux_proof_process import OwnedProcess, finish, identity
from core.tests import waiting


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux procfs ownership proof")
class OwnedProcessTests(unittest.TestCase):
    def test_birth_and_parent_are_checked_before_stopping_own_child(self):
        child = OwnedProcess([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(finish, child)
        self.assertEqual(child._launch_identity, identity(child.pid))
        self.assertEqual(child._launch_identity[0], os.getpid())
        finish(child)
        self.assertIsNotNone(child.returncode)

    def test_changed_birth_refuses_signal_and_leaves_child_alive(self):
        child = OwnedProcess([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(finish, child)
        module = sys.modules[OwnedProcess.__module__]
        with patch.object(module, "identity", return_value=(os.getpid(), -1)):
            with self.assertRaisesRegex(RuntimeError, "ancestry/birth changed"):
                child.terminate()
        self.assertIsNone(child.poll())

    def test_completed_child_needs_no_signal(self):
        child = OwnedProcess([sys.executable, "-c", "pass"])
        child.wait(timeout=waiting.HANG_SECONDS)
        with patch.object(subprocess.Popen, "send_signal", side_effect=AssertionError("unexpected signal")):
            finish(child)

    def test_recorded_grandchild_is_cleaned_after_its_parent_exits(self):
        with tempfile.TemporaryDirectory() as temporary:
            registry = Path(temporary) / "launches.jsonl"
            env = dict(os.environ, BEAMER_LINUX_PROOF_SCOPE="synthetic-proof-scope",
                       BEAMER_LINUX_PROOF_REGISTRY=str(registry))
            code = ("import sys; sys.path.insert(0," + repr(str(Path(__file__).resolve().parents[1])) + "); "
                    "from linux_proof_process import OwnedProcess; "
                    "OwnedProcess([sys.executable,'-c','import time; time.sleep(30)'])")
            with patch.dict(os.environ, env):
                child = OwnedProcess([sys.executable, "-c", code], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    child.wait(timeout=waiting.HANG_SECONDS)
                    records = [json.loads(line) for line in registry.read_text().splitlines()]
                    grandchild = next(row for row in records if row["creator"][0] == child.pid)
                    module = sys.modules[OwnedProcess.__module__]
                    self.assertTrue(module._running(grandchild))
                    finish(child)
                    self.assertFalse(module._running(grandchild))
                finally:
                    finish(child)
