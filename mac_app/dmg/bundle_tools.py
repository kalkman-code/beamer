"""Build-time packaging checks; never import or execute bundled native code."""

import argparse
import compileall
import importlib.util
from pathlib import Path
import plistlib
import re
import subprocess
import sys
from xml.parsers.expat import ExpatError
import zipfile


FLOORS = {"x86_64": (10, 15, 0), "arm64": (11, 0, 0)}
MACH_MAGICS = {
    b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
    b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
}
RUNTIME_GATED_NATIVE_TARGETS = {
    # MacAudioAdapter checks the host version before it starts this process-tap helper.
    "Contents/MacOS/beamer-audio": (14, 2, 0),
}


def minimum_macos(output):
    targets = []
    for block in re.split(r"(?m)^Load command \d+\s*$", output):
        if re.search(r"\bcmd LC_VERSION_MIN_MACOSX\b", block):
            match = re.search(r"(?m)^\s*version (\d+(?:\.\d+){0,2})\s*$", block)
        elif re.search(r"\bcmd LC_BUILD_VERSION\b", block):
            if not re.search(r"(?m)^\s*platform (?:1|MACOS)\s*$", block):
                raise ValueError("non-macOS build platform")
            match = re.search(r"(?m)^\s*minos (\d+(?:\.\d+){0,2})\s*$", block)
        else:
            continue
        if match is None:
            raise ValueError("unreadable macOS deployment target")
        parts = tuple(int(part) for part in match[1].split("."))
        targets.append(parts + (0,) * (3 - len(parts)))
    if not targets:
        raise ValueError("missing macOS deployment target")
    return max(targets)


def command_output(command):
    return subprocess.run(command, check=True, text=True, capture_output=True).stdout


def version_text(version):
    return ".".join(map(str, version))


def bundle_floors(app):
    info = Path(app) / "Contents" / "Info.plist"
    if not info.is_file():
        return FLOORS
    with info.open("rb") as source:
        plist = plistlib.load(source)
    minimum = plist.get("LSMinimumSystemVersion")
    by_architecture = plist.get("LSMinimumSystemVersionByArchitecture", {})
    if not isinstance(by_architecture, dict):
        raise ValueError("LSMinimumSystemVersionByArchitecture must be a dictionary")
    floors = {}
    for arch in FLOORS:
        value = by_architecture.get(arch, minimum)
        if not isinstance(value, str) or not re.fullmatch(r"\d+(?:\.\d+){0,2}", value):
            raise ValueError(f"missing or invalid {arch} minimum in Contents/Info.plist")
        parts = tuple(int(part) for part in value.split("."))
        floors[arch] = parts + (0,) * (3 - len(parts))
    return floors


def audit_bundle(app):
    app = Path(app).resolve()
    errors = []
    count = 0
    try:
        floors = bundle_floors(app)
    except (OSError, ValueError, plistlib.InvalidFileException) as error:
        floors = FLOORS
        errors.append(f"cannot read bundle minimum from Contents/Info.plist: {error}")
    for path in sorted(app.rglob("*")):
        if path.is_symlink():
            if not path.resolve().is_relative_to(app):
                errors.append(f"{path.relative_to(app).as_posix()}: symlink escapes the bundle; native compatibility cannot be verified")
            continue
        if not path.is_file():
            continue
        name = path.relative_to(app).as_posix()
        with path.open("rb") as source:
            magic = source.read(4)
        if magic not in MACH_MAGICS:
            if path.suffix == ".zip":
                with zipfile.ZipFile(path) as archive:
                    for member in archive.infolist():
                        with archive.open(member) as source:
                            if source.read(4) in MACH_MAGICS:
                                errors.append(f"{name}:{member.filename}: unpack native code for auditing and signing")
            continue
        count += 1
        try:
            archs = command_output(["lipo", "-archs", str(path)]).split()
            for arch in floors.keys() - set(archs):
                errors.append(f"{name}: missing {arch} (universal2 is required)")
            for arch in archs:
                if arch not in floors:
                    errors.append(f"{name}: unsupported native architecture {arch}")
                    continue
                try:
                    target = minimum_macos(command_output(["otool", "-arch", arch, "-l", str(path)]))
                    permitted_floor = max(floors[arch], RUNTIME_GATED_NATIVE_TARGETS.get(name, floors[arch]))
                    if target > permitted_floor:
                        errors.append(f"{name}: {arch} needs macOS {version_text(target)}, above target {version_text(floors[arch])}")
                except (ValueError, subprocess.CalledProcessError) as error:
                    errors.append(f"{name}: {arch}: cannot verify deployment target: {error}")
        except subprocess.CalledProcessError as error:
            errors.append(f"{name}: cannot inspect architectures: {error}")
    if not count:
        errors.append("no Mach-O files found in the bundle")
    return count, errors


def compile_relative_bytecode(resources):
    resources = Path(resources).resolve()
    # stripdir avoids compileall's version-dependent normalisation of a relative ddir.
    return compileall.compile_dir(str(resources), stripdir=str(resources), force=True, quiet=1)


def foreign_bytecode(app):
    """Every compiled module in the bundle that the bundled Python would refuse to load: a .pyc
    written by another Python carries another magic number, and zipimport raises ImportError for
    it only when something first imports the module. Checking every header catches a mismatch
    before launch, even when the import would happen later."""
    app = Path(app)
    wanted = importlib.util.MAGIC_NUMBER
    found = []
    for archive_path in sorted(app.rglob("*.zip")):
        try:
            with zipfile.ZipFile(archive_path) as archive:
                for member in archive.infolist():
                    if member.filename.endswith(".pyc"):
                        with archive.open(member) as source:
                            if source.read(4) != wanted:
                                found.append(f"{archive_path.relative_to(app).as_posix()}:{member.filename}")
        except zipfile.BadZipFile:
            continue
    for path in sorted(app.rglob("*.pyc")):
        with path.open("rb") as source:
            if source.read(4) != wanted:
                found.append(path.relative_to(app).as_posix())
    return found


def library_validation_disabled(data):
    # Older codesign can prefix the XML plist with its binary entitlement-blob header.
    start = data.find(b"<?xml")
    if start < 0:
        start = data.find(b"<plist")
    end = data.find(b"</plist>", start)
    if start < 0 or end < 0:
        return False
    try:
        entitlements = plistlib.loads(data[start:end + len(b"</plist>")])
    except (ValueError, plistlib.InvalidFileException, ExpatError):
        return False
    return isinstance(entitlements, dict) and entitlements.get("com.apple.security.cs.disable-library-validation") is True


def signature_disables_library_validation(binary, architecture=None):
    # New codesign defaults to a display-only format; Catalina predates --xml and emits XML.
    command = ["codesign", "-d", "--entitlements", "-"]
    if architecture is not None:
        command += ["--architecture", architecture]
    for options in (("--xml",), ()):
        try:
            result = subprocess.run([*command, *options, str(binary)],
                                    check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            continue
        return library_validation_disabled(result.stdout)
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("native-targets", "bytecode", "bytecode-magic", "entitlement-enabled"))
    parser.add_argument("--architecture")
    parser.add_argument("path", nargs="?", type=Path)
    args = parser.parse_args()
    if args.operation == "entitlement-enabled":
        enabled = (signature_disables_library_validation(args.path, args.architecture) if args.path is not None
                   else library_validation_disabled(sys.stdin.buffer.read()))
        return 0 if enabled else 1
    if args.path is None or not args.path.is_dir():
        parser.error("an existing bundle or resources directory is required")
    if args.operation == "bytecode":
        return 0 if compile_relative_bytecode(args.path) else 1
    if args.operation == "bytecode-magic":
        foreign = foreign_bytecode(args.path)
        for name in foreign:
            print(f"compiled by another Python, so the bundle cannot import it: {name}", file=sys.stderr)
        return 1 if foreign else 0
    count, errors = audit_bundle(args.path)
    if errors:
        print("Native bundle compatibility check failed:", file=sys.stderr)
        for error in errors:
            print(f"  {error}", file=sys.stderr)
        print("Use universal2 native code whose deployment target does not exceed the bundle minimum in Contents/Info.plist.", file=sys.stderr)
        return 1
    floors = bundle_floors(args.path)
    targets = ", ".join(f"{arch} {version_text(floors[arch])}" for arch in FLOORS)
    print(f"{count} Mach-O files: all universal2; deployment targets <= {targets}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
