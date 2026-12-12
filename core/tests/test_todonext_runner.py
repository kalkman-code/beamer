"""The built-component runner must reject source escapes and real profile reads."""

import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
import unittest


RUNNER = Path(__file__).resolve().parents[2] / "docs/TODONEXT2-02-11-2026/run_module.py"
SPEC = importlib.util.spec_from_file_location("todonext_runner", RUNNER)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


class RunnerIsolationTests(unittest.TestCase):
    def test_qualified_windows_import_executes_packaged_code_and_source_escape_is_rejected(self):
        loader = runner.WindowsImports.__new__(runner.WindowsImports)
        loader.production = {"beam_capture"}
        loader.executable = "/synthetic/Beamer.exe"
        loader.resources = Path("/synthetic/resources")
        loader.loaded = {}
        code = compile("from pathlib import Path\norigin = 'packaged'\nresource_root = str(Path(__spec__.origin).parent)",
                       "beam_capture.py", "exec")
        loader.pyz = SimpleNamespace(toc={"beam_capture": (0, 0, 0)}, extract=lambda name: code)
        loader.archive = SimpleNamespace(toc={})
        module = importlib.util.module_from_spec(loader.find_spec("win_app.beam_capture"))
        loader.exec_module(module)
        self.assertEqual(module.origin, "packaged")
        self.assertEqual(module.resource_root, str(loader.resources))
        loader.validate_modules({"win_app.beam_capture": module})
        with self.assertRaisesRegex(RuntimeError, "escaped"):
            runner.WindowsImports.validate_modules(
                SimpleNamespace(production={"beam_capture"}, loaded={}),
                {"win_app.beam_capture": ModuleType("win_app.beam_capture")})

    def test_real_profile_root_is_refused_before_open_even_after_home_is_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "actual-profile"
            script = (
                "import importlib.util,sys; "
                "s=importlib.util.spec_from_file_location('runner',sys.argv[1]); "
                "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
                "m.protect_real_settings(sys.argv[2]); "
                "open(sys.argv[2]+'/settings.json')"
            )
            result = subprocess.run([sys.executable, "-B", "-c", script, str(RUNNER), str(root)],
                                    capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("RuntimeError: Real Beamer settings access is forbidden", result.stderr)
        self.assertNotIn("FileNotFoundError", result.stderr)

    def test_packaged_fonts_and_schema_are_extracted_without_source_or_path_escape(self):
        files = {"assets/font.ttf": b"synthetic font", "core/design_preset.schema.json": b"{}",
                 "kvm_bridge_win": b"not a resource"}
        archive = SimpleNamespace(toc=files, extract=files.__getitem__)
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "packaged"
            runner.packaged_resources(archive, destination)
            self.assertEqual((destination / "assets/font.ttf").read_bytes(), b"synthetic font")
            self.assertEqual((destination / "core/design_preset.schema.json").read_bytes(), b"{}")
            self.assertFalse((destination / "kvm_bridge_win").exists())
            archive.toc = {"assets/../../outside.json": b"unsafe"}
            with self.assertRaisesRegex(RuntimeError, "escapes"):
                runner.packaged_resources(archive, destination)
            self.assertFalse((Path(directory) / "outside.json").exists())
