"""Part 12 of core/'s own tests."""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))

from core_parts import load


def load_tests(loader, tests, pattern):
    return load(loader, 12)
