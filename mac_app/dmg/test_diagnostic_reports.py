import json
from pathlib import Path
import plistlib
import tempfile
import unittest

from diagnostic_reports import beamer_reports, is_beamer_report


class DiagnosticReportFilterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.bundle = self.root / "Beamer.app"
        self.contents = self.bundle / "Contents"
        (self.contents / "Helpers").mkdir(parents=True)
        (self.contents / "MacOS").mkdir()
        with (self.contents / "Info.plist").open("wb") as destination:
            plistlib.dump({"CFBundleExecutable": "BeamerLauncher"}, destination)
        for relative in ("Helpers/beamer-helper", "MacOS/beamer-audio", "MacOS/python"):
            executable = self.contents / relative
            executable.touch()
            executable.chmod(0o755)
        self.reports = self.root / "DiagnosticReports"
        self.reports.mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def report(self, filename, content):
        path = self.reports / filename
        path.write_text(content, encoding="utf-8")
        return path

    def test_matches_canonical_process_names_and_bundle_helpers(self):
        cases = (
            ("main.ips", {"procName": "BeamerLauncher"}),
            ("beamer.ips", {"procName": "bEaMeR"}),
            ("helper.ips", {"procName": "beamer-helper"}),
            ("audio.ips", {"procName": "beamer-audio"}),
            ("python.ips", {"procPath": str(self.contents / "MacOS/python")}),
        )
        for filename, metadata in cases:
            with self.subTest(filename=filename):
                path = self.report(filename, json.dumps(metadata))
                self.assertTrue(is_beamer_report(path, self.bundle))

    def test_ignores_other_apps_system_processes_and_unattributed_reports(self):
        cases = (
            ("HorseDex.ips", {"procName": "HorseDex"}),
            ("daemon.ips", {"procName": "runningboardd"}),
            ("outside.ips", {"procPath": "/Applications/Other.app/Contents/MacOS/python"}),
        )
        for filename, metadata in cases:
            with self.subTest(filename=filename):
                path = self.report(filename, json.dumps(metadata))
                self.assertFalse(is_beamer_report(path, self.bundle))

    def test_reads_legacy_crash_report_process_name(self):
        path = self.report("legacy.crash", "Process: beamer-helper [123]\nPath: /somewhere\n")
        self.assertTrue(is_beamer_report(path, self.bundle))

    def test_snapshot_contains_only_beamer_reports(self):
        self.report("beamer.ips", json.dumps({"procName": "Beamer"}))
        self.report("unrelated.ips", json.dumps({"procName": "HorseDex"}))
        self.assertEqual(beamer_reports(self.reports, self.bundle), ["beamer.ips"])


if __name__ == "__main__":
    unittest.main()
