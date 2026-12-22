"""Unit and integration tests for the macOS signing identity manifest gate."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import mac_identity_manifest as gate


TEAM_ID = "YNL35YT683"
RC3_12841_ZIP = Path(
    os.environ.get(
        "BEAMER_SIGNED_12841_ZIP",
        "/tmp/beamer-signed-archives/Beamer-1.6.3-12841-signed-app.zip",
    )
)
RELEASE_12817_ZIP = Path(
    os.environ.get(
        "BEAMER_SIGNED_12817_ZIP",
        "/tmp/beamer-signed-archives/Beamer-1.6.2-12817-signed-app.zip",
    )
)
COMMITTED_MANIFEST = ROOT / "mac_app" / "identity-manifest.json"
MANIFEST_SCRIPT = ROOT / "tools" / "mac_identity_manifest.py"


def _dr(identifier: str, team: str = TEAM_ID) -> str:
    return (
        f'designated => identifier "{identifier}" and anchor apple generic '
        "and certificate 1[field.1.2.840.113635.100.6.2.6] /* exists */ "
        "and certificate leaf[field.1.2.840.113635.100.6.1.13] /* exists */ "
        f"and certificate leaf[subject.OU] = {team}"
    )


def _sample_manifest() -> dict:
    return {
        "schema_version": gate.SCHEMA_VERSION,
        "entries": [
            {
                "path": ".",
                "kind": "bundle",
                "identifier": "uk.co.kalkman.beamer",
                "team_identifier": TEAM_ID,
                "designated_requirement": _dr("uk.co.kalkman.beamer"),
            },
            {
                "path": "Contents/Frameworks/Python.framework",
                "kind": "bundle",
                "identifier": "org.python.python",
                "team_identifier": TEAM_ID,
                "designated_requirement": _dr("org.python.python"),
            },
            {
                "path": "Contents/Frameworks/Python.framework/Versions/3.12/Python",
                "kind": "mach-o",
                "identifier": "org.python.python",
                "team_identifier": TEAM_ID,
                "designated_requirement": _dr("org.python.python"),
            },
            {
                "path": "Contents/Frameworks/libopus.0.dylib",
                "kind": "mach-o",
                "identifier": "libopus.0",
                "team_identifier": TEAM_ID,
                "designated_requirement": _dr("libopus.0"),
            },
            {
                "path": "Contents/MacOS/Beamer",
                "kind": "mach-o",
                "identifier": "uk.co.kalkman.beamer",
                "team_identifier": TEAM_ID,
                "designated_requirement": _dr("uk.co.kalkman.beamer"),
            },
            {
                "path": "Contents/MacOS/BeamerFinder.app",
                "kind": "bundle",
                "identifier": "uk.co.kalkman.beamer.finder",
                "team_identifier": TEAM_ID,
                "designated_requirement": _dr("uk.co.kalkman.beamer.finder"),
            },
            {
                "path": "Contents/MacOS/beamer-audio",
                "kind": "mach-o",
                "identifier": "uk.co.kalkman.beamer",
                "team_identifier": TEAM_ID,
                "designated_requirement": _dr("uk.co.kalkman.beamer"),
            },
            {
                "path": "Contents/MacOS/python",
                "kind": "mach-o",
                "identifier": "python",
                "team_identifier": TEAM_ID,
                "designated_requirement": _dr("python"),
            },
            {
                "path": "Contents/Resources/lib/python3.12/lib-dynload/_json.so",
                "kind": "mach-o",
                "identifier": "_json",
                "team_identifier": TEAM_ID,
                "designated_requirement": _dr("_json"),
            },
        ],
    }


def _set_entry(manifest: dict, path: str, **updates) -> None:
    for entry in manifest["entries"]:
        if entry["path"] == path:
            entry.update(updates)
            return
    raise AssertionError(f"entry not found: {path}")


class IdentityManifestComparisonTests(unittest.TestCase):
    def test_identical_manifests_pass(self):
        baseline = _sample_manifest()
        actual = copy.deepcopy(baseline)
        self.assertEqual(gate.compare_manifests(baseline, actual), [])

    def test_identifier_change_fails_with_clear_diff(self):
        baseline = _sample_manifest()
        actual = copy.deepcopy(baseline)
        _set_entry(actual, "Contents/MacOS/beamer-audio", identifier="beamer-audio")
        diffs = gate.compare_manifests(baseline, actual)
        self.assertEqual(len(diffs), 1)
        self.assertIn("CHANGED Identifier at Contents/MacOS/beamer-audio", diffs[0])
        self.assertIn("uk.co.kalkman.beamer", diffs[0])
        self.assertIn("beamer-audio", diffs[0])

    def test_designated_requirement_change_fails_even_with_same_identifier(self):
        baseline = _sample_manifest()
        actual = copy.deepcopy(baseline)
        _set_entry(
            actual,
            ".",
            designated_requirement='designated => identifier "uk.co.kalkman.beamer" and anchor apple generic',
        )
        diffs = gate.compare_manifests(baseline, actual)
        self.assertEqual(len(diffs), 1)
        self.assertIn("CHANGED DR at .", diffs[0])

    def test_team_identifier_change_fails(self):
        baseline = _sample_manifest()
        actual = copy.deepcopy(baseline)
        _set_entry(actual, "Contents/MacOS/Beamer", team_identifier="OTHERTEAM9")
        diffs = gate.compare_manifests(baseline, actual)
        self.assertEqual(len(diffs), 1)
        self.assertIn("CHANGED TeamIdentifier at Contents/MacOS/Beamer", diffs[0])

    def test_missing_main_bundle_executable_fails(self):
        baseline = _sample_manifest()
        actual = copy.deepcopy(baseline)
        actual["entries"] = [
            entry for entry in actual["entries"] if entry["path"] != "Contents/MacOS/beamer-audio"
        ]
        diffs = gate.compare_manifests(baseline, actual)
        self.assertEqual(len(diffs), 1)
        self.assertIn("MISSING main-bundle executable: Contents/MacOS/beamer-audio", diffs[0])

    def test_added_main_bundle_executable_fails(self):
        baseline = _sample_manifest()
        actual = copy.deepcopy(baseline)
        actual["entries"].append(
            {
                "path": "Contents/MacOS/extra-helper",
                "kind": "mach-o",
                "identifier": "uk.co.kalkman.beamer.extra",
                "team_identifier": TEAM_ID,
                "designated_requirement": _dr("uk.co.kalkman.beamer.extra"),
            }
        )
        diffs = gate.compare_manifests(baseline, actual)
        self.assertEqual(len(diffs), 1)
        self.assertIn("ADDED main-bundle executable: Contents/MacOS/extra-helper", diffs[0])

    def test_added_unsigned_or_adhoc_nested_binary_fails(self):
        baseline = _sample_manifest()
        actual = copy.deepcopy(baseline)
        actual["entries"].append(
            {
                "path": "Contents/Frameworks/libextra.dylib",
                "kind": "mach-o",
                "identifier": "libextra",
                "team_identifier": None,
                "designated_requirement": 'designated => cdhash H"deadbeef"',
            }
        )
        diffs = gate.compare_manifests(baseline, actual)
        self.assertEqual(len(diffs), 1)
        self.assertIn("ADDED unsigned or ad-hoc binary: Contents/Frameworks/libextra.dylib", diffs[0])

    def test_python_framework_helper_hash_only_change_is_ignored_when_dr_unchanged(self):
        baseline = _sample_manifest()
        actual = copy.deepcopy(baseline)
        for path in (
            "Contents/Frameworks/Python.framework/Versions/3.12/Python",
            "Contents/Resources/lib/python3.12/lib-dynload/_json.so",
        ):
            _set_entry(baseline, path, cdhash="aaaa1111", sha256="1111")
            _set_entry(actual, path, cdhash="bbbb2222", sha256="2222")
        self.assertEqual(gate.compare_manifests(baseline, actual), [])

    def test_python_framework_helper_hash_change_with_dr_change_fails(self):
        baseline = _sample_manifest()
        actual = copy.deepcopy(baseline)
        path = "Contents/Resources/lib/python3.12/lib-dynload/_json.so"
        _set_entry(baseline, path, cdhash="aaaa1111")
        _set_entry(actual, path, cdhash="bbbb2222", designated_requirement='designated => cdhash H"bbbb2222"')
        diffs = gate.compare_manifests(baseline, actual)
        self.assertTrue(any("CHANGED DR at " + path in diff for diff in diffs), diffs)

    def test_non_python_framework_hash_change_fails_when_hash_field_present(self):
        baseline = _sample_manifest()
        actual = copy.deepcopy(baseline)
        _set_entry(baseline, "Contents/MacOS/Beamer", cdhash="aaaa1111")
        _set_entry(actual, "Contents/MacOS/Beamer", cdhash="bbbb2222")
        diffs = gate.compare_manifests(baseline, actual)
        self.assertEqual(len(diffs), 1)
        self.assertIn("CHANGED cdhash at Contents/MacOS/Beamer", diffs[0])


class IdentityManifestParsingAndBuildTests(unittest.TestCase):
    def test_parse_codesign_dv_and_dr(self):
        dv = (
            "Executable=/tmp/Beamer.app/Contents/MacOS/Beamer\n"
            "Identifier=uk.co.kalkman.beamer\n"
            "TeamIdentifier=YNL35YT683\n"
        )
        self.assertEqual(gate.parse_codesign_dv(dv), ("uk.co.kalkman.beamer", "YNL35YT683"))
        self.assertEqual(
            gate.parse_codesign_dv("Identifier=adhoc-bin\nTeamIdentifier=not set\n"),
            ("adhoc-bin", None),
        )
        dr = 'Executable=/tmp/Beamer.app/Contents/MacOS/Beamer\n# designated\ndesignated => identifier "uk.co.kalkman.beamer"\n'
        self.assertEqual(
            gate.parse_designated_requirement(dr),
            'designated => identifier "uk.co.kalkman.beamer"',
        )

    def test_build_manifest_returns_sorted_bundles_and_machos(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Beamer.app"
            (app / "Contents/MacOS/BeamerFinder.app/Contents/MacOS").mkdir(parents=True)
            (app / "Contents/Resources").mkdir(parents=True)
            (app / "Contents/Info.plist").write_text("<plist/>", encoding="utf-8")
            (app / "Contents/MacOS/Beamer").write_bytes(b"macho")
            (app / "Contents/MacOS/BeamerFinder.app/Contents/MacOS/BeamerFinder").write_bytes(b"macho")
            (app / "Contents/Resources/notes.txt").write_text("plain", encoding="utf-8")

            def fake_runner(cmd, **kwargs):
                if cmd[0] == "/usr/bin/file":
                    out = bytearray()
                    for raw_path in cmd[cmd.index("--") + 1 :]:
                        kind = (
                            "Mach-O 64-bit executable arm64"
                            if raw_path.endswith(("Beamer", "BeamerFinder"))
                            else "ASCII text"
                        )
                        out.extend(raw_path.encode() + b"\0" + kind.encode() + b"\0")
                    return subprocess.CompletedProcess(cmd, 0, bytes(out), b"")
                target = Path(cmd[-1])
                ident = (
                    "uk.co.kalkman.beamer.finder"
                    if "BeamerFinder" in str(target)
                    else "uk.co.kalkman.beamer"
                )
                if cmd[1] == "-dv":
                    return subprocess.CompletedProcess(
                        cmd, 0, "", f"Identifier={ident}\nTeamIdentifier={TEAM_ID}\n"
                    )
                if cmd[1] == "-d" and cmd[2] == "-r-":
                    return subprocess.CompletedProcess(cmd, 0, _dr(ident) + "\n", "")
                raise AssertionError(f"unexpected command: {cmd}")

            manifest = gate.build_manifest(app, max_workers=1, runner=fake_runner)
            paths = [entry["path"] for entry in manifest["entries"]]
            self.assertEqual(paths, sorted(paths))
            self.assertEqual(
                paths,
                [
                    ".",
                    "Contents/MacOS/Beamer",
                    "Contents/MacOS/BeamerFinder.app",
                    "Contents/MacOS/BeamerFinder.app/Contents/MacOS/BeamerFinder",
                ],
            )
            self.assertNotIn("Contents/Resources/notes.txt", paths)


class IdentityManifestCliAndChangelogTests(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(MANIFEST_SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_check_passes_and_fails_on_fixture_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            expected_path = root / "expected.json"
            actual_ok_path = root / "actual-ok.json"
            actual_bad_path = root / "actual-bad.json"

            baseline = _sample_manifest()
            bad = copy.deepcopy(baseline)
            _set_entry(bad, "Contents/MacOS/beamer-audio", identifier="beamer-audio")

            expected_path.write_text(json.dumps(baseline), encoding="utf-8")
            actual_ok_path.write_text(json.dumps(baseline), encoding="utf-8")
            actual_bad_path.write_text(json.dumps(bad), encoding="utf-8")

            ok = self._run_cli("--check", str(expected_path), "--actual-manifest", str(actual_ok_path))
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("OK", ok.stdout)

            fail = self._run_cli("--check", str(expected_path), "--actual-manifest", str(actual_bad_path))
            self.assertNotEqual(fail.returncode, 0)
            self.assertIn("Contents/MacOS/beamer-audio", fail.stderr)
            self.assertIn("--update-manifest", fail.stderr)

    def test_update_manifest_requires_changelog_reprompt_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = root / "identity-manifest.json"
            actual_path = root / "actual.json"
            changelog = root / "CHANGELOG.md"

            baseline = _sample_manifest()
            updated = copy.deepcopy(baseline)
            _set_entry(updated, "Contents/MacOS/beamer-audio", identifier="uk.co.kalkman.beamer.audio")

            manifest_path.write_text(json.dumps(baseline), encoding="utf-8")
            actual_path.write_text(json.dumps(updated), encoding="utf-8")

            # Missing CHANGELOG.md -> refused, manifest untouched.
            missing = self._run_cli(
                "--update-manifest", str(manifest_path),
                "--changelog", str(changelog),
                "--version", "1.6.4",
                "--actual-manifest", str(actual_path),
            )
            self.assertNotEqual(missing.returncode, 0)
            self.assertEqual(json.loads(manifest_path.read_text()), baseline)

            # CHANGELOG.md without a re-prompt notice in the matching version section -> refused.
            changelog.write_text(
                "## 1.6.4\n- Minor bug fixes.\n\n## 1.6.3\n- Users will be re-prompted for Microphone.\n",
                encoding="utf-8",
            )
            no_notice = self._run_cli(
                "--update-manifest", str(manifest_path),
                "--changelog", str(changelog),
                "--version", "1.6.4",
                "--actual-manifest", str(actual_path),
            )
            self.assertNotEqual(no_notice.returncode, 0)
            self.assertIn("re-prompted", no_notice.stderr)
            self.assertEqual(json.loads(manifest_path.read_text()), baseline)

            # CHANGELOG.md with a re-prompt notice in 1.6.4 -> allowed and updates manifest.
            changelog.write_text(
                "## 1.6.4\n- macOS signing change: users will be re-prompted for permissions once.\n",
                encoding="utf-8",
            )
            allowed = self._run_cli(
                "--update-manifest", str(manifest_path),
                "--changelog", str(changelog),
                "--version", "1.6.4",
                "--actual-manifest", str(actual_path),
            )
            self.assertEqual(allowed.returncode, 0, allowed.stderr)
            self.assertEqual(json.loads(manifest_path.read_text()), updated)


@unittest.skipUnless(sys.platform == "darwin", "requires macOS shell tools")
class ReleasePathGateWiringTests(unittest.TestCase):
    def test_release_dmg_and_probe_scripts_wire_manifest_check_and_update(self):
        release_dmg = (ROOT / "mac_app" / "release_dmg.sh").read_text(encoding="utf-8")
        probe_signed = (ROOT / "tools" / "mac_probe_signed.sh").read_text(encoding="utf-8")
        build_dmg = (ROOT / "mac_app" / "build_dmg.sh").read_text(encoding="utf-8")

        for text in (release_dmg, probe_signed, build_dmg):
            self.assertIn("mac_identity_manifest.py", text)
            self.assertIn("--check", text)
            self.assertIn("--update-manifest", text)

        # Signature verification must precede --update-manifest in release_dmg.sh.
        self.assertLess(
            release_dmg.index('check_app_signature "$APP"'),
            release_dmg.index('"$MANIFEST_TOOL" --update-manifest'),
        )

    def test_release_dmg_refuses_to_update_manifest_for_unsigned_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "Beamer.app"
            (app / "Contents/MacOS").mkdir(parents=True)
            (app / "Contents/Info.plist").write_text("<plist/>", encoding="utf-8")
            manifest = root / "identity-manifest.json"
            original = json.dumps(_sample_manifest())
            manifest.write_text(original, encoding="utf-8")
            changelog = root / "CHANGELOG.md"
            changelog.write_text("## 1.6.4\n- Users will be re-prompted.\n", encoding="utf-8")
            fake_python = root / "fake-dmgbuild-python"
            fake_python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_python.chmod(0o755)
            env = dict(
                os.environ,
                BEAMER_DMG_PYTHON=str(fake_python),
                BEAMER_IDENTITY_MANIFEST=str(manifest),
                BEAMER_CHANGELOG=str(changelog),
            )
            result = subprocess.run(
                [
                    "/bin/bash",
                    str(ROOT / "mac_app" / "release_dmg.sh"),
                    "--update-manifest",
                    str(app),
                    str(root / "Beamer-test.dmg"),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(manifest.read_text(encoding="utf-8"), original)

    def test_mac_probe_signed_refuses_manifest_mismatch_with_real_12817_app(self):
        if not RELEASE_12817_ZIP.is_file():
            self.skipTest(f"missing signed 12817 archive: {RELEASE_12817_ZIP}")
        with tempfile.TemporaryDirectory() as tmp:
            unzipped = Path(tmp) / "12817"
            subprocess.run(
                ["/usr/bin/ditto", "-x", "-k", str(RELEASE_12817_ZIP), str(unzipped)],
                check=True,
            )
            result = subprocess.run(
                [
                    "/bin/bash",
                    str(ROOT / "tools" / "mac_probe_signed.sh"),
                    str(unzipped / "Beamer.app"),
                    "--manifest",
                    str(COMMITTED_MANIFEST),
                    "--arch",
                    "arm64",
                    "--link-seconds",
                    "1",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Contents/MacOS/beamer-audio", result.stderr)
            self.assertIn("CHANGED Identifier", result.stderr)


@unittest.skipUnless(sys.platform == "darwin", "requires macOS codesign and ditto")
class SignedArchiveIntegrationTests(unittest.TestCase):
    def test_committed_manifest_matches_163_rc3_12841_and_flags_162_12817_audio_helper(self):
        if not RC3_12841_ZIP.is_file() or not RELEASE_12817_ZIP.is_file():
            self.skipTest("signed 12841/12817 archives are not present on this host")

        self.assertTrue(COMMITTED_MANIFEST.is_file(), COMMITTED_MANIFEST)
        committed = json.loads(COMMITTED_MANIFEST.read_text(encoding="utf-8"))
        paths = [entry["path"] for entry in committed["entries"]]
        self.assertEqual(paths, sorted(paths))
        self.assertGreater(len(paths), 50)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dir_12841 = root / "12841"
            dir_12817 = root / "12817"
            subprocess.run(
                ["/usr/bin/ditto", "-x", "-k", str(RC3_12841_ZIP), str(dir_12841)],
                check=True,
            )
            subprocess.run(
                ["/usr/bin/ditto", "-x", "-k", str(RELEASE_12817_ZIP), str(dir_12817)],
                check=True,
            )

            # 12841 (1.6.3 RC3) must pass against the committed baseline.
            pass_run = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(MANIFEST_SCRIPT),
                    "--check",
                    str(COMMITTED_MANIFEST),
                    str(dir_12841 / "Beamer.app"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pass_run.returncode, 0, pass_run.stderr)
            self.assertIn("OK", pass_run.stdout)

            # 12817 (1.6.2) must fail and flag ONLY Contents/MacOS/beamer-audio.
            fail_run = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(MANIFEST_SCRIPT),
                    "--check",
                    str(COMMITTED_MANIFEST),
                    str(dir_12817 / "Beamer.app"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(fail_run.returncode, 0)
            self.assertIn("CHANGED Identifier at Contents/MacOS/beamer-audio", fail_run.stderr)
            self.assertIn("CHANGED DR at Contents/MacOS/beamer-audio", fail_run.stderr)
            self.assertIn("2 difference(s)", fail_run.stderr)


if __name__ == "__main__":
    unittest.main()
