#!/usr/bin/env python3
"""Check a plist string value without converting it through shell output."""

import plistlib
import sys
from pathlib import Path


def main(arguments):
    if len(arguments) != 4 or arguments[0] != "equals":
        print("usage: plist_check.py equals <plist> <key> <expected>", file=sys.stderr)
        return 2

    _, plist_path, key, expected = arguments
    try:
        with Path(plist_path).open("rb") as source:
            metadata = plistlib.load(source)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return 1

    actual = metadata.get(key) if isinstance(metadata, dict) else None
    return 0 if type(actual) is str and actual == expected else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
