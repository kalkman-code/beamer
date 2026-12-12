"""Render a private AUR source job from committed source with a real checksum."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import subprocess

import packages


def render(output):
    if not output.is_absolute() or output.exists():
        raise ValueError("Choose a new absolute source-job directory")
    version = packages._version((packages.ROOT / "VERSION").read_text().strip())
    arch_version = version.replace("-", "_").replace("~", "_")
    sha = subprocess.check_output(["git", "-C", str(packages.ROOT), "rev-parse", "HEAD"], text=True).strip()
    if subprocess.check_output(["git", "-C", str(packages.ROOT), "status", "--porcelain", "--untracked-files=no"], text=True):
        raise ValueError("Commit the source before rendering recipes")
    output.mkdir(parents=True)
    (output / ".beamer-linux-source-job").write_text(sha + "\n")
    archive = output / f"beamer-{arch_version}.tar.gz"
    with archive.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as compressed:
            result = subprocess.run(["git", "-C", str(packages.ROOT), "archive", "--format=tar",
                f"--prefix=beamer-{arch_version}/", sha, "core", "beamerd", "win_app", "tools", "packaging",
                "flatpak", "native", "locales", "VERSION", "LICENSE", "Beamer.svg",
                "THIRD-PARTY-NOTICES.md", "uk.co.kalkman.beamer.json", "flake.nix", "flake.lock"], stdout=subprocess.PIPE, check=True)
            compressed.write(result.stdout)
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    template = (packages.ROOT / "packaging/linux/PKGBUILD.in").read_text()
    (output / "PKGBUILD").write_text(template.replace("@VERSION@", arch_version).replace("@SHA256@", digest))
    receipt = {"sourceSHA": sha, "version": version, "archive": archive.name, "sha256": digest,
               "privateQualification": True}
    (output / "source.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    render(parser.parse_args().output)
