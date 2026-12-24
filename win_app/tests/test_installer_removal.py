import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.append(str(TESTS))

import installer_fixture as fixture

WIN_APP = TESTS.parent
SETUP = (WIN_APP / "Beamer-Setup.iss").read_text(encoding="utf-8")
CODE = SETUP[SETUP.index("[Code]"):]
WINDOWS = Path(os.environ.get("SystemRoot", r"C:\Windows"))
POWERSHELL_32 = WINDOWS / "SysWOW64/WindowsPowerShell/v1.0/powershell.exe"
ELEVATED_SCRIPTS = ("Manage-SecureDesktop.ps1", "Install-Maintenance.ps1")


def routine(name):
    return re.search(rf"(?ms)^(?:function|procedure) {name}\b.*?^end;", CODE).group(0)


class PowerShellStartTests(unittest.TestCase):
    def test_every_start_of_powershell_ends_in_the_64_bit_one(self):
        self.assertRegex(SETUP, r"(?m)^ArchitecturesInstallIn64BitMode=x64compatible$")
        before = SETUP[:SETUP.index("ArchitecturesInstallIn64BitMode")]
        self.assertEqual(len(re.findall(r"(?m)^#if", before)), len(re.findall(r"(?m)^#endif", before)))
        self.assertEqual(CODE.count(r"\powershell.exe'"), 1)
        self.assertIn(r"{sys}\WindowsPowerShell\v1.0\powershell.exe", routine("PowerShellPath"))
        self.assertNotRegex(CODE, r"(?i)sysnative|syswow64")
        starts = re.findall(r"(?s)\b(ShellExec|Exec|ExecAsOriginalUser)\((.*?);\n", CODE)
        powershell = [(kind, call) for kind, call in starts if "PowerShellPath" in call]
        self.assertEqual(sorted(kind for kind, _ in powershell), ["Exec", "Exec", "Exec", "ShellExec", "ShellExec"])
        elevated = [name for name in ("RemoveSecureDesktop", "RemoveMachineMaintenance") if "ShellExec('runas', PowerShellPath" in routine(name)]
        self.assertEqual(len(elevated), 2)
        for name, script in zip(elevated, ELEVATED_SCRIPTS):
            self.assertIn(script, routine(name) + routine("MaintenanceCopy") if name == "RemoveMachineMaintenance" else routine(name))
            source = (WIN_APP / script).read_text(encoding="utf-8")
            body = source[source.index("\n)\n") + 3:].lstrip()
            self.assertTrue(body.startswith("if ([Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess) {"), script)

    @unittest.skipUnless(os.name == "nt" and POWERSHELL_32.is_file(), "Requires 64-bit Windows")
    def test_elevated_scripts_started_by_32_bit_powershell_continue_in_64_bit(self):
        for script in ELEVATED_SCRIPTS:
            with self.subTest(script=script), tempfile.TemporaryDirectory(prefix="beamer 64 ") as folder:
                source = (WIN_APP / script).read_text(encoding="utf-8")
                end = source.index("$ErrorActionPreference = 'Stop'")
                probe = Path(folder) / script
                probe.write_text(source[:end] + '"$([IntPtr]::Size)|$([Environment]::GetFolderPath(\'ProgramFiles\'))|$UserSid$PeerIds|$ExePath$SettingsPath|$Remove$KeepOff"\nexit 21\n',
                                 encoding="utf-8")
                arguments = (["-Action", "Remove", "-PeerIds", "abc", "-SettingsPath", r"C:\A user's\x.json", "-KeepOff"]
                             if script.startswith("Manage") else
                             ["-ExePath", r"C:\A user's\x.json", "-UserSid", "abc", "-Remove"])
                result = subprocess.run([str(POWERSHELL_32), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                         "-File", str(probe), *arguments], capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 21, result.stderr)
                self.assertEqual(result.stdout.strip(), "|".join(
                    ("8", os.environ["ProgramW6432"], "abc", r"C:\A user's\x.json", "True")))


class RemovalQuestionTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Requires Windows PowerShell")
    def test_files_still_closing_after_the_service_stops_are_removed(self):
        source = (WIN_APP / "Manage-SecureDesktop.ps1").read_text(encoding="utf-8")
        function = source[source.index("function Remove-InstalledFiles"):source.index("function Invoke-Sc")]
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "Beamer Secure Desktop"
            target.mkdir()
            (target / "BeamerSecure.exe").write_text("in use")
            probe = Path(folder) / "probe.ps1"
            probe.write_text("$ErrorActionPreference = 'Stop'\n" + function + f"Remove-InstalledFiles '{target}'\n", encoding="utf-8")
            command = [str(WINDOWS / "System32/WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile", "-NonInteractive",
                       "-ExecutionPolicy", "Bypass", "-File", str(probe)]
            with (target / "BeamerSecure.exe").open("rb"):
                self.assertNotEqual(subprocess.run(command, capture_output=True, timeout=60).returncode, 0)
                process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(2)
            self.assertEqual(process.wait(timeout=60), 0)
            self.assertFalse(target.exists())

    def test_the_uninstaller_asks_only_what_an_ordinary_user_can_read(self):
        step = routine("CurUninstallStepChanged")
        self.assertIn("if SecureDesktopPresent then begin", step)
        self.assertNotIn("FileExists", step)
        present = routine("SecureDesktopPresent")
        self.assertIn("SecureServiceInstalled", present)
        self.assertIn(r"DirExists(ExpandConstant('{commonpf64}\Beamer Secure Desktop'))", present)
        self.assertIn(r"RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\BeamerSecureDesktop')", routine("SecureServiceInstalled"))


@unittest.skipUnless(fixture.AVAILABLE, "Requires Windows, Inno Setup and the .NET Framework compiler")
class RemovalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="beamer-removal-", ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.fixture = Path(folder.name).resolve()
        fixture.build(cls.fixture, secure=True, removal=True)

    def install(self, folder=True, copy=True, older=False):
        install = fixture.Install(self.fixture, f"{self._testMethodName[:40]}-{time.monotonic_ns()}")
        self.addCleanup(time.sleep, 0.3)
        self.addCleanup(install.stop)
        if older:
            install.register("HKLM64")
            for name in ("unins000.exe", "unins000.dat"):
                (install.app / name).write_text("older " + name)
            self.assertNotEqual(install.run("/TASKS=", machine="5"), 0)
            install.stop()
        else:
            self.assertEqual(install.run("/TASKS="), 0, install.log.read_text(errors="replace")[-3000:])
        programs = install.base / "Program Files"
        if folder:
            (programs / "Beamer Secure Desktop").mkdir(parents=True)
        if copy:
            own = programs / "Beamer/Maintenance" / fixture.USER
            own.mkdir(parents=True)
            (own / "Install-Maintenance.ps1").write_text("exit 0\n")
        return install

    def uninstall(self, install, secure="0", maintenance="0", shared="alone", service="automatic", left="none", old_copy=False):
        log = install.base / "remove.log"
        steps = install.base / "steps.txt"
        for path in (log, steps):
            path.unlink(missing_ok=True)
        environment = dict(install.environment(service=service), BEAMER_FIXTURE_PROGRAMS=str(install.base / "Program Files"),
                           BEAMER_FIXTURE_REMOVE_SECURE=secure, BEAMER_FIXTURE_REMOVE_MAINTENANCE=maintenance,
                           BEAMER_FIXTURE_SHARED=shared, BEAMER_FIXTURE_LEFT=left)
        if old_copy:
            environment["BEAMER_FIXTURE_OLD_COPY"] = "1"
        separate = install.app / "Uninstall/unins000.exe"
        program = separate if separate.is_file() else install.app / "unins000.exe"
        result = subprocess.run([str(program), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={log}"],
                                env=environment, timeout=60)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not (
                "Log closed." in log.read_text(encoding="utf-8", errors="replace") and (result.returncode or not program.exists())):
            time.sleep(0.1)
        time.sleep(0.5)
        return (result.returncode, log.read_text(encoding="utf-8", errors="replace"),
                steps.read_text().split() if steps.is_file() else [], install.app)

    def remove(self, folder=True, copy=True, **facts):
        return self.uninstall(self.install(folder, copy), **facts)

    def files(self, app):
        return sorted(str(path.relative_to(app)) for path in app.rglob("*")
                      if path.name not in ("trace.txt", "stop", "quit")) if app.is_dir() else []

    def assert_removed(self, app, log):
        self.assertEqual(self.files(app), [], log[-3000:])

    def test_everything_goes_with_one_prompt_and_only_then_is_it_called_removed(self):
        code, log, steps, app = self.remove()
        self.assertEqual((code, steps), (0, ["maintenance"]), log[-3000:])
        self.assertIn("Removed all? Yes", log)
        self.assert_removed(app, log)

    def test_the_service_is_removed_when_only_its_registry_key_can_be_seen(self):
        self.assertEqual(self.remove(folder=False)[2], ["maintenance"])
        self.assertEqual(self.remove(folder=False, copy=False)[2], ["secure"])

    def test_files_left_by_an_earlier_failure_are_removed(self):
        self.assertEqual(self.remove(service="")[2], ["maintenance"])
        self.assertEqual(self.remove(service="", copy=False)[2], ["secure"])

    def test_without_secure_desktop_there_is_one_prompt(self):
        self.assertEqual(self.remove(service="", folder=False)[2], ["maintenance"])

    def test_secure_desktop_stays_for_another_account(self):
        code, log, steps, app = self.remove(shared="shared")
        self.assertEqual((code, steps), (0, ["maintenance"]), log[-3000:])
        self.assertTrue((app.parent / "Program Files/Beamer Secure Desktop").is_dir())
        self.assertEqual(self.remove(shared="shared", copy=False)[2], [])

    def test_an_administrator_copy_that_leaves_secure_desktop_is_followed_by_its_own_step(self):
        code, log, steps, app = self.remove(old_copy=True)
        self.assertEqual((code, steps), (0, ["maintenance", "secure"]), log[-3000:])
        self.assert_removed(app, log)

    def test_no_or_a_failure_keeps_beamer_and_a_second_uninstall_finishes(self):
        kept = "Secure desktop could not be removed. Its installed files have been retained."
        for answer, service in (("1223", "automatic"), ("1", "automatic"), ("-196608", "automatic"), ("1223", ""), ("1", "")):
            with self.subTest(answer=answer, service=service):
                install = self.install(folder=bool(service))
                before = self.files(install.app)
                code, log, steps, app = self.uninstall(install, maintenance=answer, service=service)
                self.assertNotEqual(code, 0)
                self.assertEqual(steps, ["maintenance"])
                self.assertIn(kept if service else "Administrator maintenance did not complete.", log)
                self.assertEqual("You cancelled the permission request. Nothing was removed." in log, answer == "1223")
                self.assertNotIn("Beamer was removed", log)
                self.assertNotIn("Removed all?", log)
                self.assertEqual(self.files(app), before)
                code, log, steps, app = self.uninstall(install, service=service)
                self.assertEqual((code, steps), (0, ["maintenance"]), log[-3000:])
                self.assertIn("Removed all? Yes", log)
                self.assert_removed(app, log)

    def test_no_without_an_administrator_copy_keeps_beamer(self):
        for answer in ("1223", "1", "-196608"):
            with self.subTest(answer=answer):
                code, log, steps, app = self.remove(secure=answer, copy=False)
                self.assertNotEqual(code, 0)
                self.assertEqual(steps, ["secure"])
                self.assertIn("Secure desktop could not be removed. Its installed files have been retained.", log)
                self.assertTrue((app / "Beamer.exe").is_file())
                self.assertTrue((app / "unins000.exe").is_file())

    def test_an_empty_folder_without_its_service_does_not_trap_beamer(self):
        code, log, steps, app = self.remove(secure="-196608", service="", old_copy=True)
        self.assertEqual((code, steps), (0, ["maintenance", "secure"]), log[-3000:])
        self.assertIn("Removed all? No", log)
        self.assert_removed(app, log)

    def test_unpacked_copies_that_stay_are_never_called_removed(self):
        for answer in ("20", "21"):
            with self.subTest(answer=answer):
                code, log, steps, app = self.remove(maintenance=answer)
                self.assertEqual((code, steps), (0, ["maintenance"]), log[-3000:])
                self.assertIn("Removed all? No", log)
                self.assert_removed(app, log)

    def test_rules_and_tasks_are_called_left_only_when_they_are(self):
        for left, called in (("left", True), ("", True), ("none", False)):
            with self.subTest(left=left):
                code, log, steps, app = self.remove(copy=False, left=left)
                self.assertEqual((code, steps), (0, ["secure"]), log[-3000:])
                self.assertIn("Removed all? " + ("No" if called else "Yes"), log)
                self.assertEqual("its firewall rules and start-up tasks were left" in log, called)
                self.assert_removed(app, log)

    def test_the_newer_entry_leaves_what_the_older_one_needs(self):
        install = self.install(folder=False, copy=False, older=True)
        code, log, steps, app = self.uninstall(install, service="", left="left")
        self.assertEqual((code, steps), (0, []), log[-3000:])
        self.assertNotIn("Beamer was removed", log)
        self.assertEqual(self.files(app), ["Beamer.exe", "Install-Maintenance.ps1", "Invoke-InstallMaintenance.ps1",
                                           "unins000.dat", "unins000.exe"], log[-3000:])
        self.assertEqual((app / "Beamer.exe").read_bytes(), (self.fixture / "Beamer.exe").read_bytes())
        self.assertEqual((app / "unins000.exe").read_text(), "older unins000.exe")

    def test_the_newer_entry_finishes_after_the_older_one_has_gone(self):
        install = self.install(folder=False, copy=False, older=True)
        (install.registry / "HKLM64.ini").unlink()
        for path in [path for path in install.app.iterdir() if path.is_file()]:
            path.unlink()
        code, log, steps, app = self.uninstall(install, service="")
        self.assertEqual((code, steps), (0, []), log[-3000:])
        self.assertNotIn("Beamer was removed", log)
        self.assertIn("Removed all? Yes", log)
        self.assert_removed(app, log)

    def test_an_older_entry_that_cannot_run_keeps_nothing(self):
        install = self.install(folder=False, copy=False, older=True)
        for name in ("unins000.exe", "unins000.dat"):
            (install.app / name).unlink()
        code, log, steps, app = self.uninstall(install, service="", left="left")
        self.assertEqual((code, steps), (0, []), log[-3000:])
        self.assertIn("its firewall rules and start-up tasks were left", log)
        self.assert_removed(app, log)


if __name__ == "__main__":
    unittest.main()
