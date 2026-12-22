"""Offline unit tests for tools/j6_keyboard_esc_live.py helpers (never runs live checks)."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from tools import j6_keyboard_esc_live as live


class J6LiveScriptHelperTests(unittest.TestCase):
    def test_diagnostic_report_diff_and_verdict_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "existing.ips").write_text("old", encoding="utf-8")
            before = live.diagnostic_report_names(folder)
            (folder / "Beamer-2026-12-16.ips").write_text("new", encoding="utf-8")
            after = live.diagnostic_report_names(folder)
            added = live.added_diagnostic_reports(before, after)
            self.assertEqual(added, ["Beamer-2026-12-16.ips"])

        clean = live.summarise_results(
            [{"name": "L140_focus", "passed": True}, {"name": "L138_triple_esc", "passed": True}],
            added_reports=[],
        )
        self.assertTrue(clean["passed"])
        self.assertEqual(clean["failed"], [])
        self.assertEqual(clean["total"], 2)

        with_crash = live.summarise_results(
            [{"name": "L140_focus", "passed": True}],
            added_reports=["Beamer-2026-12-16.ips"],
        )
        self.assertFalse(with_crash["passed"])

        with_failure = live.summarise_results(
            [{"name": "L140_focus", "passed": True}, {"name": "L138_triple_esc", "passed": False}],
            added_reports=[],
        )
        self.assertFalse(with_failure["passed"])
        self.assertEqual(with_failure["failed"], ["L138_triple_esc"])

    def test_stub_language_backend_enforces_installed_and_admit(self):
        backend = live._StubLanguageBackend(initial="en", installed=("en", "ru"))
        self.assertEqual(backend.current_language(), "en")
        self.assertFalse(backend.select_language("ru", admit=lambda _op: False))
        self.assertEqual(backend.current_language(), "en")
        self.assertTrue(backend.select_language("ru", admit=lambda op: op()))
        self.assertEqual(backend.current_language(), "ru")
        self.assertFalse(backend.select_language("de"))
        self.assertEqual(backend.history, ["ru"])

    def test_cli_parser_and_guide_output(self):
        parser = live.build_parser()
        pc_args = parser.parse_args(
            ["pc", "--mac-id", "0102030405060708090a0b0c0d0e0f10", "--mac-host", "192.0.2.20", "--native-hkl"]
        )
        self.assertEqual(pc_args.role, "pc")
        self.assertTrue(pc_args.native_hkl)
        self.assertTrue(pc_args.keyboard_sync)

        mac_args = parser.parse_args(
            [
                "mac",
                "--store",
                "/tmp/j6",
                "--pc",
                "192.0.2.10:24791",
                "--pc-control",
                "192.0.2.10:24792",
                "--native-tis",
                "--scenario",
                "all",
            ]
        )
        self.assertEqual(mac_args.role, "mac")
        self.assertTrue(mac_args.native_tis)
        self.assertEqual(mac_args.scenario, "all")

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = live.main(["guide"])
        self.assertEqual(code, 0)
        text = buf.getvalue()
        self.assertIn("L140", text)
        self.assertIn("L138", text)
        self.assertIn("beamer-appkit.py", text)


if __name__ == "__main__":
    unittest.main()
