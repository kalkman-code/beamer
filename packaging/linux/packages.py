"""Source-only recipes for native Debian and RPM packages."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
JOB_MARKER = ".beamer-linux-package-job"
_PRIVATE_TEST_BUILD = ContextVar("private_linux_package_build", default=False)
SUPPORTED_TARGETS = {
    "ubuntu-24.04": {"x86_64", "aarch64"},
    "fedora-44": {"x86_64", "aarch64"},
}
APP_ID = "uk.co.kalkman.beamer"
DESKTOP_FILE = "uk.co.kalkman.beamer.desktop"
MAINTAINER = "Toby Kalkman <100536184+TK9443@users.noreply.github.com>"
DEBIAN_ARCH = {"x86_64": "amd64", "aarch64": "arm64"}
RUNTIME_DEPENDENCIES = {
    "ubuntu-24.04": (
        "libdbus-1-3", "libei1", "libglib2.0-0", "libgstreamer1.0-0",
        "libgstreamer-plugins-base1.0-0", "libgstreamer-gl1.0-0", "gstreamer1.0-gl",
        "libx11-6", "libx11-xcb1", "libxcb1", "libxcb-cursor0",
        "libxkbcommon0", "libxkbcommon-x11-0", "libxrandr2", "libxrender1", "pipewire-bin",
        "python3", "python3-nacl", "python3-cryptography", "systemd",
    ),
    "fedora-44": (
        "glibc", "libstdc++", "zlib", "fontconfig", "libglvnd-egl", "libglvnd-glx", "libglvnd-opengl",
        "dbus-libs", "glib2", "gstreamer1", "gstreamer1-plugins-base", "libX11",
        "libXrandr", "libxcb", "xcb-util-cursor", "libei", "libxkbcommon", "libxkbcommon-x11",
        "pipewire-utils", "python3", "python3-pynacl", "python3-cryptography", "systemd",
    ),
}


DEBIAN_SCRIPTS = {
    "postinst": """#!/bin/sh
set -e
if [ "$1" = "configure" ] || [ "$1" = "abort-upgrade" ] || [ "$1" = "abort-deconfigure" ] || [ "$1" = "abort-remove" ]; then
    if [ -z "$DPKG_ROOT" ] && [ -d /run/systemd/system ]; then
        systemctl --system daemon-reload >/dev/null || true
        if [ -n "$2" ]; then
            deb-systemd-invoke try-restart beamerd.service >/dev/null || true
        fi
    fi
fi
""",
    "prerm": """#!/bin/sh
set -e
if [ -z "$DPKG_ROOT" ] && [ "$1" = "remove" ] && [ -d /run/systemd/system ]; then
    deb-systemd-invoke stop beamerd.service >/dev/null || true
fi
""",
    "postrm": """#!/bin/sh
set -e
if [ -z "$DPKG_ROOT" ] && [ "$1" = "remove" ] && [ -d /run/systemd/system ]; then
    systemctl --system daemon-reload >/dev/null || true
fi
""",
}


def target_metadata(distro: str, arch: str) -> dict[str, str]:
    if distro not in SUPPORTED_TARGETS or arch not in SUPPORTED_TARGETS[distro]:
        raise ValueError(f"Unsupported Linux package target: {distro}/{arch}")
    return {"distro": distro, "arch": arch}


def _version(value: str) -> str:
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}(?:[-~][A-Za-z0-9.+-]+)?", value):
        raise ValueError("Version must be a numeric dotted version with an optional prerelease")
    return value


def _debian_version(value: str) -> str:
    return value.replace("-", "~", 1) if "-" in value else value


def _job_output(path: Path) -> Path:
    output = Path(path).resolve()
    if not output.is_absolute() or not output.is_dir():
        raise ValueError("Output must be an existing absolute job directory")
    marker = output / JOB_MARKER
    if not marker.is_file() or marker.read_text(encoding="utf-8") != "linux-packages\n":
        raise ValueError(f"Output directory lacks the {JOB_MARKER} ownership marker")
    if any(item.name != JOB_MARKER for item in output.iterdir()):
        raise ValueError("Output directory must be empty except for its ownership marker")
    return output


def create_job_output(path: Path) -> Path:
    """Create the explicit build directory and mark it as owned by this recipe."""
    _require_enabled()
    output = Path(path)
    if not output.is_absolute() or output.exists():
        raise ValueError("Choose a new absolute job output directory")
    output.mkdir(parents=True)
    (output / JOB_MARKER).write_text("linux-packages\n", encoding="utf-8")
    return output


def _feature_enabled(name: str) -> bool:
    text = (ROOT / "core" / "feature_flags.py").read_text(encoding="utf-8")
    match = re.search(rf"^{re.escape(name)}\s*=\s*(True|False)\s*$", text, re.MULTILINE)
    if not match:
        raise ValueError(f"Could not read {name} from core/feature_flags.py")
    return match.group(1) == "True"


def _require_enabled() -> None:
    if not _feature_enabled("NATIVE_LINUX_PACKAGES_ENABLED") and not private_test_enabled():
        raise RuntimeError("Native Linux package creation is disabled")


def private_test_enabled() -> bool:
    return _PRIVATE_TEST_BUILD.get() is True


@contextmanager
def private_test_build():
    """Permit one explicit qualification build without changing the release flag."""
    token = _PRIVATE_TEST_BUILD.set(True)
    try:
        yield
    finally:
        _PRIVATE_TEST_BUILD.reset(token)


def native_assets_from_environment(environment: dict[str, str] | None = None) -> dict[str, Path]:
    _require_enabled()
    values = os.environ if environment is None else environment
    candidates = {
        "opus_library": "BEAMER_LINUX_OPUS_LIBRARY",
        "headless_viewer": "BEAMER_LINUX_HEADLESS_VIEWER",
    }
    required = []
    if _feature_enabled("AUDIO_FOLLOW_ENABLED"):
        required.append("opus_library")
    if _feature_enabled("HEADLESS_ENABLED"):
        required.append("headless_viewer")
    result = {}
    for key, variable in candidates.items():
        raw = values.get(variable)
        if raw:
            path = Path(raw).resolve()
            if not path.is_file():
                raise ValueError(f"{variable} must name an existing Linux native file")
            expected_names = {
                "opus_library": {"libopus.so", "libopus.so.0"},
                "headless_viewer": {"libheadless-viewer.so"},
            }
            if key in expected_names and path.name not in expected_names[key]:
                raise ValueError(f"{variable} must name one of: {', '.join(sorted(expected_names[key]))}")
            result[key] = path
    missing = [key for key in required if key not in result]
    if missing:
        raise ValueError("Enabled Linux features require native assets: " + ", ".join(missing))
    return result


def _copy_tree(source: Path, destination: Path) -> None:
    if not source.is_dir():
        raise ValueError(f"Frozen Linux application directory is missing: {source}")
    shutil.copytree(source, destination, symlinks=True)


def _verify_bundled_library(source: Path, bundled: Path, arch: str) -> None:
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"Native input must be a regular file: {source.name}")
    if not bundled.is_file() or bundled.is_symlink():
        raise ValueError(f"Frozen app is missing its bundled native file: {bundled.name}")
    with source.open("rb") as source_file, bundled.open("rb") as bundled_file:
        source_digest = hashlib.file_digest(source_file, "sha256").digest()
        bundled_digest = hashlib.file_digest(bundled_file, "sha256").digest()
        if source_digest != bundled_digest:
            raise ValueError(f"Frozen native file does not match its declared build input: {bundled.name}")
    with bundled.open("rb") as bundled_file:
        data = bundled_file.read(20)
    if len(data) < 20 or data[:7] != b"\x7fELF\x02\x01\x01":
        raise ValueError(f"Native file is not a little-endian 64-bit ELF: {bundled.name}")
    machine = int.from_bytes(data[18:20], "little")
    expected_machine = {"x86_64": 62, "aarch64": 183}[arch]
    if machine != expected_machine:
        raise ValueError(f"Native file architecture does not match {arch}: {bundled.name}")


def _debian_control(version: str, distro: str, arch: str) -> str:
    dependencies = ", ".join(RUNTIME_DEPENDENCIES[distro])
    return (
        "Package: beamer\n"
        f"Version: {_debian_version(version)}\n"
        f"Architecture: {DEBIAN_ARCH[arch]}\n"
        f"Maintainer: {MAINTAINER}\n"
        "Section: net\n"
        "Priority: optional\n"
        "Homepage: https://kalkmancode.co.uk/beamer\n"
        f"Depends: {dependencies}\n"
        "Recommends: wl-clipboard\n"
        "Description: Share one keyboard and mouse between paired computers\n"
        " Beamer shares keyboard, pointer and clipboard input between paired computers.\n"
    )


def stage_package(frozen_dir: Path, output_dir: Path, version: str, distro: str, arch: str,
                  *, native_assets: dict[str, Path] | None = None,
                  licence_inventory: Path | None = None,
                  source_receipt: dict | None = None) -> Path:
    """Stage a frozen onedir app into a Debian/RPM filesystem tree.

    `source_receipt` ({"source_sha", "build_count"}) is written as _internal/SOURCE_SHA.json, where the
    app's launch log reads it; without it the package logged "build dev source unknown".
    """
    _require_enabled()
    target_metadata(distro, arch)
    version = _version(version)
    output = _job_output(Path(output_dir))
    frozen = Path(frozen_dir).resolve()
    if frozen == output or output in frozen.parents or frozen in output.parents:
        raise ValueError("Frozen input and package output must not contain one another")
    executable = frozen / "Beamer"
    if not executable.is_file() or not executable.stat().st_mode & 0o111:
        raise ValueError("Frozen onedir app must contain an executable Beamer entry point")
    if not (frozen / "_internal").is_dir():
        raise ValueError("Frozen onedir app must contain its _internal runtime directory")

    assets = ({key: Path(value).resolve() for key, value in native_assets.items()}
              if native_assets is not None else native_assets_from_environment())
    required = []
    if _feature_enabled("AUDIO_FOLLOW_ENABLED"):
        required.append("opus_library")
    if _feature_enabled("HEADLESS_ENABLED"):
        required.append("headless_viewer")
    missing = [key for key in required if key not in assets or not assets[key].is_file()]
    if missing:
        raise ValueError("Enabled Linux features require native assets: " + ", ".join(missing))
    if licence_inventory is None or not Path(licence_inventory).is_file():
        raise ValueError("A generated dependency licence inventory is required")

    stage = output / "stage"
    if stage.exists():
        raise ValueError("Package stage already exists in this job directory")
    app_root = stage / "usr" / "lib" / "beamer"
    _copy_tree(frozen, app_root)
    if source_receipt is not None:
        if not re.fullmatch(r"[0-9a-f]{40}", str(source_receipt.get("source_sha", ""))) \
                or not str(source_receipt.get("build_count", "")).isdigit():
            raise ValueError("Source receipt needs a 40-character source_sha and a numeric build_count")
        (app_root / "_internal" / "SOURCE_SHA.json").write_text(json.dumps({
            "source_sha": source_receipt["source_sha"],
            "build_count": int(source_receipt["build_count"])}, indent=2) + "\n", encoding="utf-8")
    for key in required:
        asset = assets[key]
        _verify_bundled_library(asset, frozen / "_internal" / asset.name, arch)

    (stage / "usr" / "bin").mkdir(parents=True)
    launcher = "#!/bin/sh\n"
    if "opus_library" in assets:
        launcher += f"export AUD1_OPUS_LIBRARY=/usr/lib/beamer/_internal/{assets['opus_library'].name}\n"
    launcher += "exec /usr/lib/beamer/Beamer \"$@\"\n"
    (stage / "usr" / "bin" / "beamer").write_text(launcher, encoding="utf-8")
    (stage / "usr" / "bin" / "beamer").chmod(0o755)
    server_root = stage / "usr" / "lib" / "beamer-server"
    server_root.mkdir(parents=True)
    ignore_python_cache = shutil.ignore_patterns("__pycache__", "*.pyc", "tests")
    for module in ("beamerd", "core"):
        shutil.copytree(ROOT / module, server_root / module, ignore=ignore_python_cache)
    server_launcher = stage / "usr" / "bin" / "beamerd"
    server_launcher.write_text(
        "#!/bin/sh\nexport PYTHONPATH=/usr/lib/beamer-server\nexec /usr/bin/python3 -m beamerd \"$@\"\n",
        encoding="utf-8")
    server_launcher.chmod(0o755)
    systemd = stage / "usr" / "lib" / "systemd" / "system"
    systemd.mkdir(parents=True)
    shutil.copy2(ROOT / "beamerd" / "beamerd.service", systemd / "beamerd.service")
    docs = stage / "usr" / "share" / "doc" / "beamer"
    docs.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "beamerd" / "actions.example.toml", docs / "actions.example.toml")
    applications = stage / "usr" / "share" / "applications"
    applications.mkdir(parents=True)
    desktop = (ROOT / "flatpak" / DESKTOP_FILE).read_text(encoding="utf-8")
    (applications / DESKTOP_FILE).write_text(desktop, encoding="utf-8")
    icons = stage / "usr" / "share" / "icons" / "hicolor" / "scalable" / "apps"
    icons.mkdir(parents=True)
    shutil.copy2(ROOT / "Beamer.svg", icons / f"{APP_ID}.svg")
    locales = stage / "usr" / "share" / "beamer" / "locales"
    locales.mkdir(parents=True)
    for locale in sorted((ROOT / "locales").glob("*.po")):
        shutil.copy2(locale, locales / locale.name)

    documentation = stage / "usr" / "share" / "doc" / "beamer"
    documentation.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "LICENSE", documentation / "LICENSE")
    shutil.copy2(ROOT / "THIRD-PARTY-NOTICES.md", documentation / "THIRD-PARTY-NOTICES.md")
    shutil.copy2(Path(licence_inventory), documentation / "dependency-licences.txt")
    copyright = (
        "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
        "Upstream-Name: Beamer\n"
        "Source: https://kalkmancode.co.uk/beamer\n\n"
        "Files: *\nCopyright: Kalkman Code\nLicense: GPL-3.0-only\n"
        " See /usr/share/common-licenses/GPL-3.\n"
    )
    (documentation / "copyright").write_text(copyright, encoding="utf-8")
    control_dir = stage / "DEBIAN"
    control_dir.mkdir()
    (control_dir / "control").write_text(_debian_control(version, distro, arch), encoding="utf-8")
    (control_dir / "control").chmod(0o644)
    for name, script in DEBIAN_SCRIPTS.items():
        (control_dir / name).write_text(script, encoding="utf-8")
        (control_dir / name).chmod(0o755)
    (stage / "usr" / "share" / "beamer" / "package-metadata.txt").write_text(
        f"id={APP_ID}\nversion={version}\ndistro={distro}\narch={arch}\n", encoding="utf-8")
    return stage


def _rpm_spec(version: str, arch: str, distro: str) -> str:
    rpm_arch = {"x86_64": "x86_64", "aarch64": "aarch64"}[arch]
    requires = "\n".join(f"Requires: {name}" for name in RUNTIME_DEPENDENCIES[distro])
    return f"""%global __provides_exclude_from ^/usr/lib/beamer/.*$
%global __requires_exclude_from ^/usr/lib/beamer/.*$
%global debug_package %{{nil}}
Name: beamer
Version: {version}
Release: 1
Summary: Share input across paired computers
License: GPL-3.0-only
URL: https://kalkmancode.co.uk/beamer
BuildArch: {rpm_arch}
{requires}
%{{?systemd_requires}}
BuildRequires: systemd-rpm-macros
Recommends: wl-clipboard
Source0: payload.tar

%description
Share one keyboard and mouse between paired computers.

%prep

%build

%install
mkdir -p %{{buildroot}}
tar -xf %{{SOURCE0}} -C %{{buildroot}}

%post
%systemd_post beamerd.service
if [ $1 -gt 1 ] && [ -x /usr/lib/systemd/systemd-update-helper ]; then
    /usr/lib/systemd/systemd-update-helper mark-restart-system-units beamerd.service || :
fi

%preun
%systemd_preun beamerd.service

%postun
%systemd_postun_with_restart beamerd.service

%files
/usr/bin/beamer
/usr/bin/beamerd
/usr/lib/beamer
/usr/lib/beamer-server
/usr/lib/systemd/system/beamerd.service
/usr/share/applications/{DESKTOP_FILE}
/usr/share/icons/hicolor/scalable/apps/{APP_ID}.svg
/usr/share/beamer
/usr/share/doc/beamer
"""


def run_packager(format_name: str, stage_dir: Path, output_file: Path, *, runner=subprocess.run) -> Path:
    """Run only dpkg-deb or rpmbuild with argv lists and explicit paths."""
    _require_enabled()
    if format_name not in {"deb", "rpm"}:
        raise ValueError("Package format must be 'deb' or 'rpm'")
    stage = Path(stage_dir).resolve()
    output = Path(output_file).resolve()
    if not stage.is_dir() or not output.is_absolute() or not output.parent.is_dir():
        raise ValueError("Package input and output must be explicit existing paths")
    marker = output.parent / JOB_MARKER
    if not marker.is_file() or marker.read_text(encoding="utf-8") != "linux-packages\n":
        raise ValueError("Package output parent lacks the Linux package job ownership marker")
    if output.exists():
        raise ValueError("Package output already exists")
    if format_name == "deb":
        control = stage / "DEBIAN" / "control"
        if not control.is_file():
            raise ValueError("Debian staging tree lacks DEBIAN/control")
        fields = {line.split(":", 1)[0] for line in control.read_text(encoding="utf-8").splitlines()
                  if ":" in line}
        required_fields = {"Package", "Version", "Architecture", "Maintainer", "Depends", "Description"}
        if not required_fields <= fields:
            raise ValueError("Debian control file lacks required package metadata")
        runner(["dpkg-deb", "--root-owner-group", "--build", str(stage), str(output)], check=True)
    else:
        metadata = (stage / "usr" / "share" / "beamer" / "package-metadata.txt").read_text(encoding="utf-8")
        values = dict(line.split("=", 1) for line in metadata.splitlines())
        version, arch = _version(values["version"]), values["arch"]
        distro = values["distro"]
        target_metadata(distro, arch)
        work = output.parent / "rpmbuild"
        for directory in ("BUILD", "BUILDROOT", "RPMS", "SOURCES", "SPECS", "SRPMS"):
            (work / directory).mkdir(parents=True, exist_ok=False)
        with tarfile.open(work / "SOURCES" / "payload.tar", "w") as archive:
            for item in sorted(stage.rglob("*")):
                relative = item.relative_to(stage)
                if relative.parts[0] != "DEBIAN":
                    archive.add(item, arcname=relative, recursive=False)
        spec = work / "SPECS" / "beamer.spec"
        spec.write_text(_rpm_spec(_debian_version(version), arch, distro), encoding="utf-8")
        runner(["rpmbuild", "--define", f"_topdir {work}", "-bb", str(spec)], check=True)
        built = work / "RPMS" / arch
        packages = sorted(built.glob("beamer-*.rpm"))
        if len(packages) != 1:
            raise RuntimeError("rpmbuild did not produce exactly one binary package")
        shutil.move(str(packages[0]), output)
    return output
