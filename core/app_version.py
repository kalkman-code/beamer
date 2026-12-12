import os
import sys
from pathlib import Path


def read_app_version() -> str:
    resource_root = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", None) == "macosx_app":
        resource_root = os.environ.get("RESOURCEPATH")
    # A global __file__ read makes py2app copy all of core, including its tests.
    root = Path(resource_root) if resource_root else Path(__spec__.origin).resolve().parents[1]
    try:
        return (root / "VERSION").read_text(encoding="utf-8").strip() or "unknown"
    except (OSError, UnicodeError):
        return "unknown"
