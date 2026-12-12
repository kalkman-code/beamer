"""Writes the Windows portable's licences/ and THIRD-PARTY-NOTICES.txt from what PyInstaller collected.

The portable used to list a fixed eight packages, so anything else PyInstaller bundled (winrt-runtime
and the winrt-Windows.* projections in _internal/winrt, for one) shipped without its licence text
(G5). This reads what was actually collected -- the modules in each executable's embedded PYZ archive
plus every file under the payload -- maps each one back to the installed distribution whose RECORD
lists it, and copies each distribution's licence files. The old fixed list stays as a floor, so a
package is never dropped by a mapping miss.

Usage (inside the build venv, after PyInstaller):
    python tools/portable_notices.py <payload-dir> <exe> [<exe> ...]
Prints one line per distribution it reproduced, then the unmatched-file count.
"""

from __future__ import annotations

import importlib.metadata as metadata
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath

# The packages the portable always declared; kept as a minimum, never the whole list.
FLOOR = ("PySide6-Essentials", "shiboken6", "PyNaCl", "cffi", "pycparser", "pywin32", "segno", "PyInstaller")
# Written by build_portable.ps1 or the specs, not by a Python distribution.
OWN_TOP = {"licences", "base_library.zip", "source_sha.json", "version", "beamer.ico", "assets", "locales", "core",
           "identify_layer_shell.py", "gstreamer"}
LICENCE_PREFIXES = ("license", "licence", "copying", "notice", "authors")


def _norm(path: str) -> str:
    return PurePosixPath(path.replace("\\", "/")).as_posix().lower()


BINARY_SUFFIXES = (".pyd", ".dll", ".so", ".dylib", ".exe")


def canonical(name: str) -> str:
    """PEP 503 name: wheels record PySide6_Essentials and pyinstaller for PySide6-Essentials and PyInstaller."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _index():
    """RECORD path -> distribution, absolute installed path -> distribution, and binary basename ->
    distributions, over the build venv."""
    by_path: dict[str, str] = {}
    by_abs: dict[str, str] = {}
    by_base: dict[str, set[str]] = defaultdict(set)
    dists: dict[str, metadata.Distribution] = {}
    for dist in metadata.distributions():
        if not dist.metadata["Name"]:
            continue
        name = canonical(dist.metadata["Name"])
        if name in dists:
            continue
        dists[name] = dist
        for relative in dist.files or ():
            text = _norm(str(relative))
            if text.startswith("../") or ".dist-info/" in text or text.endswith((".pyc", "record")):
                continue
            by_path.setdefault(text, name)
            by_abs.setdefault(_norm(str(Path(dist.locate_file(relative)).resolve())), name)
            if text.endswith(BINARY_SUFFIXES):
                by_base[PurePosixPath(text).name].add(name)
    return by_path, by_abs, by_base, dists


def _pyz_modules(executable: Path) -> set[str]:
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(executable))
    modules: set[str] = set()
    for name, entry in archive.toc.items():
        if entry[-1] == "z":  # the PYZ archive of pure modules
            modules.update(archive.open_embedded_archive(name).toc)
    if not modules:
        raise SystemExit(f"No PYZ archive found in {executable}")
    return modules


def _module_files(module: str):
    """Where a pure module could live on this interpreter's path, without importing it. Search path
    entries added by .pth files (pywin32's win32/lib) are covered, as PyInstaller's analysis was."""
    relative = module.replace(".", "/")
    for entry in sys.path:
        if not entry:
            continue
        root = Path(entry)
        for candidate in (root / (relative + ".py"), root / relative / "__init__.py"):
            yield _norm(str(candidate.resolve()))


def collect(payload: Path, executables: list[Path]):
    by_path, by_abs, by_base, dists = _index()
    found: dict[str, set[str]] = defaultdict(set)
    unmatched: list[str] = []

    def match(path: str, evidence: str) -> bool:
        if path in by_path:
            found[by_path[path]].add(evidence)
            return True
        # A binary's basename is evidence only when one distribution owns it (pywin32 lays
        # win32api.pyd out under win32/, while PyInstaller collects it at the top of _internal).
        owners = by_base.get(PurePosixPath(path).name, set()) if path.endswith(BINARY_SUFFIXES) else set()
        if len(owners) == 1:
            found[next(iter(owners))].add(evidence)
            return True
        return False

    for executable in executables:
        for module in sorted(_pyz_modules(executable)):
            owner = next((by_abs[path] for path in _module_files(module) if path in by_abs), None)
            if owner:
                found[owner].add("module " + module)
            else:
                unmatched.append("module " + module)
    internal = payload / "_internal"
    for file in sorted(internal.rglob("*")):
        if not file.is_file():
            continue
        relative = _norm(str(file.relative_to(internal)))
        if relative.split("/")[0] in OWN_TOP or relative.startswith(("python3", "vcruntime", "msvcp", "libffi", "libcrypto", "libssl")):
            continue
        # PyInstaller keeps package layout for package data and binaries, and flattens extension
        # modules to <module>.pyd; both forms are tried.
        if not match(relative, "file " + relative):
            unmatched.append("file " + relative)
    for name in FLOOR:
        found[canonical(name)].add("floor")
    return found, dists, unmatched


def write(payload: Path, executables: list[Path]) -> None:
    found, dists, unmatched = collect(payload, executables)
    licences = payload / "licences"
    licences.mkdir()
    python_licence = Path(sys.base_prefix) / "LICENSE.txt"
    if not python_licence.is_file():
        raise SystemExit("Python LICENSE.txt is missing")
    shutil.copyfile(python_licence, licences / "Python-LICENSE.txt")
    notices = ["Beamer portable: GPL-3.0-only; see LICENSE.",
               "Third-party components retain their own licences, reproduced in licences/.",
               "Qt libraries are dynamically linked and may be replaced in _internal/.",
               "Native audio (Opus) and headless viewer (GStreamer) licences are in _internal/Licences/.",
               "Python " + sys.version.split()[0] + ": see licences/Python-LICENSE.txt."]
    missing = []
    for key in sorted(found):
        package = dists.get(key)
        if package is None:
            missing.append(key + " (not installed)")
            continue
        name = package.metadata["Name"]
        files = []
        for relative in package.files or ():
            parts = PurePosixPath(str(relative)).parts
            if ".." in parts or PurePosixPath(str(relative)).is_absolute():
                continue
            lowered = [part.lower() for part in parts]
            if any(part in {"licenses", "licences"} for part in lowered) or lowered[-1].startswith(LICENCE_PREFIXES):
                if not (lowered[0].endswith(".dist-info") or any(part in {"licenses", "licences"} for part in lowered)
                        or len(parts) <= 2):
                    continue  # a module that merely starts with "license", deep in a package
                source = Path(package.locate_file(relative))
                if source.is_file():
                    target = licences / name / Path(*parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
                    files.append(target.relative_to(payload).as_posix())
        if not files:
            missing.append(name)
            continue
        licence = package.metadata.get("License-Expression") or package.metadata.get("License") or "See reproduced licence text."
        if "\n" in licence.strip():
            licence = "See reproduced licence text."
        notices.append("\n" + name + " " + package.version + "\n" + licence.strip() + "\n" + "\n".join(sorted(files)))
        print(f"NOTICE {name} {package.version} ({len(files)} licence files; {len(found[key])} collected items)")
    if missing:
        raise SystemExit("No distributed licence text found for: " + ", ".join(missing))
    (payload / "THIRD-PARTY-NOTICES.txt").write_text("\n".join(notices) + "\n", encoding="utf-8")
    print(f"UNMATCHED {len(unmatched)} collected items belong to no installed distribution (stdlib, Beamer, native)")
    for item in unmatched:
        if not item.startswith("module "):
            print("  " + item)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    payload = Path(argv[0]).resolve()
    executables = [Path(path).resolve() for path in argv[1:]]
    for path in [payload, *executables]:
        if not path.exists():
            raise SystemExit(f"Missing {path}")
    write(payload, executables)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
