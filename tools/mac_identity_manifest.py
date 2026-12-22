#!/usr/bin/env python3
"""Generate and verify a macOS code-signing identity manifest for Beamer.app.

macOS TCC keys permission grants (Accessibility, Input Monitoring, Screen
Recording, Microphone, Local Network) on a binary's signing Identifier plus its
Designated Requirement (DR). Any unintended drift silently resets user grants.

Usage:
  tools/mac_identity_manifest.py <Beamer.app>
  tools/mac_identity_manifest.py --check <manifest.json> <Beamer.app>
  tools/mac_identity_manifest.py --update-manifest <manifest.json> [--changelog <CHANGELOG.md>] <Beamer.app>
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any


SCHEMA_VERSION = 1
BUNDLE_SUFFIXES = frozenset({
    ".app",
    ".framework",
    ".xpc",
    ".appex",
    ".bundle",
    ".kext",
    ".plugin",
})
EXECUTABLE_BUNDLE_SUFFIXES = frozenset({".app", ".xpc", ".appex"})
HASH_FIELDS = ("cdhash", "sha256", "hash", "file_hash")
_FILE_BATCH_SIZE = 200
_REPROMPT_RE = re.compile(r"\bre-?prompt(?:ed|ing|s)?\b", re.IGNORECASE)
_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")


def is_bundle_dir(path: Path, app_root: Path) -> bool:
    """Return True if *path* is a bundle or framework version directory."""
    if path == app_root:
        return True
    if not path.is_dir() or path.is_symlink():
        return False
    if path.suffix in BUNDLE_SUFFIXES:
        return True
    if (
        path.parent.name == "Versions"
        and path.parent.parent.suffix == ".framework"
        and path.name != "Current"
    ):
        return True
    return False


def is_main_bundle_executable(path: str, entry: dict[str, Any] | None = None) -> bool:
    """Return True for the main app bundle, Contents/MacOS/* entries, and nested app/xpc/appex bundles."""
    if path == ".":
        return True
    if path.startswith("Contents/MacOS/"):
        return True
    if path.endswith(tuple(EXECUTABLE_BUNDLE_SUFFIXES)):
        return True
    if entry is not None and entry.get("kind") == "bundle" and path.startswith("Contents/MacOS/"):
        return True
    return False


def is_python_framework_helper(path: str) -> bool:
    """Return True for files inside Python.framework or bundled Python extension libraries."""
    return (
        path == "Contents/Frameworks/Python.framework"
        or path.startswith("Contents/Frameworks/Python.framework/")
        or path.startswith("Contents/Resources/lib/python")
    )


def _detect_macho_files(files: list[Path], *, runner=subprocess.run) -> list[Path]:
    """Identify Mach-O regular files using macOS `file` in NUL-delimited mode."""
    machos: list[Path] = []
    for start in range(0, len(files), _FILE_BATCH_SIZE):
        batch = files[start : start + _FILE_BATCH_SIZE]
        proc = runner(
            ["/usr/bin/file", "-E", "-r", "-0", "-0", "--", *[str(p) for p in batch]],
            capture_output=True,
            check=True,
        )
        parts = proc.stdout.split(b"\0")
        for idx in range(0, len(parts) - 1, 2):
            fpath = Path(os.fsdecode(parts[idx]))
            kind = parts[idx + 1].decode("utf-8", errors="replace").lstrip(": ")
            if kind.startswith("Mach-O"):
                machos.append(fpath)
    return machos


def find_targets(app_root: Path, *, runner=subprocess.run) -> list[tuple[str, Path, str]]:
    """Return sorted (relative_path, abs_path, kind) tuples for every bundle and Mach-O in *app_root*."""
    if not app_root.is_dir() or app_root.is_symlink():
        raise ValueError(f"not a bundle directory: {app_root}")
    if not (app_root / "Contents" / "Info.plist").is_file():
        raise ValueError(f"missing Contents/Info.plist in {app_root}")

    regular_files: list[Path] = []
    bundles: list[Path] = [app_root]
    for path in sorted(app_root.rglob("*")):
        if path.is_symlink():
            continue
        if path.is_dir():
            if is_bundle_dir(path, app_root):
                bundles.append(path)
        elif path.is_file():
            regular_files.append(path)

    machos = _detect_macho_files(regular_files, runner=runner)

    by_rel: dict[str, tuple[str, Path, str]] = {}
    for bundle in bundles:
        rel = "." if bundle == app_root else bundle.relative_to(app_root).as_posix()
        by_rel[rel] = (rel, bundle, "bundle")
    for macho in machos:
        rel = macho.relative_to(app_root).as_posix()
        if rel not in by_rel:
            by_rel[rel] = (rel, macho, "mach-o")

    return [by_rel[key] for key in sorted(by_rel)]


def parse_codesign_dv(output: str) -> tuple[str | None, str | None]:
    """Extract (Identifier, TeamIdentifier) from `codesign -dv` output."""
    identifier: str | None = None
    team_identifier: str | None = None
    for line in output.splitlines():
        if line.startswith("Identifier="):
            identifier = line.split("=", 1)[1]
        elif line.startswith("TeamIdentifier="):
            raw_team = line.split("=", 1)[1]
            team_identifier = None if raw_team == "not set" else raw_team
    return identifier, team_identifier


def parse_designated_requirement(stdout: str) -> str | None:
    """Extract the Designated Requirement text from `codesign -d -r-` stdout."""
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        return None
    for line in lines:
        if "designated =>" in line:
            return line
    return "\n".join(lines)


def inspect_codesign(target: Path, *, runner=subprocess.run) -> dict[str, Any]:
    """Run `codesign -dv` and `codesign -d -r-` on *target* and return identity metadata."""
    dv = runner(
        ["/usr/bin/codesign", "-dv", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if dv.returncode != 0:
        return {
            "identifier": None,
            "team_identifier": None,
            "designated_requirement": None,
        }
    identifier, team_identifier = parse_codesign_dv((dv.stderr or "") + "\n" + (dv.stdout or ""))
    dr = runner(
        ["/usr/bin/codesign", "-d", "-r-", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    designated_requirement = (
        parse_designated_requirement(dr.stdout or "") if dr.returncode == 0 else None
    )
    return {
        "identifier": identifier,
        "team_identifier": team_identifier,
        "designated_requirement": designated_requirement,
    }


def build_manifest(
    app_root: Path,
    *,
    max_workers: int = 8,
    runner=subprocess.run,
) -> dict[str, Any]:
    """Inspect *app_root* and return the sorted identity manifest dictionary."""
    targets = find_targets(app_root, runner=runner)

    def _inspect_one(item: tuple[str, Path, str]) -> dict[str, Any]:
        rel, abs_path, kind = item
        info = inspect_codesign(abs_path, runner=runner)
        return {
            "designated_requirement": info["designated_requirement"],
            "identifier": info["identifier"],
            "kind": kind,
            "path": rel,
            "team_identifier": info["team_identifier"],
        }

    if max_workers > 1 and len(targets) > 1:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            entries = list(pool.map(_inspect_one, targets))
    else:
        entries = [_inspect_one(item) for item in targets]

    entries.sort(key=lambda item: item["path"])
    return {
        "schema_version": SCHEMA_VERSION,
        "entries": entries,
    }


def _extract_entries(manifest: dict[str, Any] | list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    raw = manifest["entries"] if isinstance(manifest, dict) else manifest
    if not isinstance(raw, list):
        raise ValueError("manifest entries must be a list")
    by_path: dict[str, dict[str, Any]] = {}
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ValueError(f"malformed manifest entry: {entry!r}")
        path = entry["path"]
        if path in by_path:
            raise ValueError(f"duplicate manifest path: {path}")
        by_path[path] = entry
    return by_path


def _is_adhoc_or_unsigned(entry: dict[str, Any]) -> bool:
    dr = entry.get("designated_requirement")
    if not dr:
        return True
    if dr.lstrip("# ").startswith("designated => cdhash "):
        return True
    return False


def compare_manifests(
    expected_manifest: dict[str, Any] | list[dict[str, Any]],
    actual_manifest: dict[str, Any] | list[dict[str, Any]],
) -> list[str]:
    """Compare *actual_manifest* against *expected_manifest* and return diff descriptions.

    Fails on:
    - Any Identifier, TeamIdentifier, or Designated Requirement change on any path.
    - Any missing or added main-bundle executable.
    - Any added unsigned or ad-hoc binary when the baseline is signed with a TeamIdentifier.
    - Hash-field changes on non-python-framework entries (when present in both manifests).

    Ignores:
    - Hash-only changes (`cdhash`/`sha256`/`hash`/`file_hash`) in python-framework helper
      files ONLY when their Identifier, TeamIdentifier, and DR are unchanged.
    """
    expected = _extract_entries(expected_manifest)
    actual = _extract_entries(actual_manifest)
    baseline_has_team = any(bool(entry.get("team_identifier")) for entry in expected.values())

    diffs: list[str] = []

    for path in sorted(set(expected) - set(actual)):
        exp = expected[path]
        if is_main_bundle_executable(path, exp):
            diffs.append(
                f"MISSING main-bundle executable: {path}\n"
                f"  expected Identifier: {exp.get('identifier')!r}\n"
                f"  expected DR:         {exp.get('designated_requirement')!r}"
            )

    for path in sorted(set(actual) - set(expected)):
        act = actual[path]
        if is_main_bundle_executable(path, act):
            diffs.append(
                f"ADDED main-bundle executable: {path}\n"
                f"  actual Identifier: {act.get('identifier')!r}\n"
                f"  actual DR:         {act.get('designated_requirement')!r}"
            )
        elif baseline_has_team and (_is_adhoc_or_unsigned(act) or not act.get("team_identifier")):
            diffs.append(
                f"ADDED unsigned or ad-hoc binary: {path}\n"
                f"  actual Identifier:     {act.get('identifier')!r}\n"
                f"  actual TeamIdentifier: {act.get('team_identifier')!r}\n"
                f"  actual DR:             {act.get('designated_requirement')!r}"
            )

    for path in sorted(set(expected) & set(actual)):
        exp = expected[path]
        act = actual[path]
        id_changed = exp.get("identifier") != act.get("identifier")
        team_changed = exp.get("team_identifier") != act.get("team_identifier")
        dr_changed = exp.get("designated_requirement") != act.get("designated_requirement")

        if id_changed:
            diffs.append(
                f"CHANGED Identifier at {path}:\n"
                f"  expected: {exp.get('identifier')!r}\n"
                f"  actual:   {act.get('identifier')!r}"
            )
        if team_changed:
            diffs.append(
                f"CHANGED TeamIdentifier at {path}:\n"
                f"  expected: {exp.get('team_identifier')!r}\n"
                f"  actual:   {act.get('team_identifier')!r}"
            )
        if dr_changed:
            diffs.append(
                f"CHANGED DR at {path}:\n"
                f"  expected: {exp.get('designated_requirement')!r}\n"
                f"  actual:   {act.get('designated_requirement')!r}"
            )

        for field in HASH_FIELDS:
            if field in exp and field in act and exp[field] != act[field]:
                if is_python_framework_helper(path) and not (id_changed or team_changed or dr_changed):
                    continue
                diffs.append(
                    f"CHANGED {field} at {path}:\n"
                    f"  expected: {exp[field]!r}\n"
                    f"  actual:   {act[field]!r}"
                )

    return diffs


def _select_changelog_section(text: str, version: str | None = None) -> str:
    """Return the relevant section of CHANGELOG.md (matching *version*, or top section, or full text)."""
    lines = text.splitlines()
    sections: list[tuple[str, list[str]]] = []
    current_heading: str | None = None
    current_lines: list[str] = []
    for line in lines:
        match = _HEADING_RE.match(line)
        if match:
            if current_heading is not None:
                sections.append((current_heading, current_lines))
            current_heading = match.group(1)
            current_lines = []
        elif current_heading is not None:
            current_lines.append(line)
    if current_heading is not None:
        sections.append((current_heading, current_lines))

    if not sections:
        return text

    if version:
        version_pattern = re.compile(rf"(?<![0-9A-Za-z.]){re.escape(version)}(?![0-9A-Za-z.])")
        for heading, body in sections:
            if version_pattern.search(heading):
                return "\n".join(body)

    return "\n".join(sections[0][1])


def changelog_documents_reprompt(
    changelog_path: Path,
    version: str | None = None,
) -> tuple[bool, str]:
    """Verify that *changelog_path* contains a line stating users will be re-prompted."""
    if not changelog_path.is_file():
        return False, f"CHANGELOG file not found: {changelog_path}"
    try:
        text = changelog_path.read_text(encoding="utf-8")
    except OSError as exc:
        return False, f"unable to read CHANGELOG {changelog_path}: {exc}"

    section = _select_changelog_section(text, version=version)
    for line in section.splitlines():
        stripped = line.strip()
        if stripped and _REPROMPT_RE.search(stripped):
            return True, stripped

    scope = f"version {version} section of {changelog_path}" if version else str(changelog_path)
    return (
        False,
        f"{scope} has no line stating that macOS users will be re-prompted for permissions",
    )


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(rendered)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _default_changelog_for_manifest(manifest_path: Path) -> Path:
    resolved = manifest_path.resolve()
    for parent in resolved.parents:
        if (parent / "CHANGELOG.md").is_file() or (parent / "VERSION").is_file():
            return parent / "CHANGELOG.md"
    return Path.cwd() / "CHANGELOG.md"


def _detect_app_version(app_path: Path | None) -> str | None:
    if app_path is None:
        return None
    version_file = app_path / "Contents" / "Resources" / "VERSION"
    if version_file.is_file():
        text = version_file.read_text(encoding="utf-8").strip()
        return text or None
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate or verify a macOS code-signing identity manifest for Beamer.app."
    )
    parser.add_argument(
        "app",
        nargs="?",
        type=Path,
        help="Path to a signed Beamer.app bundle.",
    )
    parser.add_argument(
        "--check",
        metavar="MANIFEST",
        type=Path,
        help="Compare the app against a committed identity manifest JSON and fail on drift.",
    )
    parser.add_argument(
        "--update-manifest",
        metavar="MANIFEST",
        type=Path,
        help="Update the committed manifest JSON (requires a CHANGELOG re-prompt line).",
    )
    parser.add_argument(
        "--changelog",
        type=Path,
        help="Path to CHANGELOG.md verified by --update-manifest (default: repo CHANGELOG.md).",
    )
    parser.add_argument(
        "--actual-manifest",
        type=Path,
        help="Read the actual manifest from JSON instead of scanning an app bundle.",
    )
    parser.add_argument(
        "--version",
        help="Version string used when checking the CHANGELOG section for --update-manifest.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Write the generated manifest JSON to a file instead of stdout.",
    )
    args = parser.parse_args(argv)

    if args.check and args.update_manifest:
        parser.error("--check and --update-manifest are mutually exclusive")
    if args.actual_manifest is None and args.app is None:
        parser.error("an app bundle path or --actual-manifest is required")
    if args.actual_manifest is not None and args.app is not None:
        parser.error("pass either an app bundle path or --actual-manifest, not both")

    try:
        if args.actual_manifest is not None:
            actual = _read_json(args.actual_manifest)
        else:
            actual = build_manifest(args.app)
    except Exception as exc:
        print(f"mac_identity_manifest: {exc}", file=sys.stderr)
        return 1

    if args.check is not None:
        try:
            expected = _read_json(args.check)
            diffs = compare_manifests(expected, actual)
        except Exception as exc:
            print(f"mac_identity_manifest: {exc}", file=sys.stderr)
            return 1
        if diffs:
            print(
                f"mac_identity_manifest: FAILED ({len(diffs)} difference(s) against {args.check}):",
                file=sys.stderr,
            )
            for diff in diffs:
                print(diff, file=sys.stderr)
            print(
                "Changing a macOS signing Identifier or Designated Requirement resets user TCC "
                "permissions. If this change is intended, add a line to CHANGELOG.md noting that "
                "users will be re-prompted and run with --update-manifest.",
                file=sys.stderr,
            )
            return 1
        entry_count = len(actual["entries"] if isinstance(actual, dict) else actual)
        print(f"mac_identity_manifest: OK ({entry_count} entries match {args.check})")
        return 0

    if args.update_manifest is not None:
        changelog = args.changelog or _default_changelog_for_manifest(args.update_manifest)
        version = args.version or _detect_app_version(args.app)
        ok, detail = changelog_documents_reprompt(changelog, version=version)
        if not ok:
            print(
                f"mac_identity_manifest: refusing --update-manifest: {detail}",
                file=sys.stderr,
            )
            return 1
        if not isinstance(actual, dict) or "entries" not in actual:
            actual = {"schema_version": SCHEMA_VERSION, "entries": actual}
        _write_json_atomic(args.update_manifest, actual)
        print(
            f"mac_identity_manifest: updated {args.update_manifest} "
            f"(CHANGELOG notice verified: {detail})"
        )
        return 0

    if args.output is not None:
        if not isinstance(actual, dict) or "entries" not in actual:
            actual = {"schema_version": SCHEMA_VERSION, "entries": actual}
        _write_json_atomic(args.output, actual)
        return 0

    sys.stdout.write(json.dumps(actual, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
