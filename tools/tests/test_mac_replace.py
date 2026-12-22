"""Exercise the real replacement script with synthetic bundles and signature commands."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(sys.platform == 'darwin', 'requires macOS bundle tools')
class MacReplacementTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.apps = self.directory / 'Applications'
        self.apps.mkdir()
        self.destination = self.apps / 'Beamer.app'
        self.source = self.directory / 'candidate' / 'Beamer.app'
        self.user_copy = self.apps / 'My Beamer.app'
        for path, marker in ((self.destination, 'old'), (self.source, 'new'), (self.user_copy, 'user')):
            (path / 'Contents').mkdir(parents=True)
            (path / 'marker').write_text(marker)
            (path / 'Contents/Info.plist').write_text(
                '<?xml version="1.0"?><plist version="1.0"><dict>'
                '<key>CFBundleIdentifier</key><string>uk.co.kalkman.beamer</string></dict></plist>')
        self.bin = self.directory / 'bin'
        self.bin.mkdir()
        self.env = dict(os.environ, PATH=str(self.bin) + ':' + os.environ['PATH'],
                        HOME=str(self.directory), FIXTURE_DESTINATION=str(self.destination.resolve()))
        self.shim('codesign',
                  'if [ "$1" = -dvv ]; then\n'
                  '  printf "Authority=Developer ID Application: Toby Kalkman (YNL35YT683)\\nTeamIdentifier=YNL35YT683\\n" >&2\n'
                  'fi\n'
                  'exit 0')
        self.env['FIXTURE_SIGNATURE_CHECK'] = str(self.bin / 'codesign')
        self.script = self.directory / 'replacement-fixture.sh'
        script = (ROOT / 'tools/replace_mac_app.sh').read_text()
        self.script.write_text(script.replace('codesign --verify', '"$FIXTURE_SIGNATURE_CHECK" --verify'))

    def shim(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/bash\nset -e\n' + body + '\n')
        path.chmod(0o755)

    def run_replace(self):
        return subprocess.run(['/bin/bash', str(self.script),
                               str(self.source), str(self.destination)], env=self.env,
                              capture_output=True, text=True, timeout=15)

    def assert_apps(self, installed):
        self.assertEqual((self.destination / 'marker').read_text(), installed)
        self.assertEqual((self.user_copy / 'marker').read_text(), 'user')
        self.assertEqual(sorted(path.name for path in self.apps.iterdir()),
                         ['Beamer.app', 'My Beamer.app'])

    def test_two_updates_replace_one_destination_and_leave_user_copies(self):
        for marker in ('new', 'newer'):
            (self.source / 'marker').write_text(marker)
            result = self.run_replace()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assert_apps(marker)

    def test_failed_copy_leaves_old_install_and_no_loose_rollback(self):
        self.shim('ditto', 'exit 12')
        self.assertNotEqual(self.run_replace().returncode, 0)
        self.assert_apps('old')

    def test_failed_final_signature_restores_old_install(self):
        self.shim('codesign',
                  'if [ "$1" = -dvv ]; then\n'
                  '  printf "Authority=Developer ID Application: Toby Kalkman (YNL35YT683)\\nTeamIdentifier=YNL35YT683\\n" >&2\n'
                  '  exit 0\n'
                  'fi\n'
                  'for last; do :; done\n'
                  'if [ "$last" = "$FIXTURE_DESTINATION" ]; then exit 14; fi')
        self.assertNotEqual(self.run_replace().returncode, 0)
        self.assert_apps('old')

    def test_destination_symlink_is_refused_without_touching_its_target(self):
        import shutil
        shutil.rmtree(self.destination)
        self.destination.symlink_to(self.user_copy, target_is_directory=True)
        self.assertNotEqual(self.run_replace().returncode, 0)
        self.assertTrue(self.destination.is_symlink())
        self.assertEqual((self.user_copy / 'marker').read_text(), 'user')

    def test_failed_first_install_does_not_leave_an_invalid_application(self):
        import shutil
        shutil.rmtree(self.destination)
        self.shim('codesign',
                  'if [ "$1" = -dvv ]; then\n'
                  '  printf "Authority=Developer ID Application: Toby Kalkman (YNL35YT683)\\nTeamIdentifier=YNL35YT683\\n" >&2\n'
                  '  exit 0\n'
                  'fi\n'
                  'for last; do :; done\n'
                  'if [ "$last" = "$FIXTURE_DESTINATION" ]; then exit 14; fi')
        self.assertNotEqual(self.run_replace().returncode, 0)
        self.assertFalse(self.destination.exists())
        self.assertEqual([p.name for p in self.apps.iterdir()], ['My Beamer.app'])

    def test_concurrent_update_is_refused_without_removing_its_lock(self):
        lock = self.apps / '.Beamer-update.lock'
        lock.mkdir()
        self.assertNotEqual(self.run_replace().returncode, 0)
        self.assertTrue(lock.is_dir())
        self.assertEqual((self.destination / 'marker').read_text(), 'old')

    def run_local_installer(self):
        import shutil
        checkout = self.directory / 'checkout'
        mac = checkout / 'mac_app'
        tools = checkout / 'tools'
        mac.mkdir(parents=True)
        tools.mkdir()
        script = mac / 'Install-Beamer-Mac.command'
        script.write_text((ROOT / 'mac_app/Install-Beamer-Mac.command').read_text().replace(
            '/Applications', str(self.apps)))
        shutil.copyfile(ROOT / 'tools/replace_mac_app.sh', tools / 'replace_mac_app.sh')
        build = mac / 'build_dmg.sh'
        build.write_text('#!/bin/bash\nset -e\nbase="$(dirname "$0")"\n'
                         'mkdir "$base/build" "$base/dist"\n'
                         '/usr/bin/ditto "$FIXTURE_SOURCE" "$base/dist/Beamer.app"\n')
        build.chmod(0o755)
        self.shim('killall', 'exit 1')
        self.env['FIXTURE_SOURCE'] = str(self.source)
        result = subprocess.run(['/bin/bash', str(script)], env=self.env, input='\n',
                                capture_output=True, text=True, timeout=15)
        self.assertFalse((mac / 'build').exists())
        self.assertFalse((mac / 'dist').exists())
        return result

    def test_local_install_failure_cleans_managed_candidate_bundles(self):
        self.shim('xattr', 'exit 0')
        self.shim('codesign', 'exit 9')
        self.assertNotEqual(self.run_local_installer().returncode, 0)
        self.assert_apps('old')

    def test_attribute_failure_precedes_replacement_and_cleans_candidates(self):
        self.shim('xattr', 'exit 9')
        self.assertNotEqual(self.run_local_installer().returncode, 0)
        self.assert_apps('old')

    def test_replace_refuses_adhoc_or_self_signed_build_under_release_bundle_id(self):
        cases = (
            ('adhoc', 'Signature=adhoc\nTeamIdentifier=not set\n'),
            ('self-signed', 'Authority=Beamer Local Cert\nTeamIdentifier=not set\n'),
            ('apple-dev', 'Authority=Apple Development: Example Developer\nTeamIdentifier=YNL35YT683\n'),
        )
        for label, details in cases:
            with self.subTest(label=label):
                self.shim('codesign',
                          'if [ "$1" = -dvv ]; then\n'
                          f'  printf {details!r} >&2\n'
                          'fi\n'
                          'exit 0')
                result = self.run_replace()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('refusing:', result.stderr)
                self.assert_apps('old')

    def test_local_installer_refuses_adhoc_build_under_release_bundle_id(self):
        self.shim('xattr', 'exit 0')
        self.shim('codesign',
                  'if [ "$1" = -dvv ]; then\n'
                  '  printf "Signature=adhoc\\nTeamIdentifier=not set\\n" >&2\n'
                  'fi\n'
                  'exit 0')
        result = self.run_local_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Refusing to install a non-Developer-ID build', result.stderr)
        self.assert_apps('old')

    def test_local_installer_refuses_dev_bundle_output(self):
        import shutil
        checkout = self.directory / 'checkout-dev'
        mac = checkout / 'mac_app'
        tools = checkout / 'tools'
        mac.mkdir(parents=True)
        tools.mkdir()
        script = mac / 'Install-Beamer-Mac.command'
        script.write_text((ROOT / 'mac_app/Install-Beamer-Mac.command').read_text().replace(
            '/Applications', str(self.apps)))
        shutil.copyfile(ROOT / 'tools/replace_mac_app.sh', tools / 'replace_mac_app.sh')
        build = mac / 'build_dmg.sh'
        build.write_text('#!/bin/bash\nset -e\nbase="$(dirname "$0")"\n'
                         'mkdir "$base/build" "$base/dist"\n'
                         '/usr/bin/ditto "$FIXTURE_SOURCE" "$base/dist/Beamer Dev.app"\n')
        build.chmod(0o755)
        self.shim('killall', 'exit 1')
        self.env['FIXTURE_SOURCE'] = str(self.source)
        result = subprocess.run(['/bin/bash', str(script)], env=self.env, input='\n',
                                capture_output=True, text=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Beamer Dev', result.stderr)
        self.assert_apps('old')


if __name__ == '__main__':
    unittest.main()
