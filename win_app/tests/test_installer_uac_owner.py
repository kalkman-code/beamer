"""Exercise installer ownership on a synthetic file without registering tasks or changing UAC."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

if os.name == 'nt':
    import pywintypes
    import win32api
    import win32con
    import win32file
    import win32security


@unittest.skipUnless(os.name == 'nt', 'requires Windows token and anonymous kernel-object APIs')
class InstallerUacOwnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        maintenance = Path(__file__).resolve().parents[1] / 'Install-Maintenance.ps1'
        source = "$ErrorActionPreference='Stop'\n. '" + str(maintenance).replace("'", "''") + "'\n" + r'''
$script:captured = $null
$actions = [pscustomobject]@{}
$actions | Add-Member ScriptMethod Create {
    param($type)
    return [pscustomobject]@{ Path=''; Arguments=''; WorkingDirectory='' }
}
$script:definition = [pscustomobject]@{
    RegistrationInfo=[pscustomobject]@{ Description='' }
    Principal=[pscustomobject]@{ UserId=''; LogonType=0; RunLevel=0 }
    Settings=[pscustomobject]@{ Enabled=$false; AllowDemandStart=$false; DisallowStartIfOnBatteries=$true; StopIfGoingOnBatteries=$true; ExecutionTimeLimit=''; MultipleInstances=0 }
    Actions=$actions
}
$script:folder = [pscustomobject]@{}
$script:folder | Add-Member ScriptMethod RegisterTaskDefinition {
    param($name, $definition, $flags, $userId, $password, $logonType, $sddl)
    $script:captured = $sddl
}
$script:scheduler = [pscustomobject]@{}
$script:scheduler | Add-Member ScriptMethod Connect {}
$script:scheduler | Add-Member ScriptMethod GetFolder { return $script:folder }
$script:scheduler | Add-Member ScriptMethod NewTask { return $script:definition }
function New-Object { param($ComObject)
    if ($ComObject -ne 'Schedule.Service') { throw 'Unexpected COM server' }
    return $script:scheduler
}
Update-BeamerGameInputRecovery
if (!$script:captured) { throw 'The real maintenance function did not register its descriptor' }
[Console]::WriteLine($script:captured)
'''
        with tempfile.TemporaryDirectory(prefix='beamer-owner-') as folder:
            script = Path(folder) / 'capture.ps1'
            script.write_text(source, encoding='utf-8-sig')
            result = subprocess.run(
                [shutil.which('powershell') or 'pwsh', '-NoProfile', '-NonInteractive',
                 '-ExecutionPolicy', 'Bypass', '-File', str(script)],
                capture_output=True, text=True, timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            result.stdout.strip(), win32security.SDDL_REVISION_1)
        cls.task_owner = descriptor.GetSecurityDescriptorOwner()

    def setUp(self):
        # SSH's full token can mask the installer bug. Only a duplicate thread token is reduced;
        # the process token, account policy and Task Scheduler are untouched.
        win32security.ImpersonateSelf(win32security.SecurityImpersonation)
        self.addCleanup(win32security.RevertToSelf)
        token = win32security.OpenThreadToken(
            win32api.GetCurrentThread(), win32con.TOKEN_ADJUST_PRIVILEGES | win32con.TOKEN_QUERY, True)
        self.addCleanup(token.Close)
        restore = win32security.LookupPrivilegeValue(None, 'SeRestorePrivilege')
        win32security.AdjustTokenPrivileges(token, False, [(restore, 0)])
        privileges = dict(win32security.GetTokenInformation(token, win32security.TokenPrivileges))
        self.assertFalse(privileges.get(restore, 0) & win32con.SE_PRIVILEGE_ENABLED)
        folder = tempfile.TemporaryDirectory(prefix='beamer-owner-target-')
        self.addCleanup(folder.cleanup)
        self.target = win32file.CreateFile(str(Path(folder.name) / 'owner.bin'),
            win32con.GENERIC_ALL, 0, None, win32con.CREATE_NEW, win32con.FILE_ATTRIBUTE_NORMAL, None)
        self.addCleanup(self.target.Close)
        descriptor = win32security.GetSecurityInfo(self.target, win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION)
        self.assertIsNotNone(descriptor.GetSecurityDescriptorOwner())

    def test_native_negative_control_rejects_system_owner_without_restore_privilege(self):
        system = win32security.ConvertStringSidToSid('S-1-5-18')
        with self.assertRaises(pywintypes.error) as error:
            win32security.SetSecurityInfo(self.target, win32security.SE_FILE_OBJECT,
                win32security.OWNER_SECURITY_INFORMATION, system, None, None, None)
        self.assertEqual(error.exception.winerror, 1307, 'expected ERROR_INVALID_OWNER')

    def test_real_maintenance_owner_is_assignable_without_restore_privilege(self):
        win32security.SetSecurityInfo(self.target, win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION, self.task_owner, None, None, None)
        actual = win32security.GetSecurityInfo(self.target, win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION).GetSecurityDescriptorOwner()
        self.assertEqual(actual, self.task_owner)


if __name__ == '__main__':
    unittest.main()
