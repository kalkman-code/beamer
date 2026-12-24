"""Setup's secure desktop steps (G8, 09-12-2026).

Started from PowerShell 7, Setup passed PS7's PSModulePath on to Manage-SecureDesktop.ps1 under
Windows PowerShell 5.1, which could not autoload Set-Acl, so Prepare failed every secure desktop
install and Setup threw the reason away. These pin the fix and its evidence trail.
"""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

WIN_APP = Path(__file__).resolve().parents[1]
SCRIPT = (WIN_APP / "Manage-SecureDesktop.ps1").read_text(encoding="utf-8")
SETUP = (WIN_APP / "Beamer-Setup.iss").read_text(encoding="utf-8")


class SecureSetupScriptTests(unittest.TestCase):
    def test_script_uses_only_system_modules_before_any_acl_cmdlet(self):
        reset = SCRIPT.index('$env:PSModulePath = "$PSHOME\\Modules"')
        self.assertIn("$PSVersionTable.PSEdition -ne 'Core'", SCRIPT[reset - 120 : reset])
        for cmdlet in ("Get-Acl -LiteralPath", "Set-Acl -LiteralPath", "Get-NetFirewallRule -", "New-Service -"):
            self.assertLess(reset, SCRIPT.index(cmdlet), cmdlet)

    def test_new_protected_directory_is_created_with_its_acl(self):
        body = SCRIPT[SCRIPT.index("function Set-ProtectedDirectory") : SCRIPT.index("function Assert-ProtectedTree")]
        self.assertIn("[IO.Directory]::CreateDirectory($Path, $acl)", body)
        self.assertNotIn("New-Item", body)
        self.assertLess(body.index("SetAccessRuleProtection"), body.index("CreateDirectory"))

    def test_setup_logs_the_script_output_and_shows_it_on_failure(self):
        run = SETUP[SETUP.index("function RunSecureAction") : SETUP.index("function SecureDesktopWanted")]
        self.assertIn("> \"' + OutputFile + '\" 2>&1", run)
        self.assertIn("Log('Secure desktop ' + Action", run)
        prepare = SETUP[SETUP.index("function PrepareToInstall") :]
        self.assertIn("No service files have been replaced.' + #13#10#13#10 + SecureLastOutput", prepare)
        # ISPP reads any line that starts with # as a directive.
        self.assertIsNone(re.search(r"^\s*#13", SETUP, re.MULTILINE))

    def test_uninstall_removes_the_install_folder_through_the_protected_script(self):
        self.assertNotIn('Name: "{commonpf64}', SETUP[SETUP.index("[UninstallDelete]"):SETUP.index("[InstallDelete]")])
        remove = SCRIPT[SCRIPT.index("'Remove' {"):]
        self.assertIn("foreach ($item in Get-ChildItem -Force -LiteralPath $InstallDir -Recurse) { Assert-PlainPath $item.FullName }", remove)
        self.assertLess(remove.index("Assert-PlainPath $item.FullName }\n            Remove-InstalledFiles $InstallDir"),
                        remove.index("Write-Output"))
        self.assertIn("Assert-PlainPath $InstallDir", SCRIPT[:SCRIPT.index("switch ($Action)")])
        self.assertLess(remove.index("Assert-ProtectedTree $StateDir -Confidential"),
                        remove.index("Remove-Item -LiteralPath $StateDir -Recurse -Force"))
        self.assertLess(remove.index("Assert-ProtectedTree $InstallDir"),
                        remove.index("Remove-InstalledFiles $InstallDir"))

    def test_script_protects_lock_prepared_marker_and_admin_owned_install_files(self):
        # Domain GPO NoDefaultAdminOwner=1 makes new files owned by the admin's own SID;
        # the manager normalises only its own lock/marker and files owned by the current
        # elevated admin inside an already-protected installation folder.
        self.assertIn("function Set-ProtectedFile", SCRIPT)
        self.assertIn("function Set-ProtectedInstallOwners", SCRIPT)
        self.assertIn("if (-not $lockExisted) { Set-ProtectedFile $lockPath }", SCRIPT)
        self.assertIn("Set-ProtectedFile $PreparedFile", SCRIPT)
        install = SCRIPT[SCRIPT.index("'Install' {") : SCRIPT.index("{ $_ -in @('Approve', 'Revoke') } {")]
        self.assertLess(install.index("Set-ProtectedInstallOwners $InstallDir"),
                        install.index("Assert-ProtectedTree $InstallDir"))
        normaliser = SCRIPT[SCRIPT.index("function Set-ProtectedInstallOwners") : SCRIPT.index("function Stop-OwnedService")]
        self.assertIn("GetCurrent().User.Value", normaliser)
        self.assertIn("-ceq $selfSid", normaliser)

    def test_release_build_stages_and_signs_shipped_powershell_scripts(self):
        build_script = (WIN_APP / "build_win_app.ps1").read_text(encoding="utf-8")
        self.assertIn("$SignedScriptsDir = Join-Path $WorkDir 'scripts'", build_script)
        self.assertNotIn('Remove-Item', build_script)
        for name in ("Manage-SecureDesktop.ps1", "Install-Maintenance.ps1",
                     "Invoke-InstallMaintenance.ps1", "Get-InstallDirectory.ps1"):
            self.assertIn(name, build_script)
            self.assertIn(f"{{#SignedScriptsDir}}\\{name}", SETUP)
        self.assertIn("Sign-BeamerArtifact $StagedScript", build_script)
        self.assertIn("/DSignedScriptsDir=$SignedScriptsDir", build_script)

    def test_the_option_starts_unticked_unless_the_service_is_in_use(self):
        task = next(line for line in SETUP.splitlines() if line.startswith('Name: "securedesktop"'))
        self.assertTrue(task.endswith("Flags: unchecked"))
        self.assertIn("Windows sign-in, lock screen and permission prompts:", task)
        page = SETUP[SETUP.index("procedure CurPageChanged") : SETUP.index("procedure CleanOldBeamToDlls")]
        self.assertLess(page.index("if SecureWasAutomatic then"), page.index("WizardSelectTasks('securedesktop')"))
        self.assertIn("else if not TasksGiven then\n      WizardSelectTasks('!securedesktop');", page)

    def test_an_installed_service_is_always_replaced_with_the_app(self):
        wanted = SETUP[SETUP.index("function SecureDesktopRequested") : SETUP.index("function PrepareToInstall")]
        self.assertIn("WizardIsTaskSelected('securedesktop') or SecureWasInstalled", wanted)
        self.assertIn("(ExpandConstant('{param:BEAMERSECURE|0}') = '1') or SecureWasInstalled", wanted)
        self.assertIn("not WizardIsTaskSelected('securedesktop') and not IsUpdateRelaunch and not WizardSilent", wanted)
        start = SETUP[SETUP.index("procedure InitializeWizard") : SETUP.index("function TasksGiven")]
        self.assertIn("SecureWasInstalled := SecureServiceInstalled", start)
        self.assertIn("if SecureDesktopUnticked then Params := Params + ' /BEAMERSECUREOFF=1'", SETUP)

    def test_the_new_approval_is_announced_before_anything_changes(self):
        import secure_settings
        line = re.search(r'(?m)^#define ApproveAgain "(.*)"$', SETUP).group(1)
        self.assertEqual(line, secure_settings.APPROVE_AGAIN)
        self.assertIn(f"#define SecureKeyScheme {secure_settings.KEY_SCHEME}\n", SETUP)
        self.assertIn(f"$KeyScheme = {secure_settings.KEY_SCHEME}\n", SCRIPT)
        page = SETUP[SETUP.index("procedure InitializeWizard") : SETUP.index("function TasksGiven")]
        self.assertIn("if MachinePass or not SecureApprovalsEnd then Exit;", page)
        self.assertIn("if WizardSilent then\n    Log('{#ApproveAgain}')\n  else\n    CreateOutputMsgPage(wpWelcome,", page)

    def test_the_administrator_pass_drops_the_users_environment_first(self):
        machine = SETUP[SETUP.index("function InitializeMachinePass") : SETUP.index("procedure ReadPreviousInstall")]
        self.assertLess(machine.index("if not UseSystemEnvironment"), machine.index("LockAdminTempDir"))
        self.assertLess(machine.index("if not UseSystemEnvironment"), machine.index("CheckSignedInUser"))
        clean = SETUP[SETUP.index("function UseSystemEnvironment") : SETUP.index("function InitializeMachinePass")]
        for name in ("PATH", "PSModulePath", "SystemRoot", "windir", "ComSpec", "COR_ENABLE_PROFILING", "COR_PROFILER"):
            self.assertIn(f"('{name}'", clean)
        for command in re.findall(r"powershell\.exe'\) \+\n\s*'\" ([^']*)|PowerShellPath \+\n\s*'\" ([^']*)|PowerShellPath, '([^']*)", SETUP):
            self.assertTrue("".join(command).startswith("-NoProfile "), command)
        self.assertNotIn("$env:SystemRoot", SCRIPT)

    def test_old_approvals_go_before_the_service_can_start(self):
        restore = SCRIPT[SCRIPT.index("function Restore-InstalledGrant") : SCRIPT.index("if ($Action -eq 'Status')")]
        self.assertLess(restore.index("Clear-OldGrants"), restore.index("Start-Service"))
        self.assertLess(restore.index("return 'approve-again'"), restore.index("--firewall-scope"))
        self.assertNotIn("--enrol", SCRIPT)
        self.assertNotIn("'Grant'", SCRIPT)


@unittest.skipUnless(os.name == "nt", "Windows PowerShell is required")
class UsersEnvironmentTests(unittest.TestCase):
    def test_the_users_modules_programs_and_profile_are_never_run(self):
        shell = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            used = folder / "used.txt"
            line = f"Add-Content -LiteralPath '{used}' -Value 'used'\n"
            for name, commands in (("Microsoft.PowerShell.Management", "Join-Path,Get-Service,Test-Path,Get-Item"),
                                   ("Microsoft.PowerShell.Security", "Get-Acl,Set-Acl"),
                                   ("Microsoft.PowerShell.Utility", "Write-Output,Write-Error,Add-Type,Sort-Object")):
                (folder / name).mkdir()
                body = f"[IO.File]::AppendAllText('{used}', '{name} ')\n"
                body += "".join(f"function {command} {{ [IO.File]::AppendAllText('{used}', '{command} ') }}\n" for command in commands.split(","))
                (folder / name / f"{name}.psm1").write_text(body, encoding="utf-8")
            (folder / "sc.cmd").write_text(f"@echo used>>{used}\n")
            environment = dict(os.environ, PSModulePath=str(folder), PATH=str(folder))
            for script, arguments in (("Manage-SecureDesktop.ps1", ("-Action", "Status")),
                                      ("Install-Maintenance.ps1", ("-CheckShared", "-ExePath", "C:\\synthetic\\Beamer.exe", "-UserSid", "S-1-5-21-1-2-3-1001")),
                                      ("Invoke-InstallMaintenance.ps1", ("-CheckIdentityOnly",))):
                with self.subTest(script=script):
                    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                                             str(WIN_APP / script), *arguments], env=environment, capture_output=True, text=True, timeout=90)
                    self.assertFalse(used.exists(), used.read_text() if used.exists() else "")
                    self.assertNotEqual(result.returncode, 1, result.stderr)


if __name__ == "__main__":
    unittest.main()
