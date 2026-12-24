"""Run one Qt unittest module in an isolated offscreen process."""

import os
from pathlib import Path
import sys
import unittest


def main():
    # Qt can select a native platform from the environment before the first widget.
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    if sys.platform == "darwin":
        # Portability tests can traverse shared code with optional Mac adapters.
        # Make PyObjC's AppKit entry points unavailable before loading those tests.
        for name in ("AppKit", "Cocoa"):
            if sys.modules.get(name) is not None:
                raise RuntimeError(f"{name} was loaded before Qt test setup")
            sys.modules[name] = None

    tests = Path(__file__).resolve().parent
    sys.path[:0] = [str(tests), str(tests.parent), str(tests.parent.parent)]
    from core.tests import keychain_guard  # noqa: F401
    unittest.main(module=None)


if __name__ == "__main__":
    main()
