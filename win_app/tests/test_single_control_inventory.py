"""Fail when any real page or selected row state opens to one logical control."""

import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT / "win_app/tests"), str(ROOT)]


class SingleControlInventoryTests(unittest.TestCase):
    def test_failed_inventory_closes_its_library_before_temporary_cleanup(self):
        spec = importlib.util.spec_from_file_location("onerow_qt_inventory", ROOT / "tools/onerow_qt_inventory.py")
        inventory = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inventory)
        with tempfile.TemporaryDirectory(prefix="beamer-onerow-failure-") as folder:
            def fail_inventory(*_args):
                from core import feature_flags
                if feature_flags.BEAM_ENABLED:
                    self.assertTrue((Path(folder) / "fixture-0/beam-library.execution.sqlite").is_file())
                raise AssertionError("synthetic inventory failure")

            # Grouped pages have no register rows, so the first inventory assertion
            # reached is the Grouped row check rather than the register's inline check.
            with patch.object(sys, "argv", ["onerow_qt_inventory.py", folder, "--assert-inline"]), \
                    patch.object(inventory, "assert_inline_control", side_effect=fail_inventory), \
                    patch.object(inventory, "assert_grouped_row", side_effect=fail_inventory):
                with self.assertRaisesRegex(AssertionError, "^synthetic inventory failure$"):
                    inventory.main()
        self.assertFalse(Path(folder).exists())

    def test_every_real_page_row_and_state_has_no_single_control_disclosure(self):
        spec = importlib.util.spec_from_file_location("onerow_qt_inventory", ROOT / "tools/onerow_qt_inventory.py")
        inventory = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inventory)
        output = os.environ.get("ONEROW_INVENTORY_OUTPUT")
        with tempfile.TemporaryDirectory(prefix="beamer-onerow-inventory-") as folder:
            target = Path(output or folder)
            with patch.object(sys, "argv", ["onerow_qt_inventory.py", str(target),
                                            "--assert-inline", "--walk-choices"]):
                inventory.main()
            report = json.loads((target / "inventory.json").read_text(encoding="utf-8"))
            self.assertTrue(report["rows"] or any(page["grouped_rows"] for page in report["plain_pages"]),
                            "inventory walked no rows")


if __name__ == "__main__":
    unittest.main()
