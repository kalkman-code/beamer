"""Rebuild packaging/linux/libei_symbols.json: the libei symbols each native Linux target's oldest
system libei exports, read from the distribution's own binary packages.

core/tests/test_libei_distro_symbols.py checks every symbol win_app/libei.py binds against this
table. When packages.py gains a target, add its release packages to TARGETS here and run it; run it
also to re-prove the table:

    python3 -I tools/libei_symbols.py            (needs curl, bsdtar and an ELF-aware nm; on macOS
                                                  NM="$(xcrun -f llvm-nm)")

Each target names its release repository, not its updates, because the release build is the oldest
libei a user of that release can have. The packages are downloaded over authenticated HTTPS
(including redirects) to a temporary folder, hashed,
unpacked with bsdtar and read with `nm -D --defined-only`; every architecture must export the same
set. A Debian package's own symbols file must agree with the binary."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "packaging" / "linux" / "libei_symbols.json"
FEDORA = "https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Everything"
TARGETS = {
    "ubuntu-24.04": {
        "libei": "1.2.1-1",
        "repository": "Ubuntu noble main, release pocket (noble-updates and noble-security carried no libei1)",
        "packages": {
            "x86_64": "https://archive.ubuntu.com/ubuntu/pool/main/libe/libei/libei1_1.2.1-1_amd64.deb",
            "aarch64": "https://ports.ubuntu.com/ubuntu-ports/pool/main/libe/libei/libei1_1.2.1-1_arm64.deb",
        },
    },
    "fedora-44": {
        "libei": "1.5.0-2.fc44",
        "repository": "Fedora 44 Everything, release tree (not updates)",
        "packages": {
            "x86_64": f"{FEDORA}/x86_64/os/Packages/l/libei-1.5.0-2.fc44.x86_64.rpm",
            "aarch64": f"{FEDORA}/aarch64/os/Packages/l/libei-1.5.0-2.fc44.aarch64.rpm",
        },
    },
}


def exports(package: Path, work: Path, nm: str) -> list:
    work.mkdir()
    subprocess.run(["bsdtar", "-xf", str(package), "-C", str(work)], check=True)
    debian_symbols = None
    if package.suffix == ".deb":
        data = next(work.glob("data.tar.*"))
        subprocess.run(["bsdtar", "-xf", str(data), "-C", str(work)], check=True)
        control = next(work.glob("control.tar.*"))
        text = subprocess.run(["bsdtar", "-xOf", str(control), "./symbols"], check=True,
                              capture_output=True, text=True).stdout
        debian_symbols = sorted(set(re.findall(r"^ (ei_\w+)@Base ", text, re.MULTILINE)))
    library = next(path for path in work.rglob("libei.so.1.*") if path.is_file() and not path.is_symlink())
    listing = subprocess.run([nm, "-D", "--defined-only", str(library)], check=True,
                             capture_output=True, text=True).stdout
    # A versioned export prints as name@@VERSION; ctypes looks it up by name.
    names = {line.split()[-1].split("@")[0] for line in listing.splitlines() if line.split()}
    found = sorted(name for name in names if name.startswith("ei_"))
    if debian_symbols is not None and debian_symbols != found:
        raise SystemExit(f"{package.name}: its symbols file disagrees with the library's exports")
    return found


def main() -> None:
    nm = os.environ.get("NM", "nm")
    table = {"_about": ("The libei symbols the oldest system libei of each native Linux target (packages.py "
                        "SUPPORTED_TARGETS) exports; core/tests/test_libei_distro_symbols.py checks libei.py against it."),
             "checked": time.strftime("%d-%m-%Y"),
             "method": "tools/libei_symbols.py: HTTPS-only fetches; nm -D --defined-only on each package's libei.so.1", "targets": {}}
    with tempfile.TemporaryDirectory() as temporary:
        for target, spec in TARGETS.items():
            row = {"libei": spec["libei"], "repository": spec["repository"], "packages": {}}
            sets = {}
            for arch, url in spec["packages"].items():
                if not url.startswith("https://"):
                    raise ValueError(f"{target}/{arch}: package source must use HTTPS")
                package = Path(temporary) / url.rsplit("/", 1)[1]
                subprocess.run(["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                                "-o", str(package), url], check=True)
                row["packages"][arch] = {"url": url, "sha256": hashlib.sha256(package.read_bytes()).hexdigest()}
                sets[arch] = exports(package, Path(temporary) / f"x-{package.name}", nm)
            if len({tuple(found) for found in sets.values()}) != 1:
                raise SystemExit(f"{target}: architectures export different libei symbols")
            row["exports"] = next(iter(sets.values()))
            table["targets"][target] = row
    TABLE.write_text(json.dumps(table, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {TABLE.relative_to(ROOT)}: " + ", ".join(f"{name} {len(row['exports'])}" for name, row in table["targets"].items()))


if __name__ == "__main__":
    sys.exit(main())
