#!/usr/bin/env python3
"""Install Beamer from a source tree into a prefix, optionally under DESTDIR."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import importlib.util
import shutil
import shlex
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
APP_ID = "uk.co.kalkman.beamer"
DESKTOP_FILE = f"{APP_ID}.desktop"
NATIVE_LIBRARIES = ("libheadless-viewer.so", "phone-video-gst.so")
FONT_LICENCES = (
    "B612Mono-OFL.txt",
    "ChakraPetch-OFL.txt",
    "HankenGrotesk-OFL.txt",
    "LGPL-3.0.txt",
    "PyInstaller-COPYING.txt",
)


def _plain_destination(path):
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Installer destination must not contain symlinks")


def _copy_tree(source: Path, destination: Path) -> None:
    _plain_destination(destination)
    if not source.is_dir():
        raise ValueError(f"Required source directory is missing: {source.relative_to(ROOT)}")
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "tests"))


def _copy_locales(source: Path, destination: Path) -> None:
    _plain_destination(destination)
    if not source.is_dir():
        raise ValueError(f"Required source directory is missing: {source.relative_to(ROOT)}")
    destination.mkdir(parents=True)
    for catalogue in sorted(source.glob("*.po")):
        shutil.copy2(catalogue, destination / catalogue.name)


def _copy_modules(source: Path, destination: Path) -> None:
    _plain_destination(destination)
    if not source.is_dir():
        raise ValueError(f"Required source directory is missing: {source.relative_to(ROOT)}")
    destination.mkdir(parents=True)
    for module in sorted(source.glob("*.py")):
        shutil.copy2(module, destination / module.name)


def _copy_file(source: Path, destination: Path) -> None:
    _plain_destination(destination)
    if not source.is_file():
        raise ValueError(f"Required source file is missing: {source.relative_to(ROOT)}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def install(prefix: Path, destdir: Path | None, native_dir: Path, python: Path, *, private_test=False) -> Path:
    prefix = prefix.expanduser()
    if destdir is not None:
        destdir = destdir.expanduser()
        if not destdir.is_absolute():
            raise ValueError("--destdir must be an absolute path")
    native_dir = native_dir.resolve()
    python = python.expanduser()
    if not prefix.is_absolute() or not python.is_absolute():
        raise ValueError("--prefix and --python must be absolute paths")
    if ".." in prefix.parts or destdir is not None and ".." in destdir.parts:
        raise ValueError("Installer paths must not traverse parent directories")
    if not python.is_file():
        raise ValueError("--python must name an existing interpreter")
    if not native_dir.is_dir():
        raise ValueError("--native-dir must name an existing directory")
    missing = [name for name in NATIVE_LIBRARIES if not (native_dir / name).is_file()]
    if missing:
        raise ValueError("Native build is missing: " + ", ".join(missing))

    root = (destdir / prefix.relative_to("/")) if destdir is not None else prefix
    for relative in ("lib", "bin", "share/applications", "lib/systemd/system", "share/doc/beamer",
                     "share/icons/hicolor/scalable/apps", f"share/applications/{DESKTOP_FILE}",
                     "lib/systemd/system/beamerd.service", "bin/beamer", "bin/beamerd"):
        _plain_destination(root / relative)
    vendored = ROOT / "packaging" / "linux" / "vendor" / "segno"
    app = root / "lib" / "beamer"
    server = root / "lib" / "beamerd"
    bin_dir = root / "bin"
    app.mkdir(parents=True, exist_ok=False)
    _copy_modules(ROOT / "win_app", app / "win_app")
    _copy_tree(ROOT / "win_app" / "assets", app / "win_app" / "assets")
    _copy_tree(ROOT / "core", app / "core")
    server.mkdir(parents=True, exist_ok=True)
    _copy_tree(ROOT / "beamerd", server / "beamerd")
    _copy_tree(ROOT / "core", server / "core")
    _copy_locales(ROOT / "locales", app / "locales")
    # segno (pure Python, BSD-3-Clause) is not in Arch's official repositories, so it ships in the package.
    _copy_tree(vendored / "segno", app / "segno")

    for name in NATIVE_LIBRARIES:
        _copy_file(native_dir / name, app / "win_app" / name)
    _copy_file(ROOT / "VERSION", app / "VERSION")
    _copy_file(ROOT / "LICENSE", app / "LICENSE")
    _copy_file(ROOT / "THIRD-PARTY-NOTICES.md", app / "THIRD-PARTY-NOTICES.md")
    _copy_file(ROOT / "Beamer.svg", root / "share" / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg")
    desktop = (ROOT / "flatpak" / DESKTOP_FILE).read_text(encoding="utf-8")
    desktop = desktop.replace("Exec=beamer", f"Exec={prefix / 'bin' / 'beamer'}")
    (root / "share" / "applications" / DESKTOP_FILE).parent.mkdir(parents=True, exist_ok=True)
    (root / "share" / "applications" / DESKTOP_FILE).write_text(desktop, encoding="utf-8")
    service = (ROOT / "beamerd" / "beamerd.service").read_text(encoding="utf-8")
    service = service.replace("/usr/lib/beamer-server", str(prefix / "lib" / "beamerd"))
    service = service.replace("/usr/bin/beamerd", str(prefix / "bin" / "beamerd"))
    (root / "lib" / "systemd" / "system" / "beamerd.service").parent.mkdir(parents=True, exist_ok=True)
    (root / "lib" / "systemd" / "system" / "beamerd.service").write_text(service, encoding="utf-8")
    _copy_file(ROOT / "beamerd" / "actions.example.toml", root / "share" / "doc" / "beamer" / "actions.example.toml")
    _copy_file(ROOT / "LICENSE", root / "share" / "doc" / "beamer" / "LICENSE")
    _copy_file(ROOT / "THIRD-PARTY-NOTICES.md", root / "share" / "doc" / "beamer" / "THIRD-PARTY-NOTICES.md")
    _copy_file(vendored / "LICENSE", root / "share" / "doc" / "beamer" / "Licences" / "segno-BSD-3-Clause.txt")
    for name in FONT_LICENCES:
        _copy_file(ROOT / "win_app" / "assets" / name, root / "share" / "doc" / "beamer" / "Licences" / name)

    launcher = bin_dir / "beamer"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    entry = prefix / "lib" / "beamer" / "win_app" / "kvm_bridge_win.py"
    command = f"{shlex.quote(str(python))} {shlex.quote(str(entry))}"
    if private_test:
        hook = prefix / "lib" / "beamer" / "package-qualification.py"
        _copy_file(ROOT / "packaging/linux/qualify.py", app / "package-qualification.py")
        bootstrap = ("import runpy,sys; "
                     f"sys.path.insert(0,{str(entry.parent)!r}); "
                     f"runpy.run_path({str(hook)!r},run_name='beamer_private_hook'); "
                     f"sys.argv[0]={str(entry)!r}; runpy.run_path({str(entry)!r},run_name='__main__')")
        command = f"{shlex.quote(str(python))} -c {shlex.quote(bootstrap)}"
    launcher.write_text(
        "#!/bin/sh\n"
        f"export PYTHONPATH={shlex.quote(str(prefix / 'lib' / 'beamer'))}\n"
        f"exec {command} \"$@\"\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)

    server_launcher = bin_dir / "beamerd"
    server_launcher.write_text(
        "#!/bin/sh\n"
        f"export PYTHONPATH={shlex.quote(str(prefix / 'lib' / 'beamerd'))}\n"
        f"exec {shlex.quote(str(python))} -m beamerd \"$@\"\n",
        encoding="utf-8",
    )
    server_launcher.chmod(0o755)
    return root


def _load_packages():
    try:
        import packages
        return packages
    except ModuleNotFoundError:
        module_path = Path(__file__).resolve().with_name("packages.py")
        spec = importlib.util.spec_from_file_location("beamer_linux_packages", module_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--destdir", type=Path)
    parser.add_argument("--native-dir", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--private-test", action="store_true")
    args = parser.parse_args(argv)
    try:
        packages = _load_packages()
        with packages.private_test_build() if args.private_test else nullcontext():
            packages._require_enabled()
            install(args.prefix, args.destdir, args.native_dir, args.python, private_test=args.private_test)
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
