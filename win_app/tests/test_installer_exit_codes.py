import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

TESTS = Path(__file__).resolve().parent
for folder in (TESTS, TESTS.parent, TESTS.parents[1]):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))

import installer_fixture as fixture
import secure_settings
import update_install


REFUSED = 1223
WINGET_INNO_CANCELLED = {2, 5}


@unittest.skipUnless(fixture.AVAILABLE, "Requires Windows, Inno Setup and the .NET Framework compiler")
class SetupResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="beamer-exit-", ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.fixture = Path(folder.name).resolve()
        fixture.build(cls.fixture)

    def setUp(self):
        self.install = fixture.Install(self.fixture, self._testMethodName)
        self.addCleanup(time.sleep, 0.3)
        self.addCleanup(self.install.stop)

    def upgrade(self):
        shutil.copyfile(self.fixture / "old.exe", self.install.app / "Beamer.exe")
        self.install.register("HKCU")

    def started(self):
        return [line for line in self.install.trace() if "--task-start" in line]

    def wait_for_start(self):
        deadline = time.monotonic() + 10
        while not self.started() and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.started()

    def log_tail(self):
        return self.install.log.read_text(errors="replace")[-3000:]

    def test_silent_install_and_upgrade_succeed_through_the_administrator_pass(self):
        self.assertEqual(self.install.run("/TASKS=", machine="child"), 0, self.log_tail())
        self.assertIn("maintenance", self.install.trace())
        self.assertEqual(self.started(), [])
        self.assertEqual(self.install.run("/TASKS=", machine="child"), 0, self.log_tail())
        self.assertEqual(self.wait_for_start(), ["new --task-start --hidden"])
        trace = self.install.trace()
        self.assertEqual(trace.count("maintenance"), 2)
        self.assertEqual(trace[-1], "new --task-start --hidden")

    def test_refused_prompt_is_cancelled_for_scripts_and_winget(self):
        self.upgrade()
        code = self.install.run(machine=REFUSED)
        self.assertEqual(code, 5, self.log_tail())
        self.assertIn(code, WINGET_INNO_CANCELLED)
        self.assertIn("You cancelled the permission request.", self.log_tail())
        self.assertEqual(self.started(), [])

    def test_failed_administrator_pass_is_a_failure_in_both_passes(self):
        self.upgrade()
        code = self.install.run(machine="child", maintenance=1)
        self.assertEqual(code, 4, self.log_tail())
        self.assertNotIn(code, WINGET_INNO_CANCELLED)
        self.assertIn("maintenance", self.install.trace())
        self.assertIn("Windows returned exit code 4.", self.log_tail())
        self.assertEqual(self.started(), [])

    def test_unfinished_upgrade_is_still_offered(self):
        self.upgrade()
        self.assertEqual(self.install.run(machine=REFUSED), 5)
        self.assertEqual(self.install.registered("HKCU", "DisplayVersion"), "old")
        self.assertEqual(self.install.run(machine="child"), 0, self.log_tail())
        self.assertEqual(self.install.registered("HKCU", "DisplayVersion"), "new")

    def test_unfinished_first_upgrade_from_an_all_users_install_keeps_its_version(self):
        shutil.copyfile(self.fixture / "old.exe", self.install.app / "Beamer.exe")
        self.install.register("HKLM64", version="1.6.4")
        self.assertEqual(self.install.run(machine=REFUSED), 5)
        self.assertEqual(self.install.registered("HKCU", "DisplayVersion"), "1.6.4")

    def test_administrator_pass_ignores_a_beamer_started_meanwhile(self):
        self.upgrade()
        process = subprocess.Popen([str(self.install.app / "Beamer.exe"), "--hold"])
        try:
            deadline = time.monotonic() + 10
            while not self.install.trace() and time.monotonic() < deadline:
                time.sleep(0.05)
            time.sleep(0.3)
            self.assertEqual(self.install.run(machine="child"), 1)
            code = self.install.run("/BEAMERMACHINE=1", "/BEAMERUSER=S-1-5-21-1-2-3-4",
                                    f"/BEAMEREXE={self.install.app / 'Beamer.exe'}")
            self.assertEqual(code, 0, self.log_tail())
        finally:
            (self.install.app / "quit").touch()
            process.wait(timeout=20)

    def test_administrator_pass_refuses_switches_that_write_or_read_another_file(self):
        self.upgrade()
        machine = ("/BEAMERMACHINE=1", "/BEAMERUSER=S-1-5-21-1-2-3-4",
                   f"/BEAMEREXE={self.install.app / 'Beamer.exe'}")
        settings = self.install.base / "settings.inf"
        for switch in (f"/SAVEINF={settings}", f"/saveinf={settings}", f"/LOADINF={settings}"):
            with self.subTest(switch=switch):
                code = self.install.run(*machine, switch)
                self.assertFalse(settings.exists(), self.log_tail())
                self.assertEqual(code, 1, self.log_tail())
        self.assertNotIn("maintenance", self.install.trace())

    def update(self, **facts):
        self.upgrade()
        running = self.install.app / "Beamer.exe"
        name = "BeamerUpdate-" + "a" * 32
        stage = self.install.base / "Updates" / name
        stage.mkdir(parents=True)
        (stage / ".beamer-update").write_text(name)
        shutil.copyfile(self.fixture / "setup.exe", stage / "Beamer-Setup-9.9.9.exe")
        trusted = update_install._VERIFY + r'''
function Open-VerifiedInstaller([string]$Path, [string]$Digest, [string]$Version) {
    return ,[System.IO.File]::Open($Path, 'Open', 'Read', 'Read')
}
function Assert-UpdateRoot([string]$Root) {}
function Assert-OrdinaryUser {}
'''
        helper = stage / "install.ps1"
        helper.write_text(update_install._HELPER.replace(update_install._VERIFY, trusted), encoding="utf-8-sig")
        original = update_install._sha256(running)
        process = subprocess.Popen([str(running), "--hold"])
        try:
            shell = [update_install._powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
            environment = {key: value for key, value in self.install.environment(**facts).items()
                           if key.upper() != "PSMODULEPATH"}
            begun = subprocess.run([*shell, "-Command", f"(Get-Process -Id {process.pid}).StartTime.ToFileTimeUtc()"],
                                   capture_output=True, text=True, env=environment, check=True).stdout.strip()
            report = (self.install.base / "updater.txt").open("w+", encoding="utf-8")
            self.addCleanup(report.close)
            updater = subprocess.Popen(
                [*shell, "-File", str(helper), "-ProcessId", str(process.pid), "-ProcessStart", begun,
                 "-RunningExe", str(running), "-OriginalDigest", original, "-ExpectedDigest", "0" * 64,
                 "-ExpectedVersion", "9.9.9", "-InstalledVersion", "old", "-StageName", name],
                env=environment, stdout=report, stderr=subprocess.STDOUT)
            deadline = time.monotonic() + 150
            while not (stage / "ready.json").exists() and updater.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
        finally:
            (self.install.app / "quit").touch()
            process.wait(timeout=20)
        updater.wait(timeout=150)
        report.seek(0)
        output = report.read()
        receipt = stage / "result.json"
        result = json.loads(receipt.read_text(encoding="utf-8-sig")) if receipt.is_file() else None
        return updater.returncode, result, update_install._sha256(running) == original, output, stage

    def test_in_app_update_runs_the_administrator_pass_then_restarts_beamer(self):
        code, result, unchanged, output, stage = self.update(machine="child")
        self.assertEqual((code, result, unchanged), (0, None, False), output)
        self.assertEqual(self.wait_for_start(), ["new --task-start --hidden"])
        self.assertFalse((self.install.app / "stop").exists())
        self.assertLess(self.install.trace().index("maintenance"), self.install.trace().index("new --task-start --hidden"))
        self.assertFalse(stage.exists())

    def test_in_app_update_puts_the_previous_beamer_back_when_the_prompt_is_refused(self):
        code, result, unchanged, output, _ = self.update(machine=REFUSED)
        self.assertEqual((code, unchanged), (1, True), output)
        self.assertEqual(result, {"status": "failed", "error": "The installer returned exit code 5",
                                  "application_restored": True})
        self.assertEqual(self.wait_for_start(), ["old --task-start --update-failed 9.9.9"])
        self.assertEqual(self.install.registered("HKCU", "DisplayVersion"), "old")

    def test_in_app_update_puts_the_previous_beamer_back_when_the_administrator_pass_fails(self):
        code, result, unchanged, output, _ = self.update(machine="child", maintenance=1)
        self.assertEqual((code, unchanged), (1, True), output)
        self.assertEqual(result["error"], "The installer returned exit code 4")
        self.assertTrue(result["application_restored"])


@unittest.skipUnless(fixture.AVAILABLE, "Requires Windows, Inno Setup and the .NET Framework compiler")
class SecureDesktopChoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="beamer-choice-", ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.fixture = Path(folder.name).resolve()
        fixture.build(cls.fixture, secure=True)

    def requested(self, name, *switches, **facts):
        install = fixture.Install(self.fixture, name)
        install.register("HKLM64")
        self.assertEqual(install.run(*switches, **facts), 0)
        log = install.log.read_text(errors="replace")
        self.assertNotIn("/BEAMERSECUREOFF=1", log)
        self.announced = secure_settings.APPROVE_AGAIN in log
        return "/BEAMERSECURE=1" in log

    def test_an_installed_service_is_always_updated_and_never_added_unasked(self):
        self.assertFalse(self.requested("fresh"))
        self.assertFalse(self.requested("fresh-no-tasks", "/TASKS="))
        self.assertTrue(self.requested("asked", "/TASKS=securedesktop"))
        for service in ("disabled", "automatic", "unfinished"):
            self.assertTrue(self.requested(service, service=service))
            self.assertTrue(self.requested(service + "-no-tasks", "/TASKS=", service=service))

    def test_a_quiet_update_logs_that_approvals_end_only_when_they_do(self):
        for service, scheme, expected in (("", "", False), ("disabled", "", False), ("automatic", "", True),
                                          ("automatic", 1, True), ("automatic", 2, False), ("unfinished", "", True)):
            with self.subTest(service=service, scheme=scheme):
                self.requested(f"log-{service}-{scheme}", service=service, scheme=scheme)
                self.assertIs(self.announced, expected)

    def test_the_page_comes_first_and_cancel_changes_nothing(self):
        for service, scheme, shown in (("automatic", "", True), ("disabled", "", False), ("automatic", 2, False)):
            with self.subTest(service=service, scheme=scheme):
                install = fixture.Install(self.fixture, f"page-{service}-{scheme}")
                before = sorted(install.base.rglob("*"))
                text, code = fixture.first_page(install, service=service, scheme=scheme)
                self.assertIs(secure_settings.APPROVE_AGAIN in text, shown, text)
                self.assertIn("Cancel", text)
                self.assertNotEqual(code, 0)
                self.assertEqual([path for path in sorted(install.base.rglob("*"))
                                  if path != install.log and install.temporary not in path.parents], before)


@unittest.skipUnless(fixture.AVAILABLE, "Requires Windows, Inno Setup and the .NET Framework compiler")
class AdministratorEnvironmentTests(unittest.TestCase):
    def test_programs_the_administrator_pass_starts_get_only_the_systems_settings(self):
        with tempfile.TemporaryDirectory(prefix="beamer-env-", ignore_cleanup_errors=True) as folder:
            folder = Path(folder).resolve()
            source = (fixture.WIN_APP / "Beamer-Setup.iss").read_text(encoding="utf-8")
            code = source[source.index("function SetEnvironmentVariable("):source.index("function InitializeMachinePass")]
            report = folder / "report.txt"
            (folder / "probe.iss").write_text(
                "[Setup]\nAppName=Beamer probe\nAppVersion=1\nDefaultDirName={tmp}\nPrivilegesRequired=lowest\n"
                "ArchitecturesInstallIn64BitMode=x64compatible\nOutputDir=.\nOutputBaseFilename=probe\nUninstallable=no\n[Code]\n" + code +
                "function InitializeSetup: Boolean;\nvar Code: Integer;\nbegin\n  Result := False;\n"
                "  if UseSystemEnvironment then\n"
                f"    Exec(ExpandConstant('{{cmd}}'), '/D /C set > \"{report}\"', '', SW_HIDE, ewWaitUntilTerminated, Code);\nend;\n",
                encoding="utf-8")
            fixture._run([fixture.ISCC, "/Qp", folder / "probe.iss"])
            names = ("PATH", "PSModulePath", "windir", "ComSpec", "COR_ENABLE_PROFILING", "COR_PROFILER",
                     "COR_PROFILER_PATH", "COR_PROFILER_PATH_32", "COR_PROFILER_PATH_64")
            environment = {key: value for key, value in os.environ.items() if key.upper() not in {n.upper() for n in names}}
            environment.update(dict.fromkeys(names, str(folder / "synthetic")))
            subprocess.run([str(folder / "probe.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES"], env=environment, timeout=60)
            found = {line.split("=", 1)[0].upper(): line.split("=", 1)[1]
                     for line in report.read_text(errors="replace").splitlines() if "=" in line}
        windows = os.environ["SystemRoot"].lower()
        system = windows + "\\system32"
        self.assertEqual({name: found.get(name.upper(), "").lower() for name in names}, {
            "PATH": f"{system};{windows};{system}\\wbem",
            "PSModulePath": system + "\\windowspowershell\\v1.0\\modules",
            "windir": windows, "ComSpec": system + "\\cmd.exe",
            **dict.fromkeys(names[4:], "")})


class WingetManifestTests(unittest.TestCase):
    def test_manifests_leave_winget_reading_setup_exit_codes(self):
        manifests = list((fixture.ROOT / "docs/release/winget-template").glob("*.installer.yaml"))
        manifests += list((fixture.ROOT / "winget/manifests").rglob("*.installer.yaml"))
        self.assertGreater(len(manifests), 1)
        for path in manifests:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name, version=path.parent.name):
                self.assertIn("InstallerType: inno", text)
                self.assertNotIn("InstallerSuccessCodes", text)
                self.assertNotIn("ExpectedReturnCodes", text)


if __name__ == "__main__":
    unittest.main()
