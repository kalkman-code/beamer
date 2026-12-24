"""Ordinary-user updater boundaries, with every Windows operation mocked."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from win_app import update_install


class Process:
    def __init__(self):
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 1

    def wait(self, timeout=None):
        return self.returncode


class WindowsUpdateInstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(mock.patch.dict(os.environ, {'LOCALAPPDATA': str(self.root)}))
        self.updates = self.root / 'Beamer' / 'Updates'
        self.asset = self.root / 'Beamer-Setup-1.6.0.exe'
        self.asset.write_bytes(b'synthetic signed installer')
        self.digest = hashlib.sha256(self.asset.read_bytes()).hexdigest()
        self.app = self.root / 'installed' / 'Beamer.exe'
        self.app.parent.mkdir()
        self.app.write_bytes(b'synthetic existing application')
        self.native_scripts = []
        self.stages = []
        self.installed_version = '1.5.5'
        self.reported_version = None
        self.process = Process()
        self.popen = mock.Mock(side_effect=self.start_helper)
        self.runner = mock.Mock(side_effect=self.prepare_native)

    def prepare_native(self, command, **kwargs):
        script = command[-1]
        self.native_scripts.append(script)
        name = re.search(r"\$stageName = '(BeamerUpdate-[a-f0-9]{32})'", script).group(1)
        stage = self.updates / name
        stage.mkdir(parents=True)
        (stage / '.beamer-update').write_text(name, encoding='utf-8')
        version = re.search(r"\$expectedVersion = '([^']+)'", script).group(1)
        shutil.copyfile(self.asset, stage / ('Beamer-Setup-' + version + '.exe'))
        self.stages.append(stage)
        return subprocess.CompletedProcess(command, 0, json.dumps({
            # Beamer.exe's ProductVersion, from the version resource build.spec writes.
            'stage': str(stage), 'process_start': '123456789', 'installed_version': self.installed_version if self.reported_version is None else self.reported_version,
        }), '')

    def start_helper(self, command, **kwargs):
        helper = Path(command[command.index('-File') + 1])
        (helper.parent / 'ready.json').write_text(json.dumps({
            'stage': helper.parent.name, 'pid': 412,
        }), encoding='utf-8')
        return self.process

    def prepare(self, **kwargs):
        return update_install.prepare_update(self.asset, '1.6.0', self.digest,
            self.app, pid=412, running_version=self.installed_version, runner=self.runner,
            popen=self.popen, **kwargs)

    def test_prepare_stages_without_starting_or_depending_on_original_download(self):
        prepared = self.prepare()
        self.popen.assert_not_called()
        self.assertTrue(prepared.helper.is_file())
        self.asset.unlink()
        self.assertIs(prepared.launch(), True)
        self.assertTrue((prepared.helper.parent / 'Beamer-Setup-1.6.0.exe').is_file())
        command = self.popen.call_args.args[0]
        self.assertIn('412', command)
        self.assertIn('123456789', command)
        self.assertIn(self.digest, command)
        self.assertEqual(self.popen.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertNotEqual(self.popen.call_args.kwargs['creationflags'], 0)
        self.assertEqual(self.popen.call_args.kwargs['env']['PYINSTALLER_RESET_ENVIRONMENT'], '1')
        self.assertEqual(Path(self.popen.call_args.kwargs['cwd']), self.updates)
        self.assertFalse(prepared.cleanup())
        with self.assertRaisesRegex(OSError, 'already launched'):
            prepared.launch()

    def test_invalid_inputs_and_changed_download_never_start_native_work(self):
        cases = ({'version': '1.6.0;bad'}, {'digest': 'not-a-hash'}, {'pid': 0}, {'pid': True})
        for changes in cases:
            values = dict(asset_path=self.asset, version='1.6.0', digest=self.digest,
                          running_exe=self.app, pid=412, running_version='1.5.5', runner=self.runner, popen=self.popen)
            values.update(changes)
            with self.subTest(changes=changes), self.assertRaises((ValueError, OSError)):
                update_install.prepare_update(**values)
        self.asset.write_bytes(b'tampered')
        with self.assertRaisesRegex(OSError, 'SHA-256'):
            self.prepare()
        self.runner.assert_not_called()
        self.popen.assert_not_called()

    def test_portable_application_is_not_replaced_by_installer(self):
        (self.app.parent / 'Beamer.portable').touch()
        with self.assertRaisesRegex(OSError, 'Portable'):
            self.prepare()
        self.runner.assert_not_called()

    def test_installed_version_prevents_stale_equal_or_downgraded_offers(self):
        for current in ('1.6.0', '1.6.1', '2.0.0', 'unknown'):
            with self.subTest(current=current):
                self.installed_version = current
                with self.assertRaisesRegex(OSError, 'not newer'):
                    self.prepare()
        self.runner.assert_not_called()
        self.popen.assert_not_called()

    def test_prerelease_order_uses_the_shared_update_policy(self):
        for current, offered, accepted in (
            ('1.6.0-alpha.1', '1.6.0-alpha.2', True),
            ('1.6.0-alpha.2', '1.6.0-beta.1', True),
            ('1.6.0-beta.9', '1.6.0-rc.1', True),
            ('1.6.0-rc.1', '1.6.0', True),
            ('1.6.0-rc.2', '1.6.0-beta.10', False),
            ('1.6.0-beta.10', '1.6.0-beta.2', False),
            ('1.5.5', '1.6.0-beta.1', False),
        ):
            with self.subTest(current=current, offered=offered):
                self.installed_version = current
                if accepted:
                    prepared = update_install.prepare_update(self.asset, offered, self.digest,
                        self.app, pid=412, running_version=current, runner=self.runner, popen=self.popen)
                    prepared.cleanup()
                else:
                    calls = self.runner.call_count
                    with self.assertRaisesRegex(OSError, 'not newer'):
                        update_install.prepare_update(self.asset, offered, self.digest,
                            self.app, pid=412, running_version=current, runner=self.runner, popen=self.popen)
                    self.assertEqual(self.runner.call_count, calls)

    def test_updates_stage_in_beamers_own_folder_never_temp(self):
        with mock.patch.object(tempfile, 'gettempdir', return_value=str(self.app.parent)):
            prepared = self.prepare()
        self.assertEqual(prepared.helper.parent.parent, self.updates)
        script = self.native_scripts[0]
        self.assertIn('$stagePath = ' + update_install._quote(prepared.helper.parent), script)
        self.assertLess(script.index('Initialize-UpdateRoot (Split-Path -Parent $stagePath)'),
                        script.index('[System.IO.Directory]::CreateDirectory($stagePath, $acl)'))
        helper = prepared.helper.read_text(encoding='utf-8-sig')
        self.assertLess(helper.index('Assert-UpdateRoot (Split-Path -Parent $Stage)'), helper.index('Open-VerifiedInstaller $Installer'))
        self.assertEqual(helper.count('Assert-UpdateRoot (Split-Path -Parent $Stage)'), 2)
        self.assertNotIn('gettempdir', Path(update_install.__file__).read_text(encoding='utf-8'))
        self.assertTrue(prepared.cleanup())
        self.assertFalse(prepared.helper.parent.exists())
        self.assertTrue(self.updates.is_dir())

    def test_default_installation_may_hold_the_update_folder_but_not_the_reverse(self):
        default = self.root / 'Beamer' / 'Beamer.exe'
        default.parent.mkdir()
        default.write_bytes(b'synthetic existing application')
        self.app = default
        self.prepare().cleanup()
        inside = self.updates / 'app' / 'Beamer.exe'
        inside.parent.mkdir(parents=True)
        inside.write_bytes(b'synthetic existing application')
        self.app = inside
        calls = self.runner.call_count
        with self.assertRaisesRegex(OSError, 'must be separate'):
            self.prepare()
        self.assertEqual(self.runner.call_count, calls)

    def test_missing_or_relative_local_app_data_is_refused_before_native_work(self):
        for value in ('', 'relative\\folder'):
            with self.subTest(value=value), mock.patch.dict(os.environ, {'LOCALAPPDATA': value}):
                with self.assertRaisesRegex(OSError, 'LOCALAPPDATA'):
                    self.prepare()
        self.runner.assert_not_called()

    def test_stale_failed_stages_are_swept_and_everything_else_kept(self):
        self.updates.mkdir(parents=True)
        def stage(name, age_days, marker=True):
            folder = self.updates / name
            folder.mkdir()
            if marker:
                (folder / '.beamer-update').write_text(name, encoding='utf-8')
            (folder / 'previous.zip').write_bytes(b'recovery')
            when = update_install.time.time() - age_days * 86400
            os.utime(folder, (when, when))
            return folder
        old = stage('BeamerUpdate-' + 'a' * 32, 8)
        recent = stage('BeamerUpdate-' + 'b' * 32, 1)
        foreign = stage('BeamerUpdate-' + 'c' * 32, 30, marker=False)
        other = stage('my-files', 30)
        prepared = self.prepare()
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists() and foreign.exists() and other.exists())
        self.assertTrue(prepared.helper.is_file())
        prepared.cleanup()

    def test_failed_preparation_removes_its_stage_and_keeps_the_folder(self):
        def refuse(command, **kwargs):
            self.prepare_native(command, **kwargs)
            return subprocess.CompletedProcess(command, 0, json.dumps({
                'stage': str(self.stages[-1]), 'process_start': '123456789', 'installed_version': '1.5.4'}), '')
        self.runner.side_effect = refuse
        with self.assertRaisesRegex(OSError, 'does not report the version'):
            self.prepare()
        self.assertFalse(self.stages[-1].exists())
        self.assertTrue(self.updates.is_dir())
        self.popen.assert_not_called()

    def test_unsigned_or_wrong_signer_is_a_preparation_failure(self):
        self.runner.side_effect = None
        self.runner.return_value = subprocess.CompletedProcess([], 1, '', 'Installer signature is not valid')
        with self.assertRaisesRegex(OSError, 'signature'):
            self.prepare()
        self.popen.assert_not_called()

    def test_preparation_script_uses_private_user_acl_and_verifies_staged_identity(self):
        prepared = self.prepare()
        script = self.native_scripts[0]
        self.assertIn('[System.Security.Principal.WindowsIdentity]::GetCurrent()', script)
        self.assertIn('IsInRole', script)
        self.assertIn('D:P', script)
        self.assertIn('RawSecurityDescriptor', script)
        self.assertIn('DiscretionaryAclProtected', script)
        self.assertNotIn('$env:ProgramData', script)
        self.assertNotIn('-Verb RunAs', script)
        self.assertNotIn('-EncodedCommand', self.runner.call_args.args[0])
        self.assertIn('Assert-PlainPath', script)
        self.assertIn('Get-AuthenticodeSignature -LiteralPath', script)
        self.assertIn(update_install.SIGNER_THUMBPRINT, script)
        # Every version read goes through Get-ProductVersion: a raw read keeps Inno's padding.
        for text in (script, update_install._HELPER):
            self.assertEqual(text.count('GetVersionInfo('), text.count('function Get-ProductVersion'))
        self.assertIn('if ((Get-ProductVersion $Path) -cne $Version)', script)
        self.assertIn('installed_version=(Get-ProductVersion $running)', script)
        self.assertIn('if ((Get-ProductVersion $RunningExe) -cne $InstalledVersion)', update_install._HELPER)
        self.assertIn('[System.IO.FileShare]::Read', script)
        self.assertLess(script.index('[System.IO.File]::Copy'), script.index('$verified = Open-VerifiedInstaller'))
        self.assertLess(script.index('$verified = Open-VerifiedInstaller'), script.index('ConvertTo-Json'))
        self.assertTrue(prepared.cleanup())
        self.assertFalse(prepared.helper.parent.exists())

    def test_running_exe_without_matching_product_version_is_refused_before_launch(self):
        # A Beamer.exe without the version resource reports ''; any other version is another build.
        for reported in ('', '1.5.4'):
            with self.subTest(reported=reported):
                self.reported_version = reported
                with self.assertRaisesRegex(OSError, 'does not report the version'):
                    self.prepare()
                self.assertFalse(self.stages[-1].exists())
        self.popen.assert_not_called()

    def test_cleanup_refuses_a_changed_stage_marker(self):
        prepared = self.prepare()
        marker = prepared.helper.parent / '.beamer-update'
        marker.write_text('not this update', encoding='utf-8')
        with self.assertRaisesRegex(OSError, 'marker changed'):
            prepared.cleanup()
        self.assertTrue(prepared.helper.is_file())

    def test_windows_powershell_never_inherits_powershell_7_modules(self):
        with mock.patch.dict(os.environ, {'PSModulePath': r'C:\Program Files\PowerShell\7\Modules'}):
            prepared = self.prepare()
            prepared.launch()
        for call in (self.runner.call_args, self.popen.call_args):
            self.assertIn('PATH', {key.upper() for key in call.kwargs['env']})
            self.assertNotIn('PSMODULEPATH', {key.upper() for key in call.kwargs['env']})

    def test_signer_pin_matches_the_existing_windows_signing_contract(self):
        text = (Path(__file__).parents[1] / 'build_signing.ps1').read_text(encoding='utf-8')
        self.assertIn(update_install.SIGNER_THUMBPRINT, text)

    def test_unexpected_stage_receipt_cannot_remove_an_unrelated_directory(self):
        innocent = self.updates / 'my-files'
        innocent.mkdir(parents=True)
        keep = innocent / 'keep.txt'
        keep.write_text('keep', encoding='utf-8')
        self.runner.side_effect = None
        self.runner.return_value = subprocess.CompletedProcess([], 0,
            json.dumps({'stage': str(innocent), 'process_start': '123456789'}), '')
        with self.assertRaisesRegex(OSError, 'staging receipt'):
            self.prepare()
        self.assertEqual(keep.read_text(encoding='utf-8'), 'keep')

    def test_helper_signature_failure_does_not_allow_the_application_to_quit(self):
        prepared = self.prepare()
        def fail(command, **kwargs):
            (prepared.helper.parent / 'result.json').write_text(json.dumps({
                'status': 'failed', 'error': 'Staged installer signature changed',
            }), encoding='utf-8')
            self.process.returncode = 1
            return self.process
        self.popen.side_effect = fail
        with self.assertRaisesRegex(OSError, 'signature changed'):
            prepared.launch()
        self.assertFalse(prepared.helper.parent.exists())

    def test_readiness_timeout_cancels_and_stops_only_its_helper(self):
        prepared = self.prepare()
        self.popen.side_effect = None
        self.popen.return_value = self.process
        with mock.patch.object(update_install.time, 'monotonic', side_effect=[0, 31]), \
                mock.patch.object(update_install.time, 'sleep'):
            with self.assertRaisesRegex(OSError, 'ready'):
                prepared.launch()
        self.assertTrue(self.process.terminated)
        self.assertFalse(prepared.helper.parent.exists())

    def test_helper_on_a_slow_computer_may_take_longer_than_five_seconds(self):
        prepared = self.prepare()
        self.popen.side_effect = None
        self.popen.return_value = self.process
        clock = [0.]

        def wait(_seconds):
            clock[0] += 5
            if clock[0] >= 25:
                self.start_helper(['-File', str(prepared.helper)])

        with mock.patch.object(update_install.time, 'monotonic', side_effect=lambda: clock[0]), \
                mock.patch.object(update_install.time, 'sleep', side_effect=wait):
            self.assertIs(prepared.launch(), True)

    def test_receipt_held_for_a_moment_by_a_virus_scanner_is_read_again(self):
        prepared = self.prepare()
        read, held = Path.read_text, []

        def scanned(path, *arguments, **options):
            if path.name == 'ready.json' and not held:
                held.append(path)
                raise PermissionError(13, 'Permission denied', str(path))
            return read(path, *arguments, **options)

        with mock.patch.object(Path, 'read_text', scanned):
            self.assertIs(prepared.launch(), True)
        self.assertEqual(len(held), 1)

    def test_changed_ready_receipt_is_not_accepted(self):
        prepared = self.prepare()
        def wrong(command, **kwargs):
            (prepared.helper.parent / 'ready.json').write_text('{"stage":"wrong","pid":412}')
            return self.process
        self.popen.side_effect = wrong
        with self.assertRaisesRegex(OSError, 'readiness receipt'):
            prepared.launch()
        self.assertTrue(self.process.terminated)

    def test_helper_publishes_complete_ready_and_failure_receipts_atomically(self):
        prepared = self.prepare()
        script = prepared.helper.read_text(encoding='utf-8-sig')
        self.assertIn('function Publish-Receipt', script)
        function = script[script.index('function Publish-Receipt'):script.index('$installerLock = $null')]
        self.assertIn('[System.IO.File]::WriteAllText($temporary', function)
        self.assertIn('[System.IO.File]::Move($temporary', function)
        self.assertLess(function.index('WriteAllText'), function.index('::Move'))
        self.assertIn("Publish-Receipt 'ready.json'", script)
        self.assertIn("Publish-Receipt 'result.json'", script)
        self.assertNotIn("Set-Content -LiteralPath (Join-Path $Stage 'ready.json')", script)
        self.assertNotIn("Set-Content -LiteralPath (Join-Path $Stage 'result.json')", script)
        prepared.cleanup()

    def test_every_quote_mark_powershell_knows_is_kept_as_text(self):
        for mark in "'\u2018\u2019\u201a\u201b":
            with self.subTest(mark=ascii(mark)):
                self.assertEqual(update_install._quote(f"C:\\O{mark}Brien"), f"'C:\\O{mark}{mark}Brien'")

    @unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell')
    def test_rollback_passes_over_a_file_explorer_holds_that_did_not_change(self):
        prepared = self.prepare()
        script = prepared.helper.read_text(encoding='utf-8-sig').replace('\r\n', '\n')
        prepared.cleanup()
        digest = script[script.index('function Read-Digest'):]
        digest = digest[:digest.index('\n}') + 2]
        start = script.index("            foreach ($item in Get-ChildItem -LiteralPath $restore -Force) {")
        loop = script[start:script.index('            $restored =', start)]
        directory, restore = self.root / 'app', self.root / 'restore'
        for folder, version in ((directory, 'new'), (restore, 'old')):
            folder.mkdir()
            (folder / 'BeamerShell-0.dll').write_text('same')
            (folder / 'LICENSE').write_text(version)
        command = '\n'.join((
            "$ErrorActionPreference = 'Stop'", digest,
            f"$directory = {update_install._quote(directory)}", f"$restore = {update_install._quote(restore)}",
            "$held = [IO.File]::Open((Join-Path $directory 'BeamerShell-0.dll'), 'Open', 'Read', 'Read')",
            "try {", loop, "} finally { $held.Dispose() }"))
        path = self.root / 'rollback.ps1'
        path.write_text(command, encoding='utf-8-sig')
        result = subprocess.run([
            os.path.join(os.environ['SystemRoot'], 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe'),
            '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(path)],
            capture_output=True, text=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((directory / 'LICENSE').read_text(), 'old')

    def test_launch_ignores_partial_temporary_receipt_until_atomic_publication(self):
        prepared = self.prepare()
        temporary = prepared.helper.parent / '.receipt-fixture.tmp'
        def start(command, **kwargs):
            temporary.write_text('{"stage":', encoding='utf-8')
            return self.process
        def publish(_delay):
            temporary.write_text(json.dumps({'stage': prepared.helper.parent.name, 'pid': 412}), encoding='utf-8')
            temporary.rename(prepared.helper.parent / 'ready.json')
        self.popen.side_effect = start
        with mock.patch.object(update_install.time, 'sleep', side_effect=publish):
            self.assertIs(prepared.launch(), True)
        self.assertFalse(temporary.exists())

    def test_failed_spawn_cleans_only_unlaunched_staging(self):
        prepared = self.prepare()
        self.popen.side_effect = OSError('synthetic spawn refusal')
        with self.assertRaisesRegex(OSError, 'spawn refusal'):
            prepared.launch()
        self.assertFalse(prepared.helper.parent.exists())
        self.assertTrue(self.asset.is_file())
        self.assertTrue(self.app.is_file())

    def test_helper_locks_rechecks_waits_and_archives_before_updater_only_install(self):
        prepared = self.prepare()
        script = prepared.helper.read_text(encoding='utf-8')
        self.assertIn('$installerLock = Open-VerifiedInstaller', script)
        self.assertIn('StartTime.ToFileTimeUtc', script)
        self.assertIn('WaitForExit(120000)', script)
        self.assertIn('cancelled', script)
        self.assertIn('CreateEntryFromFile', script)
        self.assertIn("'/RELAUNCH=1'", script)
        self.assertIn("'/NORESTARTAPPLICATIONS'", script)
        self.assertIn('/UPDATEEXE=', script)
        self.assertLess(script.index('$installerLock = Open-VerifiedInstaller'), script.index("'ready.json'"))
        self.assertLess(script.index('WaitForExit(120000)'), script.index('CreateEntryFromFile'))
        self.assertLess(script.index('CreateEntryFromFile'), script.index('Start-Process -FilePath $Installer'))
        self.assertNotIn('CreateFromDirectory', script)
        self.assertNotIn('settings.json', script)
        self.assertIn('ExtractToDirectory', script)
        self.assertEqual(script.count('Start-Process -FilePath $RunningExe'), 1)
        self.assertLess(script.index('} elseif ($closed) {'), script.index('Start-Process -FilePath $RunningExe'))
        rollback = script[script.index('if ($installationStarted -and $backupValid)'):]
        self.assertLess(rollback.index('-ieq (Split-Path -Parent $Stage)) { continue }'), rollback.index('-Recurse -Force'))
        prepared.cleanup()

    def test_installer_relaunch_requires_signed_updater_and_matching_destination(self):
        text = (Path(__file__).parents[1] / 'Beamer-Setup.iss').read_text(encoding='utf-8')
        relaunch = text[text.index('procedure RelaunchBeamer;'):text.index('procedure CurStepChanged(')]
        self.assertEqual(relaunch.count('#ifdef SignInstaller'), 2)
        self.assertIn('if not (IsUpdateRelaunch or IsSilentUpgrade) then Exit;', relaunch)
        self.assertRegex(relaunch, r"ExecAsOriginalUser\(.*'--task-start --hidden'")
        self.assertIn('{param:RELAUNCH|0}', text)
        self.assertIn('{param:UPDATEEXE|}', text)
        self.assertIn('Update destination differs from the running Beamer installation', text)
        self.assertIn('PrivilegesRequired=lowest', text)
        self.assertIn('Type: filesandordirs; Name: "{localappdata}\\Beamer\\Updates"',
                      text[text.index('[UninstallDelete]'):text.index('[InstallDelete]')])


@unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell')
class NativeWindowsVersionTests(unittest.TestCase):
    """The shipped PowerShell, run for real: the version reads that once refused every update."""

    def powershell(self, *arguments):
        return subprocess.run([update_install._powershell(), '-NoProfile', '-NonInteractive', *arguments],
                              capture_output=True, text=True, timeout=60, env=update_install._powershell_env(),
                              creationflags=update_install._NO_WINDOW)

    def test_padded_and_missing_product_versions_read_as_plain_text(self):
        with tempfile.TemporaryDirectory() as folder:
            no_resource = Path(folder) / 'Beamer.exe'
            no_resource.write_bytes(b'no version resource')
            script = (update_install._VERIFY
                      + "\n(ConvertTo-PlainVersion ('1.6.1' + (' ' * 44))) + '|'"
                      + " + (ConvertTo-PlainVersion $null) + '|'"
                      + " + (ConvertTo-PlainVersion '1.6.1-rc.2') + '|'"
                      + " + (Get-ProductVersion " + update_install._quote(no_resource) + ") + '|'")
            result = self.powershell('-Command', script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '1.6.1||1.6.1-rc.2||')

    def test_helper_binds_an_empty_installed_version(self):
        # launch() passes ProductVersion as its own argument; an empty one must still bind.
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / 'probe.ps1'
            script.write_text("param([string]$InstalledVersion, [string]$StageName)\n"
                              "'[' + $InstalledVersion + '][' + $StageName + ']'\n", encoding='utf-8-sig')
            result = self.powershell('-File', str(script), '-InstalledVersion', '', '-StageName', 'BeamerUpdate-x')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '[][BeamerUpdate-x]')


@unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell and ACLs')
class NativeWindowsUpdateRootTests(unittest.TestCase):
    """The shipped update-folder checks, run for real against real DACLs and junctions."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temporary.cleanup)
        self.local = Path(temporary.name)
        self.root = self.local / 'Beamer' / 'Updates'

    def powershell(self, body):
        return subprocess.run([update_install._powershell(), '-NoProfile', '-NonInteractive', '-Command',
                               "$ErrorActionPreference = 'Stop'\n" + update_install._VERIFY + '\n' + body],
                              capture_output=True, text=True, timeout=60, env=update_install._powershell_env(),
                              creationflags=update_install._NO_WINDOW)

    def initialize(self):
        return self.powershell('Initialize-UpdateRoot ' + update_install._quote(self.root)
                               + '\n(Get-Acl -LiteralPath ' + update_install._quote(self.root) + ').Sddl')

    def assert_private(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        sid = self.powershell('[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value').stdout.strip()
        self.assertEqual(result.stdout.strip().splitlines()[-1].split('G:')[0].split('D:')[0], 'O:' + sid)
        dacl = result.stdout.strip().split('D:', 1)[1]
        self.assertIn('P', dacl[:dacl.index('(')], dacl)
        self.assertEqual(sorted(dacl[dacl.index('('):].strip('()').split(')(')),
                         sorted(['A;OICI;FA;;;' + sid, 'A;OICI;FA;;;SY', 'A;OICI;FA;;;BA']))

    def icacls(self, *arguments):
        subprocess.run(['icacls', str(self.root), *arguments], check=True, capture_output=True, timeout=60,
                       creationflags=update_install._NO_WINDOW)

    def test_fresh_folder_is_created_private(self):
        self.assert_private(self.initialize())
        self.assertTrue(self.root.is_dir())

    def test_existing_private_folder_is_accepted_unchanged(self):
        first = self.initialize()
        self.assert_private(first)
        (self.root / 'keep.txt').write_text('keep', encoding='utf-8')
        second = self.initialize()
        self.assert_private(second)
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual((self.root / 'keep.txt').read_text(encoding='utf-8'), 'keep')

    def test_widened_folder_is_refused_not_repaired(self):
        for widen in (('/grant', '*S-1-5-32-545:(OI)(CI)(RX)'), ('/grant', '*S-1-1-0:(OI)(CI)(M)'), ('/inheritance:e',),
                      ('/deny', '*S-1-1-0:(OI)(CI)(W)'), ('/grant', '*S-1-1-0:(OI)(CI)(IO)(M)')):
            with self.subTest(widen=widen):
                self.assert_private(self.initialize())
                self.icacls(*widen)
                before = self.powershell('(Get-Acl -LiteralPath ' + update_install._quote(self.root) + ').Sddl').stdout
                result = self.initialize()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('permits another account', result.stderr)
                after = self.powershell('(Get-Acl -LiteralPath ' + update_install._quote(self.root) + ').Sddl').stdout
                self.assertEqual(before, after)
                subprocess.run(['icacls', str(self.root), '/reset'], check=True, capture_output=True, timeout=60,
                       creationflags=update_install._NO_WINDOW)
                self.root.rmdir()

    def set_dacl(self, path, sddl):
        import ctypes
        advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
        descriptor = ctypes.c_void_p()
        self.assertTrue(advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None))
        try:
            self.assertTrue(advapi32.SetFileSecurityW(str(path), 4, descriptor), ctypes.get_last_error())
        finally:
            ctypes.windll.kernel32.LocalFree(descriptor)

    def test_callback_ace_is_refused(self):
        self.assert_private(self.initialize())
        sid = self.powershell('[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value').stdout.strip()
        self.set_dacl(self.root, 'D:P(A;OICI;FA;;;%s)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'
                                 '(XA;OICI;FA;;;WD;(Exists TSA://ProcUnique))' % sid)
        result = self.initialize()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('permits another account', result.stderr)

    def test_folder_owned_by_another_account_is_refused(self):
        self.assert_private(self.initialize())
        owner = subprocess.run(['icacls', str(self.root), '/setowner', '*S-1-5-32-544'], capture_output=True,
                               timeout=60, creationflags=update_install._NO_WINDOW)
        if owner.returncode:
            self.skipTest('only an administrator token may hand the folder to Administrators')
        result = self.initialize()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('belongs to another account', result.stderr)

    def test_writable_folder_above_is_refused(self):
        self.assert_private(self.initialize())
        subprocess.run(['icacls', str(self.root.parent), '/grant', '*S-1-1-0:(M)'], check=True, capture_output=True,
                       timeout=60, creationflags=update_install._NO_WINDOW)
        result = self.initialize()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('folder above', result.stderr)
        subprocess.run(['icacls', str(self.root.parent), '/remove:g', '*S-1-1-0'], check=True, capture_output=True,
                       timeout=60, creationflags=update_install._NO_WINDOW)
        # Inherit-only grants reach new children, not the folder itself, so they cannot rename Updates.
        subprocess.run(['icacls', str(self.root.parent), '/grant', '*S-1-1-0:(OI)(CI)(IO)(M)'], check=True,
                       capture_output=True, timeout=60, creationflags=update_install._NO_WINDOW)
        self.assertIn('(A;OICIIO;0x1301bf;;;WD)', self.powershell(
            '(Get-Acl -LiteralPath ' + update_install._quote(self.root.parent) + ').Sddl').stdout)
        self.assert_private(self.initialize())

    def test_junction_at_the_folder_or_its_parent_is_refused(self):
        elsewhere = self.local / 'elsewhere'
        elsewhere.mkdir()
        self.root.parent.mkdir()
        for link in (self.root, self.root.parent):
            with self.subTest(link=link.name):
                if link == self.root.parent:
                    link.rmdir()
                result = self.powershell('New-Item -ItemType Junction -Path ' + update_install._quote(link)
                                         + ' -Target ' + update_install._quote(elsewhere) + ' | Out-Null\n'
                                         + 'Initialize-UpdateRoot ' + update_install._quote(self.root))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('redirected paths', result.stderr)
                self.assertEqual(list(elsewhere.iterdir()), [])
                os.rmdir(link)
        self.assertTrue(elsewhere.is_dir())

    def test_refused_preparation_removes_its_stage_and_keeps_the_folder(self):
        if self.powershell('Assert-OrdinaryUser').returncode:
            self.skipTest('the updater refuses an administrator token; run this from a limited-token task')
        app = self.local / 'app' / 'Beamer.exe'
        app.parent.mkdir()
        shutil.copyfile(Path(update_install._powershell()).parents[2] / 'PING.EXE', app)
        asset = self.local / 'Beamer-Setup-1.6.0.exe'
        asset.write_bytes(b'an unsigned installer')
        child = subprocess.Popen([str(app), '-n', '60', '127.0.0.1'], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, creationflags=update_install._NO_WINDOW)
        self.addCleanup(child.wait, 10)
        self.addCleanup(child.kill)
        with mock.patch.dict(os.environ, {'LOCALAPPDATA': str(self.local)}):
            with self.assertRaisesRegex(OSError, 'signature is not valid'):
                update_install.prepare_update(asset, '1.6.0', hashlib.sha256(asset.read_bytes()).hexdigest(),
                                              app, pid=child.pid, running_version='1.5.5')
        self.assertEqual(list(self.root.iterdir()), [])
        self.assert_private(self.initialize())


if __name__ == '__main__':
    unittest.main()
