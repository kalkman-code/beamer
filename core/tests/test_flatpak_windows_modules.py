import ast
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

from tools.dependency_licences import root_names
from packaging.requirements import Requirement


ROOT = Path(__file__).resolve().parents[2]
WINDOWS_ONLY = {
    "drop_helper_ipc.py", "drop_helper_main.py", "shell_send_windows.py",
    "secure_desktop_win.py", "secure_service_host.py", "secure_store_acl.py", "secure_worker.py",
    "secure_approval_win.py", "secure_service_keys.py",
    "file_drag_win.py",
}


class FlatpakWindowsModulesTest(unittest.TestCase):
    def test_flatpak_installs_source_receipt_and_logging_finds_installed_receipt(self):
        manifest = json.loads((ROOT / "uk.co.kalkman.beamer.json").read_text(encoding="utf-8"))
        beamer = next(module for module in manifest["modules"] if module["name"] == "beamer")
        self.assertIn({"type": "file", "path": "SOURCE_SHA.json"}, beamer["sources"])
        self.assertIn("install -Dm644 SOURCE_SHA.json /app/share/beamer/SOURCE_SHA.json",
                      beamer["build-commands"])

        source = (ROOT / "win_app/kvm_bridge_win.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        helper = next(node for node in tree.body
                      if isinstance(node, ast.FunctionDef) and node.name == "_source_receipt")
        namespace = {"Path": Path, "json": json, "sys": type("Runtime", (), {})()}
        with tempfile.TemporaryDirectory() as folder:
            installed_app = Path(folder) / "share" / "beamer"
            code_dir = installed_app / "win_app"
            code_dir.mkdir(parents=True)
            (installed_app / "SOURCE_SHA.json").write_text(
                '{"source_sha":"0123456789abcdef0123456789abcdef01234567","build_count":1234}',
                encoding="utf-8")
            namespace["__file__"] = str(code_dir / "kvm_bridge_win.py")
            exec(compile(ast.Module(body=[helper], type_ignores=[]), "kvm_bridge_win.py", "exec"), namespace)
            self.assertEqual(namespace["_source_receipt"](), {
                "source_sha": "0123456789abcdef0123456789abcdef01234567", "build_count": 1234})
            meipass = Path(folder) / "_MEIPASS"
            meipass.mkdir()
            (meipass / "SOURCE_SHA.json").write_text(
                '{"source_sha":"fedcba9876543210fedcba9876543210fedcba98","build_count":4321}',
                encoding="utf-8")
            namespace["sys"]._MEIPASS = str(meipass)
            self.assertEqual(namespace["_source_receipt"](), {
                "source_sha": "fedcba9876543210fedcba9876543210fedcba98", "build_count": 4321})

    def test_appstream_release_uses_the_packaged_version(self):
        manifest = json.loads((ROOT / "uk.co.kalkman.beamer.json").read_text(encoding="utf-8"))
        beamer = next(module for module in manifest["modules"] if module["name"] == "beamer")
        command = next(command for command in beamer["build-commands"]
                       if command.startswith("python3 tools/flatpak_metadata.py "))
        arguments = shlex.split(command)
        self.assertEqual(arguments[:2], ["python3", "tools/flatpak_metadata.py"])
        for version in ("1.6.0-beta.9", "1.6.0-beta.10", "1.6.0"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "flatpak").mkdir()
                (root / "tools").mkdir()
                shutil.copyfile(ROOT / "tools/flatpak_metadata.py", root / "tools/flatpak_metadata.py")
                shutil.copyfile(ROOT / "flatpak/uk.co.kalkman.beamer.metainfo.xml",
                                root / "flatpak/uk.co.kalkman.beamer.metainfo.xml")
                (root / "VERSION").write_bytes((version + "\r\n").encode("ascii"))
                subprocess.run([sys.executable, *arguments[1:]], cwd=root, check=True,
                               capture_output=True, text=True,
                               env=dict(os.environ, SOURCE_DATE_EPOCH="1793491200"))
                release = ET.parse(root / "metainfo.xml").find("releases/release")
                self.assertEqual(version.replace("-", "~", 1), release.get("version"))
                self.assertEqual(release.get("date"), "2026-11-01")

    def test_linux_runtime_inventory_excludes_test_only_jsonschema(self):
        for file in ("win_app/requirements-linux.txt", "flatpak/requirements.txt"):
            self.assertNotIn("jsonschema", {Requirement(root).name for root in root_names(ROOT / file)})
        self.assertIn("jsonschema", {Requirement(root).name for root in root_names(ROOT / "core/tests/requirements.txt")})

    def test_flatpak_does_not_ship_windows_only_modules(self):
        manifest = json.loads((ROOT / "uk.co.kalkman.beamer.json").read_text(encoding="utf-8"))
        source = next(item for module in manifest["modules"] if module["name"] == "beamer"
                      for item in module["sources"] if item.get("path") == "win_app")
        shipped = {path.name for path in (ROOT / "win_app").glob("*.py")}
        excluded = set(source.get("skip", ()))
        self.assertEqual(set(), WINDOWS_ONLY & (shipped - excluded))

    def test_flatpak_builds_each_module_once(self):
        manifest = json.loads((ROOT / "uk.co.kalkman.beamer.json").read_text(encoding="utf-8"))
        names = [module["name"] for module in manifest["modules"]]
        self.assertEqual([], sorted({name for name in names if names.count(name) > 1}))

    def test_libei_installs_in_flatpak_runtime_library_path(self):
        manifest = json.loads((ROOT / "uk.co.kalkman.beamer.json").read_text(encoding="utf-8"))
        libei = next(module for module in manifest["modules"] if module["name"] == "libei")
        self.assertIn("--libdir=lib", libei["config-opts"],
                      "Flatpak loads /app/lib; Meson's host default can select /app/lib64")


if __name__ == "__main__":
    unittest.main()
