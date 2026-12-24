import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))

import installer_fixture as fixture


@unittest.skipUnless(fixture.AVAILABLE, "Requires Windows, Inno Setup and the .NET Framework compiler")
class UpgradeUninstallerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="beamer-unins-", ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.fixture = Path(folder.name).resolve()
        fixture.build(cls.fixture)

    def setUp(self):
        self.install = fixture.Install(self.fixture, self._testMethodName)
        self.app = self.install.app
        self.log = self.install.log
        (self.app / "Beamer.exe").write_text("old executable")
        self.install.stop()

    def administrator_install(self, root="HKLM64", folder=None):
        self.install.register(root, folder)
        for name in ("unins000.exe", "unins000.dat"):
            (self.app / name).write_text("administrator " + name)

    def run_setup(self, machine=True):
        return self.install.run("/TASKS=", machine="0" if machine else "5")

    def assert_administrator_uninstaller(self):
        for name in ("unins000.exe", "unins000.dat"):
            path = self.app / name
            self.assertTrue(path.is_file(), f"{name} is missing\n" + self.log.read_text(errors="replace")[-3000:])
            self.assertEqual(path.read_bytes(), b"administrator " + name.encode())

    def assert_user_uninstaller(self, folder):
        for name in ("unins000.exe", "unins000.dat"):
            self.assertTrue((folder / name).is_file(), f"{folder / name} is missing")
            self.assertNotIn(b"administrator", (folder / name).read_bytes()[:20])

    def test_failed_file_copy_keeps_the_administrator_uninstaller(self):
        self.administrator_install()
        locked = self.app / "last.bin"
        locked.write_text("in use")
        with locked.open("rb"):
            self.assertNotEqual(self.run_setup(), 0)
        self.assert_administrator_uninstaller()
        self.assertFalse((self.app / "Uninstall").exists())

    def test_refused_administrator_pass_keeps_both_uninstallers_until_setup_succeeds(self):
        self.administrator_install()
        self.run_setup(machine=False)
        self.assert_administrator_uninstaller()
        self.assert_user_uninstaller(self.app / "Uninstall")
        self.assertEqual(self.run_setup(), 0)
        self.assertFalse((self.app / "unins000.exe").exists())
        self.assertFalse((self.app / "unins000.dat").exists())
        self.assert_user_uninstaller(self.app / "Uninstall")

    def test_successful_upgrade_leaves_one_user_uninstaller_that_later_updates_reuse(self):
        self.administrator_install()
        for _ in range(2):
            self.assertEqual(self.run_setup(), 0)
            self.assertFalse((self.app / "unins000.exe").exists())
            self.assertFalse((self.app / "unins000.dat").exists())
            self.assert_user_uninstaller(self.app / "Uninstall")
            self.assertEqual(sorted(p.name for p in (self.app / "Uninstall").iterdir()), ["Install-Maintenance.ps1", "Invoke-InstallMaintenance.ps1", "unins000.dat", "unins000.exe"])

    def test_after_a_refused_prompt_the_second_entry_still_uninstalls_when_the_first_has_gone(self):
        self.administrator_install()
        self.assertNotEqual(self.run_setup(machine=False), 0)
        for path in [path for path in self.app.iterdir() if path.is_file()]:
            path.unlink()
        self.uninstall_and_check()

    def test_after_a_refused_prompt_the_new_entry_uninstalls_first(self):
        self.administrator_install()
        self.assertNotEqual(self.run_setup(machine=False), 0)
        self.uninstall_and_check(["Beamer.exe", "Install-Maintenance.ps1", "Invoke-InstallMaintenance.ps1", "unins000.dat", "unins000.exe"])

    def test_moved_uninstaller_removes_beamer_and_its_own_folder(self):
        self.administrator_install()
        self.assertEqual(self.run_setup(), 0)
        self.uninstall_and_check()

    def uninstall_and_check(self, kept=()):
        subprocess.run([str(self.app / "Uninstall/unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                       env=self.install.environment(), check=True, timeout=60)
        for name in ("stop", "quit", "trace.txt"):
            (self.app / name).unlink(missing_ok=True)
        deadline = time.monotonic() + 20
        while len(list(self.app.iterdir())) > len(kept) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertEqual(sorted(str(path.relative_to(self.app)) for path in self.app.rglob("*")), list(kept))

    def test_uninstall_started_for_another_account_removes_nothing(self):
        self.assertEqual(self.run_setup(), 0)
        before = sorted(p.relative_to(self.app) for p in self.app.rglob("*"))
        result = subprocess.run([str(self.app / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                                env=dict(self.install.environment(), BEAMER_FIXTURE_IDENTITY="refuse"), timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sorted(p.relative_to(self.app) for p in self.app.rglob("*")), before)

    def test_another_accounts_entry_does_not_hide_this_accounts_administrator_uninstaller(self):
        for root, folder in (("HKLM64", self.install.base / "another account"), ("HKLM32", None)):
            with self.subTest(root=root):
                self.administrator_install(root, folder)
                self.assertEqual(self.run_setup(), 0)
                self.assertFalse((self.app / "unins000.exe").exists())
                self.assertFalse((self.app / "unins000.dat").exists())
                self.assert_user_uninstaller(self.app / "Uninstall")

    def test_an_entry_in_the_second_registry_view_is_this_accounts(self):
        self.install.register("HKLM64", self.install.base / "another account")
        self.administrator_install("HKLM32")
        self.install.register("HKCU")
        self.assertEqual(self.run_setup(), 0)
        self.assert_user_uninstaller(self.app / "Uninstall")
        self.assertFalse((self.app / "unins000.dat").exists())

    def test_install_without_an_administrator_entry_keeps_its_uninstaller_in_place(self):
        self.assertEqual(self.run_setup(), 0, self.log.read_text(errors="replace")[-3000:])
        self.assertEqual(self.run_setup(), 0)
        self.assert_user_uninstaller(self.app)
        self.assertFalse((self.app / "Uninstall").exists())


if __name__ == "__main__":
    unittest.main()
