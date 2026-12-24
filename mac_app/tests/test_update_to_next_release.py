import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT, ROOT / "mac_app"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import update_install
from core import update_download, updates
from core.update_runtime import InstallJob


OLD = (ROOT / "VERSION").read_text().strip()
NEW = ".".join([*OLD.split("-")[0].split(".")[:2], str(int(OLD.split("-")[0].split(".")[2]) + 1)])
DMG = f"Beamer-{NEW}.dmg"
CODESIGN = r'''#!/bin/sh
for bundle; do :; done
if [ "$1" = "--verify" ]; then
  if [ -e "FOLDER/refuse" ] && [ "$bundle" = "TARGET" ] && grep -q NEWVERSION "$bundle/Contents/Resources/VERSION"; then exit 1; fi
  exit 0
fi
printf 'Authority=Developer ID Application: Fixture (YNL35YT683)\nTeamIdentifier=YNL35YT683\n' >&2
'''
OPEN = '#!/bin/sh\nprintf "%s " "$@" >>"FOLDER/opened"\ncat "$2/Contents/Resources/VERSION" >>"FOLDER/opened"\n'


class Response(io.BytesIO):
    status = 200

    def __init__(self, url, body):
        super().__init__(body)
        self.url, self.headers = url, {"Content-Length": str(len(body))}

    def geturl(self):
        return self.url


@unittest.skipUnless(sys.platform == "darwin", "Requires macOS disk image and archive tools")
class NextReleaseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="beamer-next-", dir="/private/tmp", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.enterContext(mock.patch.dict(os.environ, HOME=str(self.home)))
        self.applications = self.root / "Applications"
        self.target = self.bundle(self.applications, OLD)
        self.tools = {}
        for name, text in (("codesign", CODESIGN), ("open", OPEN)):
            path = self.root / name
            path.write_text(text.replace("FOLDER", str(self.root)).replace("TARGET", str(self.target))
                            .replace("NEWVERSION", NEW))
            path.chmod(0o755)
            self.tools["/usr/bin/" + name] = str(path)
        listing = self.root / "ps"
        listing.write_text(f'#!/bin/sh\nif [ -s "{self.root}/opened" ]; then echo "{self.target}/Contents/MacOS/Beamer"; fi\n')
        listing.chmod(0o755)
        self.tools["/bin/ps"] = str(listing)
        original = update_install._replacement_script

        def replacement(*arguments):
            script = original(*arguments)
            for real, stand_in in self.tools.items():
                script = script.replace(real, stand_in)
            return script

        self.enterContext(mock.patch.object(update_install, "_replacement_script", replacement))

    def bundle(self, folder, version):
        contents = folder / "Beamer.app/Contents"
        (contents / "Resources").mkdir(parents=True)
        (contents / "Resources/VERSION").write_text(version + "\n")
        with (contents / "Info.plist").open("wb") as stream:
            plistlib.dump({"CFBundleIdentifier": update_install.BUNDLE_ID, "CFBundleShortVersionString": version,
                           "LSMinimumSystemVersion": "13.0"}, stream)
        return folder / "Beamer.app"

    def feed(self):
        self.bundle(self.root / "image", NEW)
        subprocess.run(["/usr/bin/hdiutil", "create", "-quiet", "-volname", "Beamer", "-srcfolder",
                        str(self.root / "image"), "-format", "UDZO", str(self.root / DMG)], check=True, timeout=60)
        image = (self.root / DMG).read_bytes()
        sums = (f"{hashlib.sha256(image).hexdigest()}  {DMG}\n{'0' * 64}  ./Beamer-Setup-{NEW}.exe\n").encode()
        root = f"https://github.com/kalkman-code/beamer/releases/download/v{NEW}/"
        files = {DMG: image, "SHA256SUMS": sums}
        release = {"tag_name": f"v{NEW}", "draft": False, "prerelease": False, "assets": [
            {"name": name, "size": len(body), "browser_download_url": root + name,
             "digest": "sha256:" + hashlib.sha256(body).hexdigest()} for name, body in files.items()]}
        answers = {root + name: body for name, body in files.items()}
        answers[f"https://api.github.com/repos/kalkman-code/beamer/releases/tags/v{NEW}"] = json.dumps(release).encode()
        return release, lambda request, timeout: Response(request.full_url, answers[request.full_url])

    def update(self):
        release, opener = self.feed()
        offered = updates.newer_release(OLD, release)
        beamer = subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE)
        self.addCleanup(beamer.wait, 10)
        self.addCleanup(beamer.stdin.close)
        prepared, states = [], []

        def runner(command, **options):
            return subprocess.run([self.tools.get(command[0], command[0]), *command[1:]], **options)

        def prepare(asset):
            prepared.append(update_install.prepare_update(
                asset.path, asset.version, asset.sha256, self.target, pid=beamer.pid, runner=runner))
            return prepared[0]

        def close():
            beamer.stdin.close()
            beamer.wait(10)

        job = InstallJob(offered.version, "darwin", prepare=prepare, dispatch=lambda deliver: deliver(),
                         changed=states.append, quit=close,
                         download=lambda version, platform, cancelled: update_download.download_release(
                             version, platform, cancelled=cancelled, opener=opener, directory=self.root))
        self.assertTrue(job.start())
        job._worker.join(90)
        self.assertEqual(states, ["downloading", "verifying", "installing"])
        code = prepared[0]._child.wait(timeout=60)
        self.assertEqual(sorted(path.name for path in self.applications.iterdir()), ["Beamer.app"])
        self.assertEqual(list(self.root.glob("beamer-update-*")), [])
        return code, (self.target / "Contents/Resources/VERSION").read_text().strip()

    def opened(self):
        path = self.root / "opened"
        return path.read_text().splitlines() if path.is_file() else []

    def test_the_next_release_installs_and_opens(self):
        self.assertEqual(self.update(), (0, NEW))
        self.assertEqual(self.opened(), [f"-a {self.target} {NEW}"])

    def test_a_release_that_fails_its_check_in_place_puts_this_version_back_and_opens_it(self):
        (self.root / "refuse").touch()
        code, version = self.update()
        self.assertNotEqual(code, 0)
        self.assertEqual(version, OLD)
        self.assertEqual(self.opened(), [f"-a {self.target} {OLD}"])


if __name__ == "__main__":
    unittest.main()
