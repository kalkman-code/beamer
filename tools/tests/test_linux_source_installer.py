from __future__ import annotations

from contextlib import redirect_stderr
import importlib.util
import io
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[2] / "packaging" / "linux" / "install_source.py"
SPEC = importlib.util.spec_from_file_location("beamer_linux_source_installer", SCRIPT)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class LinuxSourceInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "source"
        self.native = Path(self.temporary.name) / "native"
        self.native.mkdir()
        for name in installer.NATIVE_LIBRARIES:
            (self.native / name).write_bytes(b"synthetic native library")
        self.python = Path(sys.executable)
        self._make_source_tree()

    def _write(self, relative, text="source fixture"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _make_source_tree(self):
        for path in (
            "win_app/kvm_bridge_win.py",
            "win_app/assets/B612Mono-OFL.txt",
            "win_app/assets/ChakraPetch-OFL.txt",
            "win_app/assets/HankenGrotesk-OFL.txt",
            "win_app/assets/LGPL-3.0.txt",
            "win_app/assets/PyInstaller-COPYING.txt",
            "core/__init__.py",
            "core/design_preset.schema.json",
            "core/tests/test_dummy.py",
            "beamerd/__init__.py",
            "beamerd/actions.example.toml",
            "beamerd/beamerd.service",
            "locales/en.po",
            "locales/beamer.pot",
            "locales/GLOSSARY-de.md",
            "flatpak/uk.co.kalkman.beamer.desktop",
            "Beamer.svg",
            "LICENSE",
            "THIRD-PARTY-NOTICES.md",
            "VERSION",
            "packaging/linux/qualify.py",
            "packaging/linux/vendor/segno/LICENSE",
            "packaging/linux/vendor/segno/segno/__init__.py",
        ):
            self._write(path, "Exec=beamer\nEnvironment=PYTHONPATH=/usr/lib/beamer-server\nExecStart=/usr/bin/beamerd\n")

    def test_installs_source_native_runtime_and_licences_under_destdir(self):
        prefix = Path("/opt/beamer")
        destdir = Path(self.temporary.name) / "pkg"
        with patch.object(installer, "ROOT", self.root):
            installed = installer.install(prefix, destdir, self.native, self.python)

        self.assertEqual(installed, destdir / "opt/beamer")
        self.assertTrue((installed / "lib/beamer/win_app/kvm_bridge_win.py").is_file())
        self.assertTrue((installed / "lib/beamer/core/design_preset.schema.json").is_file())
        self.assertFalse((installed / "lib/beamer/core/tests").exists())
        self.assertTrue((installed / "lib/beamer/locales/en.po").is_file())
        self.assertTrue((installed / "lib/beamer/segno/__init__.py").is_file())
        self.assertTrue((installed / "share/doc/beamer/Licences/segno-BSD-3-Clause.txt").is_file())
        self.assertFalse((installed / "lib/beamer/locales/beamer.pot").exists())
        self.assertFalse((installed / "lib/beamer/locales/GLOSSARY-de.md").exists())
        self.assertTrue((installed / "lib/beamer/win_app/libheadless-viewer.so").is_file())
        self.assertTrue((installed / "lib/beamer/win_app/phone-video-gst.so").is_file())
        self.assertTrue((installed / "lib/beamerd/beamerd/__init__.py").is_file())
        self.assertFalse((installed / "lib/beamerd/core/tests").exists())
        self.assertTrue((installed / "lib/systemd/system/beamerd.service").is_file())
        self.assertTrue((installed / "share/icons/hicolor/scalable/apps/uk.co.kalkman.beamer.svg").is_file())
        self.assertTrue((installed / "share/doc/beamer/Licences/B612Mono-OFL.txt").is_file())
        self.assertTrue((installed / "share/doc/beamer/THIRD-PARTY-NOTICES.md").is_file())

    def test_launchers_preserve_arguments_and_render_prefix_paths(self):
        prefix = Path("/opt/beamer")
        with patch.object(installer, "ROOT", self.root):
            installed = installer.install(prefix, Path(self.temporary.name) / "pkg", self.native, self.python)
        launcher = (installed / "bin/beamer").read_text(encoding="utf-8")
        self.assertIn('"$@"', launcher)
        self.assertIn("/opt/beamer/lib/beamer/win_app/kvm_bridge_win.py", launcher)
        desktop = (installed / "share/applications/uk.co.kalkman.beamer.desktop").read_text(encoding="utf-8")
        self.assertIn("Exec=/opt/beamer/bin/beamer", desktop)
        service = (installed / "lib/systemd/system/beamerd.service").read_text(encoding="utf-8")
        self.assertIn("/opt/beamer/lib/beamerd", service)
        self.assertIn("/opt/beamer/bin/beamerd", service)

    def test_refuses_missing_native_library_before_installing(self):
        (self.native / installer.NATIVE_LIBRARIES[0]).unlink()
        prefix = Path(self.temporary.name) / "install"
        with patch.object(installer, "ROOT", self.root):
            with self.assertRaisesRegex(ValueError, "libheadless-viewer.so"):
                installer.install(prefix, None, self.native, self.python)
        self.assertFalse(prefix.exists())

    def test_parent_traversal_and_destination_symlinks_are_refused_before_writes(self):
        outside = Path(self.temporary.name) / "outside"
        outside.mkdir()
        stage = Path(self.temporary.name) / "stage"
        stage.mkdir()
        (stage / "opt").symlink_to(outside)
        with patch.object(installer, "ROOT", self.root):
            for prefix in (Path("/../../outside"), Path("/opt/beamer")):
                with self.assertRaises(ValueError):
                    installer.install(prefix, stage, self.native, self.python)
        self.assertEqual(list(outside.iterdir()), [])

    def test_private_hook_is_installed_only_with_explicit_qualification(self):
        with patch.object(installer, "ROOT", self.root):
            plain = installer.install(Path("/opt/plain"), Path(self.temporary.name) / "plain", self.native, self.python)
            private = installer.install(Path("/opt/private"), Path(self.temporary.name) / "private",
                                        self.native, self.python, private_test=True)
        self.assertFalse((plain / "lib/beamer/package-qualification.py").exists())
        self.assertTrue((private / "lib/beamer/package-qualification.py").exists())
        self.assertIn("beamer_private_hook", (private / "bin/beamer").read_text())
        self.assertIn('"$@"', (private / "bin/beamer").read_text())

    def test_destination_file_symlinks_are_refused_before_any_install_writes(self):
        outside = Path(self.temporary.name) / "outside.txt"
        outside.write_text("untouched")
        for number, relative in enumerate(("bin/beamer", "bin/beamerd",
                "share/applications/uk.co.kalkman.beamer.desktop", "lib/systemd/system/beamerd.service")):
            stage = Path(self.temporary.name) / f"file-symlink-{number}"
            destination = stage / "opt/beamer" / relative
            destination.parent.mkdir(parents=True)
            destination.symlink_to(outside)
            with patch.object(installer, "ROOT", self.root):
                with self.assertRaisesRegex(ValueError, "symlinks"):
                    installer.install(Path("/opt/beamer"), stage, self.native, self.python)
            self.assertEqual(outside.read_text(), "untouched")
            self.assertFalse((stage / "opt/beamer/lib/beamer").exists())

    def test_ordinary_source_cli_obeys_the_disabled_release_gate(self):
        target = Path(self.temporary.name) / "disabled-cli"
        packages = installer._load_packages()
        actual = packages._feature_enabled
        stderr = io.StringIO()
        with patch.object(installer, "ROOT", self.root), \
                patch.object(installer, "_load_packages", return_value=packages), \
                patch.object(packages, "_feature_enabled",
                             side_effect=lambda name: False if name == "NATIVE_LINUX_PACKAGES_ENABLED" else actual(name)), \
                redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as exited:
                installer.main(["--prefix", str(target), "--native-dir", str(self.native),
                                "--python", str(self.python)])
        self.assertNotEqual(exited.exception.code, 0)
        self.assertIn("Native Linux package creation is disabled", stderr.getvalue())
        self.assertFalse(target.exists())

    def test_ordinary_source_cli_installs_when_release_flag_is_enabled(self):
        destdir = Path(self.temporary.name) / "enabled-cli"
        packages = installer._load_packages()
        actual = packages._feature_enabled
        with patch.object(installer, "ROOT", self.root), \
                patch.object(installer, "_load_packages", return_value=packages), \
                patch.object(packages, "_feature_enabled",
                             side_effect=lambda name: True if name == "NATIVE_LINUX_PACKAGES_ENABLED" else actual(name)):
            code = installer.main(["--prefix", "/usr", "--destdir", str(destdir),
                                   "--native-dir", str(self.native), "--python", str(self.python)])
        self.assertEqual(code, 0)
        installed = destdir / "usr"
        self.assertTrue((installed / "bin/beamer").is_file())
        self.assertTrue((installed / "bin/beamerd").is_file())
        self.assertFalse((installed / "lib/beamer/package-qualification.py").exists())
        self.assertNotIn("beamer_private_hook", (installed / "bin/beamer").read_text(encoding="utf-8"))

    def test_cli_subprocess_matches_live_release_flag_and_supports_private_test(self):
        private_destdir = Path(self.temporary.name) / "private-subprocess"
        private_run = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--prefix", "/usr", "--destdir", str(private_destdir),
             "--native-dir", str(self.native), "--python", str(self.python), "--private-test"],
            capture_output=True, text=True,
        )
        self.assertEqual(private_run.returncode, 0, private_run.stderr)
        self.assertTrue((private_destdir / "usr/bin/beamer").is_file())
        self.assertTrue((private_destdir / "usr/bin/beamerd").is_file())
        self.assertTrue((private_destdir / "usr/lib/beamer/package-qualification.py").is_file())
        self.assertFalse((private_destdir / "usr/lib/beamer/core/tests").exists())

        packages = installer._load_packages()
        ordinary_destdir = Path(self.temporary.name) / "ordinary-subprocess"
        ordinary_run = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--prefix", "/usr", "--destdir", str(ordinary_destdir),
             "--native-dir", str(self.native), "--python", str(self.python)],
            capture_output=True, text=True,
        )
        if packages._feature_enabled("NATIVE_LINUX_PACKAGES_ENABLED"):
            self.assertEqual(ordinary_run.returncode, 0, ordinary_run.stderr)
            self.assertTrue((ordinary_destdir / "usr/bin/beamer").is_file())
            self.assertFalse((ordinary_destdir / "usr/lib/beamer/package-qualification.py").exists())
        else:
            self.assertNotEqual(ordinary_run.returncode, 0)
            self.assertIn("Native Linux package creation is disabled", ordinary_run.stderr)
            self.assertFalse(ordinary_destdir.exists())


if __name__ == "__main__":
    unittest.main()
