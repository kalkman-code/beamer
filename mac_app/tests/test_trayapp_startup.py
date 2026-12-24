"""The real TrayApp constructor runs to the end, on a notched screen with a real group journal.

beta.30 (build 8255) never opened: TrayApp built ControlWindow, grouped_settings imported its
pages, and the bundle carried one of them as Python 3.9 bytecode. No module built TrayApp, so
nothing failed before release. Each case runs trayapp_startup_probe.py in its own process with a
synthetic HOME. The bundle case runs the probe with a built Beamer.app's own interpreter and
modules: set BEAMER_GATE_BUNDLE to its path (the beta.30 bundle fails it with that bad magic
number; source alone cannot, as the fault was in the bundle). The build does not run it: an
AppKit app started without a window-server session aborts and leaves a crash report.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from core import feature_flags

ROOT = Path(__file__).resolve().parents[2]
PROBE = Path(__file__).with_name("trayapp_startup_probe.py")


class TrayAppStartupTests(unittest.TestCase):
    def probe(self, python, env):
        with tempfile.TemporaryDirectory(prefix="beamer-trayapp-") as directory:
            home, state = Path(directory) / "home", Path(directory) / "state"
            home.mkdir()
            state.mkdir()
            result = subprocess.run(
                [python, "-P", str(PROBE), str(state)], cwd=directory,
                env={"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", **env},
                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        line = next(line for line in result.stdout.splitlines() if line.startswith("TRAYAPP-PROBE "))
        report = json.loads(line.removeprefix("TRAYAPP-PROBE "))
        self.assertEqual(report["notch"], report["expected_notch"])
        self.assertEqual(report["notch_depth"], 32.0)
        self.assertTrue(report["groups_enabled"])
        self.assertEqual(report["groups"], ["Synthetic desk"])
        self.assertIn("computers", report["pages"])
        return report

    def test_source_constructor_completes(self):
        report = self.probe(sys.executable, {"PYTHONPATH": os.pathsep.join((str(ROOT / "mac_app"), str(ROOT)))})
        self.assertTrue(report["node_session"])
        self.assertEqual(report["front_checks"], 1)
        # The Beam endpoint exists only while Beam is on (off for 1.6, feature_flags.BEAM_ENABLED).
        self.assertEqual(report["beam_endpoint"], feature_flags.BEAM_ENABLED)
        self.assertEqual(report["opening_pages"], [report["opener"]])

    @unittest.skipUnless(os.environ.get("BEAMER_GATE_BUNDLE"), "BEAMER_GATE_BUNDLE names no built Beamer.app")
    def test_bundle_constructor_completes(self):
        bundle = Path(os.environ["BEAMER_GATE_BUNDLE"]).expanduser().resolve()
        resources = bundle / "Contents" / "Resources"
        report = self.probe(str(bundle / "Contents" / "MacOS" / "python"), {
            "PYTHONHOME": str(resources), "PYTHONPATH": str(resources), "RESOURCEPATH": str(resources)})
        self.assertTrue(report["grouped_settings"].startswith(str(resources)), report["grouped_settings"])
        self.assertEqual(report["frozen"], "macosx_app")


if __name__ == "__main__":
    unittest.main()
