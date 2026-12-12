import importlib.util
import marshal
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location(
    "macos_bundle", Path(__file__).resolve().parents[2] / "mac_app" / "dmg" / "bundle_tools.py")
macos_bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(macos_bundle)


class SignatureFormatTests(unittest.TestCase):
    def test_new_codesign_is_asked_for_xml(self):
        data = plistlib.dumps({"com.apple.security.cs.disable-library-validation": True})
        with patch.object(macos_bundle.subprocess, "run", return_value=SimpleResult(data)) as run:
            self.assertTrue(macos_bundle.signature_disables_library_validation("python"))
        self.assertEqual(run.call_args.args[0],
                         ["codesign", "-d", "--entitlements", "-", "--xml", "python"])

    def test_catalina_retries_without_the_new_xml_option(self):
        data = plistlib.dumps({"com.apple.security.cs.disable-library-validation": True})
        with patch.object(macos_bundle.subprocess, "run", side_effect=[
                subprocess.CalledProcessError(2, "codesign"), SimpleResult(data)]) as run:
            self.assertTrue(macos_bundle.signature_disables_library_validation("python"))
        self.assertEqual(run.call_args.args[0], ["codesign", "-d", "--entitlements", "-", "python"])

    def test_no_valid_signature_never_allows_execution(self):
        with patch.object(macos_bundle.subprocess, "run", side_effect=OSError("missing")):
            self.assertFalse(macos_bundle.signature_disables_library_validation("python"))
        with patch.object(macos_bundle.subprocess, "run", return_value=SimpleResult(b"[Dict]")):
            self.assertFalse(macos_bundle.signature_disables_library_validation("python"))


def SimpleResult(data):
    return subprocess.CompletedProcess("codesign", 0, stdout=data)


LEGACY = """Load command 1
      cmd LC_VERSION_MIN_MACOSX
  cmdsize 16
  version 10.15
      sdk 15.0
"""
MODERN = """Load command 2
      cmd LC_BUILD_VERSION
  cmdsize 32
 platform 1
    minos 11.0
      sdk 27.0
   ntools 1
"""


class NativeTargetsTests(unittest.TestCase):
    def test_reads_old_and_new_load_commands_and_ignores_sdk(self):
        self.assertEqual(macos_bundle.minimum_macos(LEGACY), (10, 15, 0))
        self.assertEqual(macos_bundle.minimum_macos(MODERN), (11, 0, 0))
        self.assertEqual(macos_bundle.minimum_macos(MODERN.replace("platform 1", "platform MACOS")), (11, 0, 0))

    def test_does_not_guess_on_missing_or_non_macos_target(self):
        for output in ("", "cmd LC_UUID\n", MODERN.replace("platform 1", "platform 2")):
            with self.subTest(output=output), self.assertRaises(ValueError):
                macos_bundle.minimum_macos(output)

    def test_uses_highest_target_when_multiple_are_present(self):
        self.assertEqual(macos_bundle.minimum_macos(LEGACY + MODERN), (11, 0, 0))

    def test_audits_each_architecture_and_reports_exact_offender(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory)
            binary = app / "Contents" / "Frameworks" / "Python"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"\xca\xfe\xba\xbe" + b"\0" * 12)
            outputs = ["x86_64 arm64", LEGACY.replace("10.15", "13.0"), MODERN]
            with patch.object(macos_bundle, "command_output", side_effect=outputs) as command:
                count, errors = macos_bundle.audit_bundle(app)
            self.assertEqual(count, 1)
            self.assertEqual(len(errors), 1)
            self.assertIn("Contents/Frameworks/Python", errors[0])
            self.assertIn("x86_64 needs macOS 13.0.0", errors[0])
            self.assertIn("10.15.0", errors[0])
            self.assertEqual(command.call_args_list[1].args[0][:4], ["otool", "-arch", "x86_64", "-l"])
            self.assertEqual(command.call_args_list[2].args[0][:4], ["otool", "-arch", "arm64", "-l"])

    def test_rejects_single_architecture_and_unreadable_load_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory)
            (app / "native.so").write_bytes(b"\xcf\xfa\xed\xfe")
            with patch.object(macos_bundle, "command_output", side_effect=["arm64", ""]):
                _, errors = macos_bundle.audit_bundle(app)
            self.assertTrue(any("missing x86_64" in error for error in errors))
            self.assertTrue(any("deployment target" in error for error in errors))

    def test_accepts_universal2_with_different_floors(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory)
            (app / "native.so").write_bytes(b"\xca\xfe\xba\xbe")
            with patch.object(macos_bundle, "command_output", side_effect=["arm64 x86_64", MODERN, LEGACY]):
                self.assertEqual(macos_bundle.audit_bundle(app), (1, []))

    def test_bundle_minimum_can_match_enabled_headless_native_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory)
            contents = app / "Contents"
            contents.mkdir()
            (contents / "Info.plist").write_bytes(plistlib.dumps({
                "LSMinimumSystemVersion": "13.0",
                "LSMinimumSystemVersionByArchitecture": {"x86_64": "13.0", "arm64": "13.0"},
            }))
            (app / "native.so").write_bytes(b"\xca\xfe\xba\xbe")
            outputs = ["arm64 x86_64", LEGACY.replace("10.15", "13.0"),
                       MODERN.replace("11.0", "13.0")]
            with patch.object(macos_bundle, "command_output", side_effect=outputs):
                self.assertEqual(macos_bundle.audit_bundle(app), (1, []))

    def test_rejects_a_bundle_without_native_code(self):
        with tempfile.TemporaryDirectory() as directory:
            count, errors = macos_bundle.audit_bundle(Path(directory))
            self.assertEqual(count, 0)
            self.assertTrue(errors)

    def test_native_code_in_zip_cannot_bypass_audit_or_signing(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory)
            with zipfile.ZipFile(app / "python.zip", "w") as archive:
                archive.writestr("hidden.so", b"\xcf\xfa\xed\xfe")
            _, errors = macos_bundle.audit_bundle(app)
            self.assertTrue(any("python.zip:hidden.so" in error for error in errors))

    def test_external_symlink_cannot_bypass_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / "Beamer.app"
            app.mkdir()
            (root / "Python").write_bytes(b"\xcf\xfa\xed\xfe")
            (app / "Python").symlink_to(root / "Python")
            _, errors = macos_bundle.audit_bundle(app)
            self.assertTrue(any("symlink escapes the bundle" in error for error in errors))


class BytecodeTests(unittest.TestCase):
    def test_nested_bytecode_names_stay_relative_including_nested_functions(self):
        with tempfile.TemporaryDirectory() as directory:
            resources = Path(directory) / "Beamer.app" / "Contents" / "Resources"
            source = resources / "lib" / "python3.13" / "package" / "nested.py"
            source.parent.mkdir(parents=True)
            source.write_text("def example():\n    return 4\n")
            self.assertTrue(macos_bundle.compile_relative_bytecode(resources))
            cached = Path(importlib.util.cache_from_source(str(source)))
            code = marshal.loads(cached.read_bytes()[16:])
            filename = code.co_filename.replace("\\", "/")
            self.assertEqual(filename, "lib/python3.13/package/nested.py")
            self.assertEqual(code.co_consts[0].co_filename.replace("\\", "/"), filename)
            self.assertNotIn(directory.encode(), cached.read_bytes())


class EntitlementsTests(unittest.TestCase):
    def test_old_codesign_blob_and_xml_are_accepted_only_for_true(self):
        key = "com.apple.security.cs.disable-library-validation"
        for prefix in (b"", b"\xfa\xde\x71\x71\0\0\0\x80"):
            for enabled in (True, False, "true", 1):
                data = prefix + plistlib.dumps({key: enabled})
                self.assertIs(macos_bundle.library_validation_disabled(data), enabled is True)

    def test_malformed_empty_and_unrelated_output_fail_closed(self):
        for data in (b"", b"codesign failed", b"<plist>broken</plist>", b"<plist><dict></plist>", plistlib.dumps({})):
            self.assertFalse(macos_bundle.library_validation_disabled(data))


if __name__ == "__main__":
    unittest.main()
