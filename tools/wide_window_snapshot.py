"""Prepare an isolated source snapshot and synthetic HOME for WIDEWIN checks."""
from pathlib import Path
import shutil
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
target = Path(sys.argv[1]).resolve()
target.mkdir(parents=True, exist_ok=False)
source = target / "source"
source.mkdir()
files = subprocess.check_output(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=root).decode().split("\0")
files += ["tools/wide_window_matrix.py", "tools/wide_window_snapshot.py"]
for name in set(files):
    path = Path(name)
    if not name or not (path.parts[0] in ("core", "mac_app", "win_app", "assets", "linux_app")
                        or path.parent == Path(".") and path.suffix == ".py"
                        or name.startswith("tools/wide_window")):
        continue
    if not (root / path).is_file():
        continue
    dest = source / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(root / path, dest)
(target / "home").mkdir()
print(target)
