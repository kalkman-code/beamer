"""Select DiagnosticReports files attributable to the Beamer app bundle."""

import argparse
import json
import os
from pathlib import Path
import plistlib
import re


KNOWN_BEAMER_PROCESSES = {"beamer", "beamer-audio"}
REPORT_SUFFIXES = {".ips", ".crash", ".hang", ".diag"}


def bundle_process_names(bundle):
    """Return the app executable and bundled helper names, case-insensitively."""
    bundle = Path(bundle).resolve()
    names = set(KNOWN_BEAMER_PROCESSES)
    info = bundle / "Contents" / "Info.plist"
    try:
        with info.open("rb") as source:
            executable = plistlib.load(source).get("CFBundleExecutable")
        if isinstance(executable, str) and executable:
            names.add(executable.casefold())
    except (OSError, ValueError, plistlib.InvalidFileException):
        pass

    # Helper executables may live under Helpers or alongside the main executable.
    for directory in (bundle / "Contents" / "Helpers", bundle / "Contents" / "MacOS"):
        if not directory.is_dir():
            continue
        for candidate in directory.iterdir():
            if candidate.is_file() and os.access(candidate, os.X_OK):
                names.add(candidate.name.casefold())
    return names


def _metadata(data):
    """Read common fields from modern .ips JSON or legacy text crash reports."""
    values = []
    try:
        document = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError):
        document = None

    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key.casefold() in {"procname", "processname", "process"} and isinstance(item, str):
                    values.append(("name", item))
                elif key.casefold() in {"procpath", "executablepath"} and isinstance(item, str):
                    values.append(("path", item))
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    if document is not None:
        visit(document)
    else:
        for match in re.finditer(r"(?m)^Process:\s*(.*?)\s*(?:\[\d+\])?\s*$", data):
            values.append(("name", match.group(1)))
        for match in re.finditer(r"(?m)^Path:\s*(.*?)\s*$", data):
            values.append(("path", match.group(1)))
    return values


def is_beamer_report(report, bundle):
    """Whether a report identifies Beamer or an executable inside its bundle."""
    report = Path(report)
    bundle = Path(bundle).resolve()
    names = bundle_process_names(bundle)
    try:
        content = report.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    for kind, value in _metadata(content):
        if kind == "name" and value.strip().casefold() in names:
            return True
        if kind == "path":
            executable = Path(value.strip())
            try:
                if executable.resolve().is_relative_to(bundle):
                    return True
            except (OSError, RuntimeError):
                continue
    return False


def beamer_reports(directory, bundle):
    """List Beamer crash reports currently present in a DiagnosticReports folder."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    return sorted(
        path.name for path in directory.iterdir()
        if path.is_file() and path.suffix.casefold() in REPORT_SUFFIXES
        and is_beamer_report(path, bundle)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True)
    parser.add_argument("directory")
    args = parser.parse_args()
    for report in beamer_reports(args.directory, args.bundle):
        print(report)


if __name__ == "__main__":
    main()
