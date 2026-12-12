import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HARNESS = Path(__file__).with_name("build_signing_contract.ps1")


class BuildSigningContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.powershell = shutil.which("pwsh") or shutil.which("powershell")
        if not cls.powershell:
            raise unittest.SkipTest("PowerShell is required for the signing contract tests")

    def run_contract(self, scenario):
        result = subprocess.run(
            [self.powershell, "-NoProfile", "-NonInteractive", "-File", str(HARNESS),
             str(ROOT / "build_signing.ps1"), scenario],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stable_build_rejects_missing_certificate(self):
        self.run_contract("stable-missing-certificate")

    def test_stable_build_rejects_certificate_without_private_key(self):
        self.run_contract("stable-public-only-certificate")

    def test_stable_build_rejects_missing_sign_tool(self):
        self.run_contract("stable-missing-tool")

    def test_stable_build_rejects_signing_failure(self):
        self.run_contract("stable-signing-failure")

    def test_stable_build_rejects_signature_verification_failure(self):
        self.run_contract("stable-verification-failure")

    def test_stable_build_signs_and_verifies_artifact(self):
        self.run_contract("stable-success")

    def test_private_beta_can_be_explicitly_unsigned(self):
        self.run_contract("private-unsigned")

    def test_stable_build_cannot_select_unsigned_mode(self):
        self.run_contract("stable-unsigned-rejected")

    def test_stable_version_can_be_explicitly_unsigned_for_a_private_test(self):
        self.run_contract("stable-private-test")

    def test_private_test_requires_explicit_unsigned_mode(self):
        self.run_contract("private-test-requires-unsigned")

    def test_private_test_cannot_create_a_release_installer(self):
        result = subprocess.run(
            [self.powershell, "-NoProfile", "-NonInteractive", "-File",
             str(ROOT / "build_win_app.ps1"), "-PrivateTest", "-Unsigned", "-Release"],
            capture_output=True, text=True, timeout=20,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Private test mode cannot build a release installer",
                      result.stdout + result.stderr)

    def test_setup_is_verified_not_signed_a_second_time(self):
        self.run_contract("setup-verify-only")
        self.run_contract("setup-wrong-signer")
        script = (ROOT / "build_win_app.ps1").read_text(encoding="utf-8")
        self.assertNotIn("Sign-BeamerArtifact $Setup", script)
        self.assertIn("Assert-BeamerSignedArtifact $Setup", script)

    def test_private_setup_check_refuses_a_signed_file(self):
        self.run_contract("private-setup-stays-unsigned")

    def test_source_receipt_names_the_commit_and_build(self):
        if not shutil.which("git"):
            self.skipTest("git is required")
        self.run_contract("source-receipt")

    def run_build(self, *arguments):
        return subprocess.run(
            [self.powershell, "-NoProfile", "-NonInteractive", "-File", str(ROOT / "build_win_app.ps1"), *arguments],
            capture_output=True, text=True, timeout=20,
        )

    def test_private_setup_requires_private_unsigned_mode(self):
        result = self.run_build("-PrivateSetup", "-CoreFlow")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("-PrivateSetup builds only an unsigned private Setup", result.stdout + result.stderr)

    def test_qualify_takes_no_other_mode(self):
        result = self.run_build("-Qualify", "out", "-Release")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("-Qualify runs the full unsigned module loop on its own", result.stdout + result.stderr)

    def test_both_windows_builds_bundle_a_source_receipt(self):
        for name in ("build_win_app.ps1", "build_portable.ps1"):
            script = (ROOT / name).read_text(encoding="utf-8")
            build_number = script.index("Set-BeamerBuildNumber $ProjectDir")
            self.assertGreater(script.index("Write-BeamerSourceReceipt", build_number), build_number, name)
            self.assertLess(script.index("Write-BeamerSourceReceipt"), script.index("PyInstaller --clean"), name)

    def test_portable_builds_its_own_audio_helper_and_private_mode(self):
        script = (ROOT / "build_portable.ps1").read_text(encoding="utf-8")
        self.assertIn("[switch]$PrivateTest", script)
        self.assertIn("-PrivateTest:$PrivateTest", script)
        self.assertIn("build_windows_audio.cmd", script)
        self.assertIn("BEAMER_AUDIO_WINDOWS_HELPER = $AudioHelper", script)
        self.assertLess(script.index("BEAMER_AUDIO_WINDOWS_HELPER = $AudioHelper"), script.index("PyInstaller --clean"))
        self.assertIn("tools\\portable_notices.py", script)

    def test_private_setup_is_named_private_and_never_signed(self):
        iss = (ROOT / "Beamer-Setup.iss").read_text(encoding="utf-8")
        start = iss.index("#ifdef PrivateTest")
        private = iss[start:iss.index("#else", start)]
        self.assertIn("#error A private test Setup is never signed.", private)
        self.assertIn('#define OutputSuffix "-private"', private)
        self.assertIn("OutputBaseFilename=Beamer-Setup-{#AppVersion}{#OutputSuffix}", iss)


if __name__ == "__main__":
    unittest.main()
