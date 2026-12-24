import tempfile
import os
import unittest
from pathlib import Path
import importlib.util
import subprocess
import tarfile
from unittest import mock

MODULE_PATH = Path(__file__).resolve().parents[2] / "packaging" / "linux" / "packages.py"
SPEC = importlib.util.spec_from_file_location("beamer_linux_packages", MODULE_PATH)
packages = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(packages)


class LinuxPackageTests(unittest.TestCase):
    def test_private_qualification_is_scoped_when_release_flag_is_disabled(self):
        actual = packages._feature_enabled
        with mock.patch.object(packages, "_feature_enabled",
                               side_effect=lambda name: False if name == "NATIVE_LINUX_PACKAGES_ENABLED"
                               else actual(name)):
            self.assertFalse(packages._feature_enabled("NATIVE_LINUX_PACKAGES_ENABLED"))
            with self.assertRaises(RuntimeError):
                packages._require_enabled()
            with self.assertRaisesRegex(ValueError, "fixture failure"):
                with packages.private_test_build():
                    packages._require_enabled()
                    with packages.private_test_build():
                        packages._require_enabled()
                    self.assertTrue(packages.private_test_enabled())
                    raise ValueError("fixture failure")
            self.assertFalse(packages.private_test_enabled())
            with self.assertRaises(RuntimeError):
                packages._require_enabled()

    def test_enabled_release_flag_permits_ordinary_packaging_without_private_test(self):
        self.assertFalse(packages.private_test_enabled())
        self._enabled_call(packages._require_enabled)
        self.assertFalse(packages.private_test_enabled())

    @staticmethod
    def _write_fake_elf(path, arch):
        path.parent.mkdir(parents=True, exist_ok=True)
        machine = {"x86_64": 62, "aarch64": 183}[arch]
        header = bytearray(64)
        header[:7] = b"\x7fELF\x02\x01\x01"
        header[18:20] = machine.to_bytes(2, "little")
        path.write_bytes(header)

    def _frozen_tree(self, root, arch="x86_64", include_links=False):
        frozen = root / "frozen"
        frozen.mkdir()
        executable = frozen / "Beamer"
        executable.write_bytes(b"frozen executable")
        executable.chmod(0o751)
        internal = frozen / "_internal"
        for filename in ("libopus.so.0", "libheadless-viewer.so"):
            self._write_fake_elf(internal / filename, arch)
        if include_links:
            (frozen / "libbeamer-link.so").symlink_to("Beamer")
        return frozen

    def _native_assets(self, root, arch="x86_64"):
        assets = {}
        for key, filename in (("opus_library", "libopus.so.0"),
                              ("headless_viewer", "libheadless-viewer.so")):
            path = root / "native-inputs" / filename
            self._write_fake_elf(path, arch)
            assets[key] = path
        return assets

    @staticmethod
    def _enabled_call(function, *args, **kwargs):
        actual = packages._feature_enabled
        with mock.patch.object(packages, "_feature_enabled",
                               side_effect=lambda name: True if name == "NATIVE_LINUX_PACKAGES_ENABLED"
                               else actual(name)):
            return function(*args, **kwargs)

    def test_disabled_flag_blocks_without_creating_files_or_running_commands(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "new-output"
            calls = []
            actual = packages._feature_enabled
            with mock.patch.object(packages, "_feature_enabled",
                                   side_effect=lambda name: False if name == "NATIVE_LINUX_PACKAGES_ENABLED"
                                   else actual(name)):
                with self.assertRaisesRegex(RuntimeError, "disabled"):
                    packages.create_job_output(output)
                self.assertFalse(output.exists())
                with self.assertRaisesRegex(RuntimeError, "disabled"):
                    packages.native_assets_from_environment({})
                with self.assertRaisesRegex(RuntimeError, "disabled"):
                    packages.stage_package(root / "missing-frozen", root / "missing-output",
                                           "1.6.0", "ubuntu-24.04", "x86_64")
                with self.assertRaisesRegex(RuntimeError, "disabled"):
                    packages.run_packager("rpm", root / "missing-stage", root / "missing.rpm",
                                          runner=lambda *args, **kwargs: calls.append((args, kwargs)))
            self.assertEqual(calls, [])
            self.assertFalse(output.exists())
            self.assertFalse((root / "rpmbuild").exists())

    def test_job_output_must_be_new_and_absolute(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "linux-job"
            self.assertEqual(self._enabled_call(packages.create_job_output, output), output)
            self.assertEqual((output / packages.JOB_MARKER).read_text(encoding="utf-8"),
                             "linux-packages\n")
            with self.assertRaises(ValueError):
                self._enabled_call(packages.create_job_output, output)

    def test_target_metadata_accepts_researched_platforms(self):
        self.assertEqual(packages.target_metadata("ubuntu-24.04", "x86_64"),
                         {"distro": "ubuntu-24.04", "arch": "x86_64"})
        self.assertEqual(packages.target_metadata("fedora-44", "aarch64"),
                         {"distro": "fedora-44", "arch": "aarch64"})

    def test_target_metadata_rejects_unresearched_platforms(self):
        for distro, arch in (("ubuntu-22.04", "x86_64"), ("fedora-44", "i686")):
            with self.subTest(distro=distro, arch=arch), self.assertRaises(ValueError):
                packages.target_metadata(distro, arch)

    @unittest.skipUnless(os.name == 'posix', 'Linux package staging requires POSIX executable modes')
    def test_staging_requires_explicit_empty_job_output_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            frozen = root / "frozen"
            frozen = self._frozen_tree(root)
            output = root / "job-output"
            with self.assertRaises(ValueError):
                self._enabled_call(packages.stage_package, frozen, output, "1.6.0",
                                   "ubuntu-24.04", "x86_64")
            output.mkdir()
            marker = output / packages.JOB_MARKER
            marker.write_text("linux-packages\n", encoding="utf-8")
            assets = {}
            assets.update(self._native_assets(root))
            inventory = root / "dependency-licences.txt"
            inventory.write_text("synthetic dependency licence inventory\n", encoding="utf-8")
            stage = self._enabled_call(packages.stage_package, frozen, output, "1.6.0-beta.14",
                                       "ubuntu-24.04", "x86_64", native_assets=assets,
                                       licence_inventory=inventory)
            self.assertTrue((stage / "usr/lib/beamer/Beamer").is_file())
            self.assertTrue((stage / "usr/lib/beamer/_internal/libheadless-viewer.so").is_file())
            self.assertTrue((stage / "DEBIAN").is_dir())
            self.assertTrue((stage / "usr/bin/beamer").stat().st_mode & 0o111)
            self.assertFalse((stage / "usr/lib/beamer/libheadless-viewer.so").exists())
            control = stage / "DEBIAN/control"
            self.assertTrue(control.is_file())
            self.assertEqual(control.stat().st_mode & 0o777, 0o644)
            for name in ("postinst", "prerm", "postrm"):
                self.assertEqual((stage / "DEBIAN" / name).stat().st_mode & 0o777, 0o755)
            fields = dict(line.split(": ", 1) for line in control.read_text(encoding="utf-8").splitlines()
                          if ": " in line)
            self.assertEqual(fields["Package"], "beamer")
            self.assertEqual(fields["Version"], "1.6.0~beta.14")
            self.assertEqual(fields["Architecture"], "amd64")
            self.assertEqual(fields["Maintainer"], packages.MAINTAINER)
            self.assertEqual(fields["Homepage"], "https://kalkmancode.co.uk/beamer")
            self.assertEqual(fields["Recommends"], "wl-clipboard")
            self.assertIn("python3-nacl", fields["Depends"])
            self.assertIn("python3-cryptography", fields["Depends"])
            self.assertIn("systemd", fields["Depends"])
            self.assertIn("libei1", fields["Depends"])
            self.assertIn("libxcb-cursor0", fields["Depends"])
            self.assertIn("libgstreamer1.0-0", fields["Depends"])
            self.assertIn("libgstreamer-gl1.0-0", fields["Depends"])
            self.assertIn("gstreamer1.0-gl", fields["Depends"])
            self.assertIn("libxkbcommon-x11-0", fields["Depends"])
            self.assertIn("Share one keyboard and mouse", control.read_text(encoding="utf-8"))
            self.assertTrue((stage / "usr/share/applications/uk.co.kalkman.beamer.desktop").is_file())
            self.assertTrue((stage / "usr/share/icons/hicolor/scalable/apps/uk.co.kalkman.beamer.svg").is_file())
            self.assertTrue((stage / "usr/share/beamer/locales").is_dir())
            self.assertTrue((stage / "usr/share/doc/beamer/copyright").is_file())
            self.assertTrue((stage / "usr/share/doc/beamer/dependency-licences.txt").is_file())
            self.assertTrue((stage / "usr/share/doc/beamer/actions.example.toml").is_file())
            self.assertTrue((stage / "usr/lib/beamer-server/beamerd/__main__.py").is_file())
            self.assertTrue((stage / "usr/lib/beamer-server/core/server_actions.py").is_file())
            self.assertFalse((stage / "usr/lib/beamer-server/core/tests").exists())
            self.assertTrue((stage / "usr/lib/systemd/system/beamerd.service").is_file())
            self.assertTrue((stage / "usr/bin/beamerd").stat().st_mode & 0o111)
            service = (stage / "usr/lib/systemd/system/beamerd.service").read_text(encoding="utf-8")
            self.assertIn("DynamicUser=yes", service)
            self.assertIn("ConditionPathExists=/etc/beamerd/actions.toml", service)
            self.assertIn("ExecStart=/usr/bin/beamerd", service)
            launcher = (stage / "usr/bin/beamer").read_text(encoding="utf-8")
            self.assertIn("exec /usr/lib/beamer/Beamer \"$@\"", launcher)
            self.assertIn("/usr/lib/beamer/_internal/libopus.so.0", launcher)

    def run_debian_script(self, name, *arguments, running=True):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls = root / "calls"
            calls.touch()
            for tool in ("systemctl", "deb-systemd-invoke"):
                (root / tool).write_text(f'#!/bin/sh\necho {tool} "$@" >>"{calls}"\nexit 1\n')
                (root / tool).chmod(0o755)
            manager = root / "manager"
            if running:
                manager.mkdir()
            script = packages.DEBIAN_SCRIPTS[name].replace("/run/systemd/system", str(manager))
            subprocess.run(["/bin/sh", "-c", script, name, *arguments], check=True,
                           env={"PATH": f"{root}:/usr/bin:/bin"})
            return calls.read_text().splitlines()

    @unittest.skipUnless(os.name == "posix", "Debian maintainer scripts need a POSIX shell")
    def test_debian_scripts_restart_on_update_and_stop_on_removal(self):
        reload = "systemctl --system daemon-reload"
        restart = "deb-systemd-invoke try-restart beamerd.service"
        self.assertEqual(self.run_debian_script("postinst", "configure", ""), [reload])
        self.assertEqual(self.run_debian_script("postinst", "configure", "1.6.4"), [reload, restart])
        self.assertEqual(self.run_debian_script("prerm", "upgrade", "1.6.5"), [])
        self.assertEqual(self.run_debian_script("prerm", "remove"), ["deb-systemd-invoke stop beamerd.service"])
        self.assertEqual(self.run_debian_script("postrm", "upgrade", "1.6.5"), [])
        self.assertEqual(self.run_debian_script("postrm", "remove"), [reload])
        for name, arguments in (("postinst", ("configure", "1.6.4")), ("prerm", ("remove",)), ("postrm", ("remove",))):
            self.assertEqual(self.run_debian_script(name, *arguments, running=False), [])

    def test_rpm_scripts_use_the_systemd_macros_and_restart_after_a_release_without_them(self):
        spec = packages._rpm_spec("1.6.5", "x86_64", "fedora-44")
        self.assertIn("%post\n%systemd_post beamerd.service\nif [ $1 -gt 1 ]", spec)
        self.assertIn("systemd-update-helper mark-restart-system-units beamerd.service", spec)
        self.assertIn("%preun\n%systemd_preun beamerd.service\n", spec)
        self.assertIn("%postun\n%systemd_postun_with_restart beamerd.service\n", spec)
        self.assertIn("\n%{?systemd_requires}\nBuildRequires: systemd-rpm-macros\n", spec)
        for build in (".github/workflows/linux-packages.yml", "tools/rc_build_linux_packages_container.sh"):
            self.assertIn("systemd-rpm-macros", (packages.ROOT / build).read_text(encoding="utf-8"))

    def test_enabled_native_assets_are_required_from_build_environment(self):
        with self.assertRaisesRegex(ValueError, "opus_library"):
            self._enabled_call(packages.native_assets_from_environment, {})
        with tempfile.TemporaryDirectory() as temporary:
            environment = {}
            for variable, filename in (("BEAMER_LINUX_OPUS_LIBRARY", "libopus.so.0"),
                                       ("BEAMER_LINUX_HEADLESS_VIEWER", "libheadless-viewer.so")):
                path = Path(temporary) / filename
                path.touch()
                environment[variable] = str(path)
            self.assertEqual(set(self._enabled_call(packages.native_assets_from_environment, environment)),
                             {"opus_library", "headless_viewer"})

    @unittest.skipUnless(os.name == 'posix', 'Linux package staging requires POSIX executable modes')
    def test_staging_stamps_the_real_build_number_for_the_launch_log(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            frozen = self._frozen_tree(root)
            output = self._enabled_call(packages.create_job_output, root / "output")
            inventory = root / "dependency-licences.txt"
            inventory.write_text("synthetic dependency licence inventory\n", encoding="utf-8")
            sha = "a" * 40
            stage = self._enabled_call(packages.stage_package, frozen, output, "1.6.0", "fedora-44", "x86_64",
                                       native_assets=self._native_assets(root), licence_inventory=inventory,
                                       source_receipt={"source_sha": sha, "build_count": 11940})
            import json
            receipt = json.loads((stage / "usr/lib/beamer/_internal/SOURCE_SHA.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt, {"source_sha": sha, "build_count": 11940})
            with self.assertRaises(ValueError):
                self._enabled_call(packages.stage_package, frozen, self._enabled_call(
                    packages.create_job_output, root / "output2"), "1.6.0", "fedora-44", "x86_64",
                    native_assets=self._native_assets(root), licence_inventory=inventory,
                    source_receipt={"source_sha": "dev", "build_count": "x"})

    @unittest.skipUnless(os.name == 'posix', 'Linux package staging requires POSIX executable modes')
    def test_staging_fails_closed_when_enabled_native_features_lack_linux_libraries(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            frozen = root / "frozen"
            frozen = self._frozen_tree(root)
            output = root / "output"
            output.mkdir()
            (output / packages.JOB_MARKER).write_text("linux-packages\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "opus_library"):
                self._enabled_call(packages.stage_package, frozen, output, "1.6.0",
                                   "ubuntu-24.04", "x86_64", native_assets={})

    @unittest.skipUnless(os.name == 'posix', 'Linux package staging requires POSIX executable modes')
    def test_staging_rejects_native_elf_for_the_wrong_architecture(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            frozen = self._frozen_tree(root, arch="aarch64")
            output = self._enabled_call(packages.create_job_output, root / "output")
            inventory = root / "dependency-licences.txt"
            inventory.write_text("synthetic dependency licence inventory\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "architecture does not match x86_64"):
                self._enabled_call(packages.stage_package, frozen, output, "1.6.0",
                                   "ubuntu-24.04", "x86_64",
                                   native_assets=self._native_assets(root, arch="aarch64"),
                                   licence_inventory=inventory)

    def test_staging_rejects_output_nested_inside_frozen_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            frozen = Path(temporary) / "frozen"
            frozen.mkdir()
            output = frozen / "job-output"
            output.mkdir()
            (output / packages.JOB_MARKER).write_text("linux-packages\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must not contain one another"):
                self._enabled_call(packages.stage_package, frozen, output, "1.6.0",
                                   "ubuntu-24.04", "x86_64")

    def test_deb_command_uses_fixed_packager_and_explicit_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stage = root / "stage"
            stage.mkdir()
            control_dir = stage / "DEBIAN"
            control_dir.mkdir()
            (control_dir / "control").write_text(
                "Package: beamer\nVersion: 1.6.0\nArchitecture: amd64\n"
                f"Maintainer: {packages.MAINTAINER}\nDepends: libc6\n"
                "Description: Beamer\n", encoding="utf-8")
            (root / packages.JOB_MARKER).write_text("linux-packages\n", encoding="utf-8")
            output = root / "beamer.deb"
            calls = []
            self._enabled_call(packages.run_packager, "deb", stage, output,
                               runner=lambda argv, **kwargs: calls.append((argv, kwargs)))
            self.assertEqual(calls[0][0], ["dpkg-deb", "--root-owner-group", "--build",
                                           str(stage.resolve()), str(output.resolve())])
            with self.assertRaises(ValueError):
                self._enabled_call(packages.run_packager, "sh", stage,
                                   output, runner=lambda *_args, **_kwargs: None)

    @unittest.skipUnless(os.name == 'posix', 'Linux package staging requires POSIX executable modes')
    def test_rpm_recipe_preserves_top_level_layout_symlinks_modes_and_argv(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            frozen = self._frozen_tree(root, include_links=True)
            output_dir = self._enabled_call(packages.create_job_output, root / "output")
            inventory = root / "dependency-licences.txt"
            inventory.write_text("synthetic dependency licence inventory\n", encoding="utf-8")
            stage = self._enabled_call(packages.stage_package, frozen, output_dir, "1.6.0-beta.14",
                                       "fedora-44", "x86_64", native_assets=self._native_assets(root),
                                       licence_inventory=inventory)
            package_file = output_dir / "beamer.rpm"
            captured = []

            def fake_rpmbuild(argv, **kwargs):
                captured.append((argv, kwargs))
                spec_path = Path(argv[-1])
                rpm_dir = spec_path.parents[1] / "RPMS" / "x86_64"
                rpm_dir.mkdir(parents=True)
                (rpm_dir / "beamer-1.6.0-1.x86_64.rpm").write_bytes(b"fake rpm package")

            self.assertEqual(self._enabled_call(packages.run_packager, "rpm", stage, package_file,
                                                runner=fake_rpmbuild), package_file.resolve())
            self.assertEqual(package_file.read_bytes(), b"fake rpm package")
            argv, kwargs = captured[0]
            self.assertEqual(argv[0], "rpmbuild")
            self.assertIn("--define", argv)
            self.assertIn("-bb", argv)
            self.assertEqual(kwargs, {"check": True})
            spec_path = Path(argv[-1])
            spec_text = spec_path.read_text(encoding="utf-8")
            self.assertIn("Version: 1.6.0~beta.14", spec_text)
            self.assertIn("URL: https://kalkmancode.co.uk/beamer", spec_text)
            self.assertIn("Recommends: wl-clipboard", spec_text)
            self.assertIn("Requires: libei", spec_text)
            self.assertIn("Requires: xcb-util-cursor", spec_text)
            self.assertIn("Requires: gstreamer1", spec_text)
            self.assertIn("%global __provides_exclude_from ^/usr/lib/beamer/.*$", spec_text)
            self.assertIn("%global __requires_exclude_from ^/usr/lib/beamer/.*$", spec_text)
            self.assertIn("Requires: libglvnd-opengl", spec_text)
            self.assertIn("/usr/lib/beamer", spec_text)
            self.assertIn("/usr/share/doc/beamer", spec_text)
            archive_path = spec_path.parents[1] / "SOURCES" / "payload.tar"
            with tarfile.open(archive_path) as archive:
                members = {member.name: member for member in archive.getmembers()}
            self.assertNotIn("DEBIAN", members)
            self.assertFalse(any(name.startswith("usr/lib/beamer-server/core/tests") for name in members))
            self.assertIn("usr/bin/beamer", members)
            self.assertIn("usr/lib/beamer/_internal/libheadless-viewer.so", members)
            self.assertEqual(members["usr/lib/beamer/Beamer"].mode, 0o751)
            self.assertTrue(members["usr/lib/beamer/libbeamer-link.so"].issym())

    def test_pyinstaller_spec_roots_at_repository_and_freezes_linux_onedir(self):
        spec_path = packages.ROOT / "packaging" / "linux" / "beamer.spec"
        self.assertEqual(spec_path.parents[2], packages.ROOT)
        source = spec_path.read_text(encoding="utf-8")
        self.assertIn("Path(SPECPATH).resolve().parents[1]", source)
        self.assertIn("exclude_binaries=True", source)
        self.assertIn('name="Beamer"', source)

    def test_arch_pkgbuild_template_declares_dependencies_and_source_install(self):
        pkgbuild = (packages.ROOT / "packaging" / "linux" / "PKGBUILD.in").read_text(encoding="utf-8")
        self.assertIn("pkgname=beamer", pkgbuild)
        self.assertIn("pkgver=@VERSION@", pkgbuild)
        self.assertIn("sha256sums=('@SHA256@')", pkgbuild)
        self.assertIn("arch=('x86_64' 'aarch64')", pkgbuild)
        self.assertIn("license=('GPL-3.0-only')", pkgbuild)
        self.assertIn("url='https://kalkmancode.co.uk/beamer'", pkgbuild)
        for dependency in ("'pyside6'", "'libei'", "'libxcb'", "'xcb-util-cursor'",
                           "'qt6-base'", "'qt6-svg'", "'qt6-wayland'", "'opus'", "'systemd'"):
            self.assertIn(dependency, pkgbuild)
        self.assertNotIn("python-segno", pkgbuild)  # not in Arch's official repositories; vendored instead
        self.assertIn("optdepends=(", pkgbuild)
        self.assertIn("'pipewire:", pkgbuild)
        self.assertIn("'wl-clipboard:", pkgbuild)
        self.assertIn("python packaging/linux/install_source.py", pkgbuild)
        self.assertIn('if [[ ${BEAMER_LINUX_PRIVATE_TEST:-0} == 1 ]]; then', pkgbuild)

    def test_flake_exposes_packages_apps_and_home_manager_module(self):
        flake = (packages.ROOT / "flake.nix").read_text(encoding="utf-8")
        self.assertEqual(flake.count("{"), flake.count("}"))
        self.assertEqual(flake.count("["), flake.count("]"))
        self.assertEqual(flake.count("("), flake.count(")"))
        self.assertIn('systems = [ "x86_64-linux" "aarch64-linux" ];', flake)
        self.assertIn("default = built.app;", flake)
        self.assertIn("beamer = built.app;", flake)
        self.assertIn("linux-native = built.native;", flake)
        self.assertIn("qualification = built.qualification;", flake)
        self.assertIn("apps = forAllSystems", flake)
        self.assertIn("homeManagerModules = {", flake)
        self.assertIn("default = homeManagerModule;", flake)
        self.assertIn("beamer = homeManagerModule;", flake)
        self.assertIn("options.services.beamer = {", flake)
        self.assertIn("startHidden = lib.mkOption", flake)
        self.assertIn("extraArgs = lib.mkOption", flake)
        self.assertIn("systemdTarget = lib.mkOption", flake)
        self.assertIn("systemd.user.services.beamer = {", flake)
        self.assertIn('lib.optional cfg.startHidden "--hidden"', flake)
        self.assertIn("home.packages = [ cfg.package ];", flake)
        self.assertIn("pkgs.xorg.libxcb", flake)
        self.assertIn("pkgs.qt6.qtsvg", flake)
        self.assertIn("pkgs.qt6.qtwayland", flake)
        self.assertIn("pkgs.pipewire", flake)
        self.assertIn("pkgs.wl-clipboard", flake)
        self.assertIn("AUD1_OPUS_LIBRARY", flake)
        self.assertIn('pkgs.lib.optionalString privateTest "--private-test"', flake)

    def test_linux_packages_ci_workflow_covers_all_native_formats(self):
        workflow_path = packages.ROOT / ".github" / "workflows" / "linux-packages.yml"
        self.assertTrue(workflow_path.is_file())
        workflow = workflow_path.read_text(encoding="utf-8")
        self.assertIn("permissions:\n  contents: read", workflow)
        for job_header in ("  packaging-tests:\n", "  deb:\n", "  rpm:\n", "  arch:\n", "  nix:\n"):
            self.assertIn(job_header, workflow)
        for snippet in (
            "ubuntu-24.04",
            "ubuntu-24.04-arm",
            "registry.fedoraproject.org/fedora:44",
            "archlinux:latest",
            "packaging/linux/build.py",
            "--format deb",
            "--format rpm",
            "packaging/linux/source_archive.py",
            "makepkg --noconfirm",
            "nix build .#default",
            "homeManagerModules",
            "/usr/bin/beamerd --help",
            "QT_QPA_PLATFORM=offscreen /usr/bin/beamer --help",
        ):
            self.assertIn(snippet, workflow)

    def test_readme_documents_native_linux_install_paths(self):
        readme = (packages.ROOT / "README.md").read_text(encoding="utf-8")
        version = (packages.ROOT / "VERSION").read_text(encoding="utf-8").strip()
        for snippet in (
            f"sudo apt install ./Beamer-{version}-x86_64.deb",
            f"sudo dnf install ./Beamer-{version}-x86_64.rpm",
            "packaging/linux/source_archive.py",
            "makepkg -si",
            "nix run github:kalkman-code/beamer",
            "homeManagerModules.default",
            "services.beamer.enable = true;",
            f"flatpak install --user ./Beamer-{version}-x86_64.flatpak",
        ):
            self.assertIn(snippet, readme)
        for extension in ("deb", "rpm", "flatpak"):
            self.assertIn(f"Beamer-{version}-aarch64.{extension}", readme)
        self.assertNotIn("beamer.flatpakref", readme)
        self.assertNotIn("beamer-<version>.<arch>", readme)


if __name__ == "__main__":
    unittest.main()
