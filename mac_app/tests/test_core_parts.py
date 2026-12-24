"""Every core test module runs in exactly one part."""

import importlib
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
sys.path.append(str(TESTS))

import core_parts


class CoreParts(unittest.TestCase):
    def test_the_part_modules_load_every_core_module_once(self):
        modules = sorted(TESTS.glob("test_core_[0-9]*.py"))
        self.assertEqual(len(modules), core_parts.PARTS)
        loaded = Counter()
        for path in modules:
            module = importlib.import_module(path.stem)
            loader = mock.Mock()
            loader.discover.return_value = []
            module.load_tests(loader, None, None)
            loaded.update(call.kwargs["pattern"] for call in loader.discover.call_args_list)
        on_disk = {path.name for path in core_parts.CORE_TESTS.glob("test*.py")}
        self.assertGreater(len(on_disk), 500)
        self.assertEqual(set(loaded), on_disk)
        self.assertEqual(set(loaded.values()), {1})

    def test_no_part_holds_more_than_its_share(self):
        sizes = [len(core_parts.part_names(number)) for number in range(1, core_parts.PARTS + 1)]
        self.assertLessEqual(max(sizes) - min(sizes), 1)

    def test_an_unknown_part_is_refused(self):
        for number in (0, core_parts.PARTS + 1):
            with self.assertRaises(ValueError):
                core_parts.part_names(number)


if __name__ == "__main__":
    unittest.main()
