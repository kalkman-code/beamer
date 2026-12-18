"""The heading role must not need the macOS 26 SDK constant (1.6.0 crashed at launch on macOS 13 to 15)."""
import re
import unittest
from pathlib import Path
from types import SimpleNamespace

import macos_compat

APP = Path(__file__).resolve().parents[1]


class HeadingRoleTests(unittest.TestCase):
    def test_uses_the_sdk_constant_when_the_os_has_it(self):
        self.assertEqual(macos_compat.heading_role(SimpleNamespace(NSAccessibilityHeadingRole="AXHeading26")),
                         "AXHeading26")

    def test_older_macos_without_the_constant_gets_the_ax_role_string(self):
        self.assertEqual(macos_compat.heading_role(SimpleNamespace()), "AXHeading")

    def test_no_source_file_reads_the_constant_straight_from_appkit(self):
        offenders = [str(path.relative_to(APP)) for folder in (APP, APP / "tests", APP / "tap-plans")
                     for path in sorted(folder.glob("*.py"))
                     if re.search(r"\bAppKit\.NSAccessibilityHeadingRole\b", path.read_text(encoding="utf-8"))]
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
