
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORE_TESTS = ROOT / "core" / "tests"
PARTS = 12


def names():
    return sorted(path.name for path in CORE_TESTS.glob("test*.py"))


def part_names(number):
    if not 1 <= number <= PARTS:
        raise ValueError(f"core tests have parts 1 to {PARTS}, not {number}")
    return names()[number - 1::PARTS]


def load(loader, number):
    suite = unittest.TestSuite()
    for name in part_names(number):
        suite.addTests(loader.discover(str(CORE_TESTS), pattern=name, top_level_dir=str(ROOT)))
    while str(ROOT) in sys.path:
        sys.path.remove(str(ROOT))
    sys.path.append(str(ROOT))
    return suite
