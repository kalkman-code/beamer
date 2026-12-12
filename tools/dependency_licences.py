#!/usr/bin/env python3
"""Print the installed dependency closure and licence metadata for this platform's build."""

from __future__ import annotations

import argparse
import importlib.metadata as metadata
import re
import sys
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement


ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = {
    "mac": ROOT / "mac_app" / "requirements-mac.txt",
    "windows": ROOT / "win_app" / "requirements-win.txt",
    "linux": ROOT / "win_app" / "requirements-linux.txt",
}


def platform_name() -> str:
    if sys.platform == "darwin":
        return "mac"
    if sys.platform == "win32":
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    raise RuntimeError(f"Unsupported build platform: {sys.platform}")


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def root_names(path: Path) -> list[str]:
    names = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-"):
            raise ValueError("Requirement file options and includes are not supported")
        names.append(line)
    return names


def installed_distributions() -> dict[str, metadata.Distribution]:
    installed = {}
    # Discovery follows sys.path. The venv's first match shadows a system copy.
    for dist in metadata.distributions():
        if dist.metadata.get("Name"):
            installed.setdefault(canonical(dist.metadata["Name"]), dist)
    return installed


def dependency_closure(roots: list[str], installed: dict[str, metadata.Distribution]) -> list[metadata.Distribution]:
    environment = default_environment()
    pending = [(Requirement(root), {""}) for root in roots]
    found: dict[str, metadata.Distribution] = {}
    visited = {}
    missing = []

    while pending:
        requirement, parent_extras = pending.pop()
        if requirement.marker and not any(requirement.marker.evaluate(dict(environment, extra=extra))
                                           for extra in parent_extras):
            continue
        name = requirement.name
        key = canonical(name)
        dist = installed.get(key)
        if dist is None:
            missing.append(name)
            continue
        if requirement.url:
            raise RuntimeError(f"Cannot verify direct URL requirement identity: {name}")
        if not requirement.specifier.contains(dist.version, prereleases=True):
            raise RuntimeError(f"Installed {name} {dist.version} does not satisfy {requirement.specifier}")
        extras = visited.get(key, set()) | requirement.extras | {""}
        if key in visited and extras == visited[key]:
            continue
        visited[key] = extras
        found[key] = dist
        for raw in dist.metadata.get_all("Requires-Dist", []):
            pending.append((Requirement(raw), extras))

    if missing:
        missing_names = ", ".join(sorted(set(missing), key=str.lower))
        raise RuntimeError(f"Build environment is missing required dependencies: {missing_names}")
    return sorted(found.values(), key=lambda dist: canonical(dist.metadata["Name"]))


def licence(dist: metadata.Distribution) -> str:
    value = dist.metadata.get("License-Expression") or dist.metadata.get("License")
    if not value:
        classifiers = [
            item.removeprefix("License :: ")
            for item in dist.metadata.get_all("Classifier", [])
            if item.startswith("License :: ")
        ]
        value = "; ".join(classifiers) if classifiers else "UNSPECIFIED"
    return " ".join(value.split())


def inventory(distributions):
    rows = []
    for dist in distributions:
        value = licence(dist)
        if value == "UNSPECIFIED":
            raise RuntimeError(f"No licence metadata for {dist.metadata['Name']}")
        rows.append(f"{dist.metadata['Name']}\t{dist.version}\t{value}")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=sorted(REQUIREMENTS), help="defaults to this host platform")
    parser.add_argument("--requirements", type=Path, help="explicit build-specific root requirements")
    args = parser.parse_args()
    selected = args.platform or platform_name()
    if selected != platform_name():
        parser.error(f"{selected} inventory must run in a {selected} build environment")

    requirements = args.requirements or REQUIREMENTS[selected]
    try:
        distributions = dependency_closure(root_names(requirements) + ["packaging"], installed_distributions())
        rows = inventory(distributions)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"dependency inventory failed: {exc}", file=sys.stderr)
        return 1

    print(f"Platform: {selected}")
    print(f"Requirements: {requirements.name}")
    print("Package\tVersion\tLicence metadata")
    for row in rows:
        print(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
