"""Release staging refuses missing, unbound and altered advertised artefacts."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from core.tests import waiting


ROOT = Path(__file__).resolve().parents[2]
VERSION = "1.6.0-beta.16"
SHA = "a" * 40


class ReleaseAssetAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.repo = self.base / "relocated-repo"
        release = self.repo / "docs" / "release"
        release.mkdir(parents=True)
        self.script = release / "stage-public-export.sh"
        shutil.copyfile(ROOT / "docs/release/stage-public-export.sh", self.script)
        self.assets = self.base / "assets"
        self.assets.mkdir()
        self.names = [
            f"Beamer-{VERSION}.dmg", f"Beamer-Setup-{VERSION}.exe",
            f"Beamer-Portable-{VERSION}-windows-x64.zip",
            f"Beamer-{VERSION}-x86_64.flatpak", f"Beamer-{VERSION}-aarch64.flatpak",
            f"Beamer-{VERSION}-mac.zip", f"Beamer-{VERSION}-x86_64.deb", f"Beamer-{VERSION}-x86_64.rpm",
        ]
        for name in self.names:
            (self.assets / name).write_bytes(name.encode())
        self.manifest(self.names)
        commands = self.base / "commands"
        commands.mkdir()
        stub = commands / "git"
        stub.write_text(
            '#!/bin/bash\nset -eu\n[[ "$1" == -C && -d "$2" ]] || exit 90\n'
            'shift 2\ncase "$1" in\n'
            'rev-parse) if [[ "$2" == --show-toplevel ]]; then printf "%s\\n" "$TEST_REPO"; '
            'else printf "%s\\n" "$TEST_SHA"; fi ;;\n'
            'show) printf "%s\\n" "$TEST_VERSION" ;;\n'
            'fetch) ;;\n'
            'worktree) echo reached-source-staging; exit 71 ;;\n'
            '*) exit 92 ;;\nesac\n'
        )
        stub.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{commands}:{os.environ['PATH']}",
                        TEST_REPO=str(self.repo), TEST_SHA=SHA, TEST_VERSION=VERSION,
                        STAGE_OUT=str(self.base / "stage"))

    def manifest(self, names):
        (self.assets / "SHA256SUMS").write_text("".join(
            f"{hashlib.sha256((self.assets / name).read_bytes()).hexdigest()}  {name}\n"
            for name in names
        ))

    def run_stage(self):
        return subprocess.run(["bash", str(self.script), SHA, str(self.assets), SHA],
                              env=self.env, capture_output=True, text=True, timeout=waiting.HANG_SECONDS)

    def test_complete_relocated_release_reaches_source_staging(self):
        result = self.run_stage()
        self.assertEqual(result.returncode, 71, result.stdout + result.stderr)
        self.assertIn("reached-source-staging", result.stdout)

    def test_missing_portable_cannot_stage(self):
        (self.assets / self.names[2]).unlink()
        result = self.run_stage()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("reached-source-staging", result.stdout)

    def test_mac_zip_and_native_packages_must_be_in_the_manifest(self):
        for index in (5, 6, 7):
            self.manifest([n for i, n in enumerate(self.names) if i != index])
            result = self.run_stage()
            self.assertNotEqual(result.returncode, 0, self.names[index])
            self.assertNotIn("reached-source-staging", result.stdout)

    def test_missing_native_package_cannot_stage(self):
        (self.assets / self.names[6]).unlink()
        result = self.run_stage()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("reached-source-staging", result.stdout)

    def test_duplicate_manifest_entry_cannot_hide_missing_portable_checksum(self):
        self.manifest([self.names[0], self.names[0], *self.names[1:2], *self.names[3:]])
        result = self.run_stage()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("reached-source-staging", result.stdout)

    def test_tampered_payload_cannot_stage(self):
        (self.assets / self.names[0]).write_bytes(b"changed payload")
        result = self.run_stage()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("reached-source-staging", result.stdout)

    def test_binary_mode_manifest_is_accepted(self):
        sums = self.assets / "SHA256SUMS"
        sums.write_text(sums.read_text().replace("  Beamer", " *Beamer"))
        result = self.run_stage()
        self.assertEqual(result.returncode, 71, result.stdout + result.stderr)

    def test_without_a_collected_manifest_the_script_writes_the_sums(self):
        (self.assets / "SHA256SUMS").unlink()
        result = self.run_stage()
        self.assertEqual(result.returncode, 71, result.stdout + result.stderr)
        sums = next((self.base / "stage").glob("*/assets/SHA256SUMS")).read_text().splitlines()
        self.assertEqual([line.split("  ")[1] for line in sums],
                         [("./" if i == 1 else "") + self.names[i] for i in (0, 5, 1, 2, 3, 4, 6, 7)])
        for line in sums:
            digest, name = line.split("  ")
            self.assertEqual(digest, hashlib.sha256((self.assets / name).read_bytes()).hexdigest())

    def test_private_setup_or_any_extra_file_cannot_stage(self):
        for index, extra in enumerate((f"Beamer-Setup-{VERSION}-private.exe", "notes.txt")):
            (self.assets / extra).write_bytes(b"x")
            self.env["STAGE_OUT"] = str(self.base / f"stage-{index}")
            result = self.run_stage()
            self.assertNotEqual(result.returncode, 0, extra)
            self.assertIn("not release assets", result.stdout + result.stderr)
            self.assertNotIn("reached-source-staging", result.stdout)
            (self.assets / extra).unlink()

    def test_stable_setup_must_carry_the_release_signature(self):
        stable = "1.6.0"
        for name in list(self.assets.iterdir()):
            name.unlink()
        names = [n.replace(VERSION, stable) for n in self.names]
        for name in names:
            (self.assets / name).write_bytes(name.encode())
        commands = self.base / "commands"
        for tool, code in (("codesign", 0), ("xcrun", 0), ("osslsigncode", 1)):
            stub = commands / tool
            stub.write_text(f'#!/bin/bash\nprintf "%s\\n" "{tool} $*" >> "$TEST_CALLS"\nexit {code}\n')
            stub.chmod(0o755)
        calls = self.base / "calls"
        env = dict(self.env, TEST_VERSION=stable, TEST_CALLS=str(calls))
        result = subprocess.run(["bash", str(self.script), SHA, str(self.assets), SHA],
                                env=env, capture_output=True, text=True, timeout=waiting.HANG_SECONDS)
        self.assertEqual([line.split()[0] for line in calls.read_text().splitlines()],
                         ["codesign", "xcrun", "osslsigncode"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not signed by the Certum release certificate", result.stdout + result.stderr)
        self.assertNotIn("reached-source-staging", result.stdout)
        rehearsal = subprocess.run(["bash", str(self.script), SHA, str(self.assets), SHA],
                                   env=dict(env, STAGE_REHEARSAL="1", STAGE_OUT=str(self.base / "rehearsal")),
                                   capture_output=True, text=True, timeout=waiting.HANG_SECONDS)
        self.assertEqual(rehearsal.returncode, 71, rehearsal.stdout + rehearsal.stderr)
        self.assertIn("REHEARSAL: Setup signature not checked", rehearsal.stdout)

    def test_source_zip_joins_the_sums_before_the_notes_take_them(self):
        source = self.script.read_text()
        self.assertLess(source.index("# 5b. The public source zip"), source.index("# 5c. Notes:"))
        self.assertIn('archive --format=zip --prefix="Beamer-$ver/"', source)

    def test_binary_mode_hashes_reach_flatpak_staging(self):
        source = self.script.read_text()
        function = "asset_sha() {" + source.split("asset_sha() {", 1)[1].split("\n}", 1)[0] + "\n}\n"
        sums = self.assets / "SHA256SUMS"
        sums.write_text(sums.read_text().replace("  Beamer", " *Beamer"))
        helper = self.script.parent / "flatpak-upload.sh"
        helper.write_text('#!/bin/bash\nset -eu\n'
                          '[[ "$3" == "$TEST_X_HASH" && "$5" == "$TEST_A_HASH" ]] || exit 73\n'
                          'echo reached-flatpak-staging\nexit 71\n')
        fragment = function + 'out=$TEST_BASE; HERE=$TEST_RELEASE; sha=$TEST_SHA\n'
        fragment += 'fpk=$TEST_X; fpa=$TEST_A\n' + source.split("# 8.", 1)[1].split("\n", 1)[1]
        env = dict(self.env, TEST_BASE=str(self.base), TEST_RELEASE=str(self.script.parent),
                   TEST_X=self.names[3], TEST_A=self.names[4],
                   TEST_X_HASH=hashlib.sha256((self.assets / self.names[3]).read_bytes()).hexdigest(),
                   TEST_A_HASH=hashlib.sha256((self.assets / self.names[4]).read_bytes()).hexdigest())
        result = subprocess.run(["bash", "-e", "-c", fragment], env=env,
                                capture_output=True, text=True, timeout=waiting.HANG_SECONDS)
        self.assertEqual(result.returncode, 71, result.stdout + result.stderr)
        self.assertIn("reached-flatpak-staging", result.stdout)
        self.assertNotIn("STAGED ", result.stdout)
