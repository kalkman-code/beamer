"""A launcher execution and later page imports must share one PyObjC registry."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


class EntrypointIdentityTests(unittest.TestCase):
    def test_main_entrypoint_reuses_module_for_lazy_page_imports(self):
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run(
            [sys.executable, '-B', str(root / 'tools/probe_mac_entrypoint.py'),
             str(root / 'mac_app/kvm_bridge_app.py')],
            env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('"same_module": true', result.stdout)


if __name__ == '__main__':
    unittest.main()
