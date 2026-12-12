"""Setup's secure desktop steps (G8, 09-12-2026).

Started from PowerShell 7, Setup passed PS7's PSModulePath on to Manage-SecureDesktop.ps1 under
Windows PowerShell 5.1, which could not autoload Set-Acl, so Prepare failed every secure desktop
install and Setup threw the reason away. These pin the fix and its evidence trail.
"""

from pathlib import Path
import re
import unittest

WIN_APP = Path(__file__).resolve().parents[1]
SCRIPT = (WIN_APP / "Manage-SecureDesktop.ps1").read_text(encoding="utf-8")
SETUP = (WIN_APP / "Beamer-Setup.iss").read_text(encoding="utf-8")


class SecureSetupScriptTests(unittest.TestCase):
    def test_script_uses_only_system_modules_before_any_acl_cmdlet(self):
        reset = SCRIPT.index("$env:PSModulePath = Join-Path $PSHOME 'Modules'")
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

    def test_uninstall_removes_the_prepared_install_folder_only_when_empty(self):
        self.assertIn('Type: dirifempty; Name: "{commonpf64}\\Beamer Secure Desktop"', SETUP)
        self.assertNotIn('Type: filesandordirs; Name: "{commonpf64}', SETUP)


if __name__ == "__main__":
    unittest.main()
