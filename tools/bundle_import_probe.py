"""build_dmg.sh runs this with the bundle's own python to prove every app module in the bundle
imports, including the launch script itself. runtime_probe.py imports a fixed list; a module the
launch needs but py2app left out (a "Launch error. See the py2app website" dialog for the user) only
shows up here. Nothing from the source tree goes on sys.path: --source-root is read for file names
only, so the probe knows which bundled modules are Beamer's own rather than the stdlib's."""
import argparse
import importlib
import importlib.util
import os
import sys
import traceback
from pathlib import Path

# Modules the launch script reaches through a plain import; missing any of them is a launch error.
REQUIRED = ("tokens", "hardware_mac", "awdl_mac", "bridge", "config")
# Source files that are build tooling, never part of the app.
SKIP = {"setup", "conftest"}


def source_modules(root: Path) -> list[str]:
    names = set()
    for path in (root / "mac_app").glob("*.py"):
        names.add(path.stem)
    for path in (root / "core").glob("*.py"):
        if path.stem != "__init__":
            names.add(f"core.{path.stem}")
    for path in root.glob("*.py"):
        names.add(path.stem)
    return sorted(name for name in names if name.split(".")[-1] not in SKIP and not name.startswith("test_"))


def in_bundle(name: str) -> bool:
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        return False
    return spec is not None and ".app/" in str(spec.origin or "")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-arch", default="")
    parser.add_argument("--source-root", required=True, type=Path)
    args = parser.parse_args()

    resources = Path(os.environ.get("RESOURCEPATH") or Path(sys.executable).resolve().parents[1] / "Resources")
    failures = []

    missing = [name for name in REQUIRED if not in_bundle(name)]
    for name in missing:
        failures.append(f"{name}: not in the bundle")

    # The launch script, exactly as py2app runs it, but without calling main().
    script = resources / "kvm_bridge_app.py"
    try:
        spec = importlib.util.spec_from_file_location("kvm_bridge_app", script)
        assert spec is not None and spec.loader is not None, script
        module = importlib.util.module_from_spec(spec)
        sys.modules["kvm_bridge_app"] = module
        spec.loader.exec_module(module)
    except BaseException:
        failures.append(f"{script.name}:\n{traceback.format_exc()}")

    imported = 0
    for name in source_modules(args.source_root):
        if name == "kvm_bridge_app" or name in missing or not in_bundle(name):
            continue
        try:
            module = importlib.import_module(name)
        except BaseException:
            failures.append(f"{name}:\n{traceback.format_exc()}")
            continue
        if ".app/" not in str(getattr(module, "__file__", "")):
            failures.append(f"{name}: imported from outside the bundle ({module.__file__})")
        imported += 1

    if failures:
        print("Bundle import probe: FAIL", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1
    print(f"Bundle import probe: PASS (launch script and {imported} app modules)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
