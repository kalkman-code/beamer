"""Build a distro-local frozen package; private qualification never changes release flags."""

import argparse
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

import packages


def build(args):
    if not sys.platform.startswith("linux"):
        raise ValueError("Native packages must be built on their target Linux distribution")
    distro = platform.freedesktop_os_release()
    target = {"deb": ("ubuntu", "24.04", "ubuntu-24.04"),
              "rpm": ("fedora", "44", "fedora-44")}[args.format]
    if (distro.get("ID"), distro.get("VERSION_ID")) != target[:2]:
        raise ValueError(f"Build {args.format} on {target[2]}, including in a disposable container")
    arch = platform.machine()
    packages.target_metadata(target[2], arch)
    output = args.output
    if not output.is_absolute() or output.exists():
        raise ValueError("Choose a new absolute output directory")
    version = packages._version((packages.ROOT / "VERSION").read_text().strip())
    source = subprocess.check_output(["git", "-C", str(packages.ROOT), "rev-parse", "HEAD"], text=True).strip()
    build_count = int(subprocess.check_output(["git", "-C", str(packages.ROOT), "rev-list", "--count", "HEAD"],
                                              text=True).strip())
    if subprocess.check_output(["git", "-C", str(packages.ROOT), "status", "--porcelain", "--untracked-files=no"], text=True):
        raise ValueError("Commit the source before building native packages")
    with packages.private_test_build() if args.private_test else nullcontext():
        packages._require_enabled()
        output.mkdir(parents=True)
        (output / ".beamer-linux-native-build").write_text(source + "\n")
        native = output / "native"
        assets = output / "native-assets"
        subprocess.run(["cmake", "-S", str(packages.ROOT / "native/headless_viewer_linux"),
                        "-B", str(native), "-DCMAKE_BUILD_TYPE=Release"], check=True)
        subprocess.run(["cmake", "--build", str(native), "--parallel", "2"], check=True)
        assets.mkdir()
        cache = subprocess.check_output(["/sbin/ldconfig", "-p"], text=True)
        opus = [Path(line.split("=>", 1)[1].strip()) for line in cache.splitlines()
                if line.strip().startswith("libopus.so.0 ") and "=>" in line]
        if len(opus) != 1:
            raise ValueError("Expected exactly one target libopus.so.0")
        shutil.copy2(opus[0], assets / "libopus.so.0")
        os.environ["BEAMER_LINUX_OPUS_LIBRARY"] = str(assets / "libopus.so.0")
        os.environ["BEAMER_LINUX_HEADLESS_VIEWER"] = str(native / "libheadless-viewer.so")
        inventory = output / "dependency-licences.txt"
        with inventory.open("w") as stream:
            subprocess.run([sys.executable, str(packages.ROOT / "tools/dependency_licences.py"),
                            "--platform", "linux"], stdout=stream, check=True)
        # Keep the qualification context in this process while the spec imports packages.
        from PyInstaller.__main__ import run
        run([str(packages.ROOT / "packaging/linux/beamer.spec"), "--noconfirm",
             "--distpath", str(output / "dist"), "--workpath", str(output / "freeze")])
        package_dir = packages.create_job_output(output / "package")
        stage = packages.stage_package(output / "dist/Beamer", package_dir, version, target[2], arch,
                                       licence_inventory=inventory,
                                       source_receipt={"source_sha": source, "build_count": build_count})
        suffix = "-private" if args.private_test else ""
        package = packages.run_packager(args.format, stage,
            package_dir / f"beamer-{version}{suffix}.{arch}.{args.format}")
        with package.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        receipt = {"sourceSHA": source, "frozenSourceSHA": source, "buildCount": build_count,
                   "version": version, "distro": target[2], "arch": arch,
                   "privateQualification": args.private_test, "package": str(package),
                   "sha256": digest}
        (output / "build.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", required=True, choices=("deb", "rpm"))
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--private-test", action="store_true")
    build(parser.parse_args())


if __name__ == "__main__":
    main()
