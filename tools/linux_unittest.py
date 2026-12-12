"""Run one Linux module with explicit execution/skip counts and owned subprocesses."""

import argparse
import json
from pathlib import Path
import subprocess
import unittest

from linux_proof_process import OwnedProcess


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module")
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args()
    subprocess.Popen = OwnedProcess
    suite = unittest.defaultTestLoader.loadTestsFromName(args.module)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    executed = result.testsRun - len(result.skipped)
    record = {"module": args.module, "tests": result.testsRun, "executed": executed,
              "skipped": [{"test": str(test), "reason": reason} for test, reason in result.skipped],
              "failures": len(result.failures), "errors": len(result.errors),
              "passed": result.wasSuccessful() and executed > 0 and not result.skipped}
    args.result.write_text(json.dumps(record, indent=2) + "\n")
    raise SystemExit(0 if record["passed"] else 1)
