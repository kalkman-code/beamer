"""Exercise Linux SSH corner dispatch without starting Beamer's GUI."""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import local_actions, return_edge


class Backend:
    def __init__(self):
        self.point = (1919, 0)

    def displays(self):
        return {"display": return_edge.Rect(0, 0, 1920, 1080)}

    def pointer(self):
        return self.point

    def state(self):
        return {"supported": ("ssh",), "resistance_px": 120}

    def place(self, point):
        self.point = point

    def feedback(self, _decision):
        pass

    def save(self, _config):
        pass


def _arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--port", required=True, type=int)
    return parser.parse_args(argv)


def main(argv=None, *, popen=subprocess.Popen, which=shutil.which):
    args = _arguments(argv)
    launches = []
    now = [0.0]
    backend = Backend()
    config = {"actions": [{
        "id": "ssh-corner",
        "display": "display",
        "action": "ssh",
        "enabled": True,
        "shape": "corner",
        "corner": "top_right",
        "edge": "right",
        "ssh": {"host": args.host, "user": args.user, "port": args.port},
    }]}

    def launch(argv, flags):
        popen(argv, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, start_new_session=True, creationflags=flags)
        launches.append(list(argv))
        return "accepted"

    runtime = local_actions.Runtime(backend, config, platform="linux", clock=lambda: now[0],
                                    ssh_launcher=launch, ssh_which=which)

    def push_corner():
        runtime.motion(50, -50)
        runtime.motion(50, -50)
        return runtime.last_decision.kind

    statuses = [push_corner()]
    launches_after_first_push = len(launches)

    now[0] = 3.0
    runtime.motion(-20, 20)
    runtime.motion(-20, 20)
    statuses.append(push_corner())

    payload = {"launches": len(launches), "argv": launches[0] if launches else [],
               "statuses": statuses}
    print(json.dumps(payload, separators=(",", ":")))
    return 0 if launches_after_first_push == 1 and len(launches) == 1 else 1


if __name__ == "__main__":
    raise SystemExit(main())
