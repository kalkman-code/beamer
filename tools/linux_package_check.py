"""Exercise an installed private Linux package using only a synthetic profile."""

import argparse
import json
import os
from pathlib import Path
import sys

from linux_proof_process import OwnedProcess, finish


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--command", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.absolute()
    output.mkdir(parents=True, exist_ok=False)
    home = output / "home"
    home.mkdir()
    (home / ".beamer-linux-package-fixture").write_text("synthetic-package-test\n")
    (home / "runtime").mkdir(mode=0o700)
    (home / "tmp").mkdir()
    receipt = home / "qualification.json"
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / "config"),
               XDG_STATE_HOME=str(home / "state"), XDG_DATA_HOME=str(home / "data"),
               XDG_CACHE_HOME=str(home / "cache"),
               XDG_RUNTIME_DIR=str(home / "runtime"), TMPDIR=str(home / "tmp"),
               QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1",
               BEAMER_LINUX_QUALIFICATION_OUTPUT=str(receipt))
    for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_SESSION_TYPE",
                "XDG_CURRENT_DESKTOP", "PYTHONPATH", "PYTHONHOME"):
        env.pop(key, None)
    command = [str(args.command), "--hidden", "--config", str(home / "settings.json")]
    with (output / "app.log").open("w") as log:
        child = OwnedProcess(command, env=env, stdout=log, stderr=log)
        try:
            code = child.wait(timeout=75)
        finally:
            finish(child)
    result = json.loads(receipt.read_text()) if receipt.exists() else {"passed": False, "error": "no receipt"}
    result.update(exitCode=code, entryPoint=str(args.command), command=command,
                  fixture="synthetic HOME; offscreen; container loopback peer", processCleanup=child.poll() is not None)
    (output / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)
    return 0 if result.get("passed") is True and code == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
