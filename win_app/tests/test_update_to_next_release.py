import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
for folder in (TESTS, TESTS.parent, TESTS.parents[1]):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))

import installer_fixture as fixture
from test_update_helper_live import ORDINARY, SIGNATURE, TRUSTED
import update_install
from core import update_download, updates
from core.update_runtime import InstallJob


OLD = (fixture.ROOT / "VERSION").read_text().strip()
NEW = ".".join([*OLD.split("-")[0].split(".")[:2], str(int(OLD.split("-")[0].split(".")[2]) + 1)])
SETUP = f"Beamer-Setup-{NEW}.exe"


class Response(io.BytesIO):
    status = 200

    def __init__(self, url, body):
        super().__init__(body)
        self.url, self.headers = url, {"Content-Length": str(len(body))}

    def geturl(self):
        return self.url


def release_feed(setup):
    digest = hashlib.sha256(setup).hexdigest()
    other = "0" * 64
    sums = "".join(f"{value}  {name}\n" for value, name in (
        (other, f"Beamer-{NEW}.dmg"), (digest, f"./{SETUP}"),
        (other, f"Beamer-Portable-{NEW}-windows-x64.zip"), (other, f"Beamer-{NEW}.zip"))).encode()
    root = f"https://github.com/kalkman-code/beamer/releases/download/v{NEW}/"
    files = {SETUP: setup, "SHA256SUMS": sums}
    release = {"tag_name": f"v{NEW}", "draft": False, "prerelease": False, "assets": [
        {"name": name, "size": len(body), "browser_download_url": root + name,
         "digest": "sha256:" + hashlib.sha256(body).hexdigest()} for name, body in files.items()]}
    answers = {root + name: body for name, body in files.items()}
    answers[f"https://api.github.com/repos/kalkman-code/beamer/releases/tags/v{NEW}"] = json.dumps(release).encode()
    return release, lambda request, timeout: Response(request.full_url, answers[request.full_url])


@unittest.skipUnless(fixture.AVAILABLE and ORDINARY, "Requires Windows, Inno Setup and an ordinary user token")
class NextReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="beamer-next-", ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.fixture = Path(folder.name).resolve()
        fixture.build(cls.fixture, version=NEW, old=OLD, new=NEW)

    def update(self, **facts):
        self.install = fixture.Install(self.fixture, self._testMethodName)
        self.addCleanup(time.sleep, 0.3)
        self.addCleanup(self.install.stop)
        self.running = self.install.app / "Beamer.exe"
        shutil.copyfile(self.fixture / "old.exe", self.running)
        self.install.register("HKCU", version=OLD)
        verify = update_install._VERIFY.replace(SIGNATURE, TRUSTED)
        self.assertNotEqual(verify, update_install._VERIFY)
        self.enterContext(mock.patch.multiple(
            update_install, _VERIFY=verify, _HELPER=update_install._HELPER.replace(update_install._VERIFY, verify)))
        self.enterContext(mock.patch.dict(os.environ, self.install.environment(**facts) | {
            "LOCALAPPDATA": str(self.install.base)}))
        release, opener = release_feed((self.fixture / "setup.exe").read_bytes())
        offered = updates.newer_release(OLD, release)
        self.assertEqual(offered.version, NEW)
        beamer = subprocess.Popen([str(self.running), "--hold"])
        self.addCleanup(beamer.wait, 20)
        self.addCleanup((self.install.app / "quit").touch)
        prepared, states = [], []

        def prepare(asset):
            prepared.append(update_install.prepare_update(
                asset.path, asset.version, asset.sha256, self.running, pid=beamer.pid, running_version=OLD))
            return prepared[0]

        job = InstallJob(offered.version, "win32", prepare=prepare, dispatch=lambda deliver: deliver(),
                         changed=states.append, quit=(self.install.app / "quit").touch,
                         download=lambda version, platform, cancelled: update_download.download_release(
                             version, platform, cancelled=cancelled, opener=opener, directory=self.install.temporary))
        self.assertTrue(job.start())
        job._worker.join(120)
        self.assertEqual(states, ["downloading", "verifying", "installing"])
        code = prepared[0]._process.wait(timeout=150)
        deadline = time.monotonic() + 10
        while not self.started() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(list(self.install.temporary.glob("beamer-update-*")), [])
        return code

    def started(self):
        return [line for line in self.install.trace() if "--task-start" in line]

    def test_the_next_release_installs_and_opens(self):
        self.assertEqual(self.update(machine="child"), 0)
        self.assertEqual(update_install._sha256(self.running), update_install._sha256(self.fixture / "Beamer.exe"))
        self.assertEqual(self.started(), [f"{NEW} --task-start --hidden"])
        self.assertIn("maintenance", self.install.trace())
        self.assertEqual(list((self.install.base / "Beamer/Updates").iterdir()), [])

    def test_a_refused_permission_prompt_opens_this_version_again(self):
        self.assertEqual(self.update(machine=1223), 1)
        self.assertEqual(update_install._sha256(self.running), update_install._sha256(self.fixture / "old.exe"))
        self.assertEqual(self.started(), [f"{OLD} --task-start --update-failed {NEW}"])


if __name__ == "__main__":
    unittest.main()
