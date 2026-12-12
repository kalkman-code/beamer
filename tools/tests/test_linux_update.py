import subprocess
import unittest
from tools import rc_update_linux


APP = 'uk.co.kalkman.beamer'


class FlatpakFixture:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.user_copy = b'untouched user-owned portable copy'

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        if args[1] == 'list':
            return subprocess.CompletedProcess(args, 0, '\n'.join('\t'.join(row) for row in self.rows), '')
        if args[1] != 'update':
            raise AssertionError('An updater must never install, uninstall, kill or run an app')
        return subprocess.CompletedProcess(args, 0, '', '')


class LinuxUpdateTests(unittest.TestCase):
    def test_repeated_updates_keep_user_system_and_named_installations(self):
        for scope, option in [('user', '--user'), ('system', '--system'), ('work', '--installation=work')]:
            with self.subTest(scope=scope):
                fixture = FlatpakFixture([(APP, 'x86_64', 'master', scope),
                                          ('org.example.Other', 'aarch64', 'stable', 'user')])
                before = list(fixture.rows)
                for _ in range(2):
                    rc_update_linux.update_installed(run=fixture)
                updates = [args for args in fixture.calls if args[1] == 'update']
                self.assertEqual(len(updates), 2)
                self.assertTrue(all(option in args for args in updates))
                self.assertTrue(all('--arch=x86_64' in args and args[-1] == APP + '//master' for args in updates))
                self.assertEqual(fixture.rows, before)
                self.assertEqual(fixture.user_copy, b'untouched user-owned portable copy')

    def test_missing_duplicate_or_ambiguous_installation_never_mutates(self):
        for rows in ([], [(APP, 'x86_64', 'master', 'user'), (APP, 'x86_64', 'master', 'system')],
                     [(APP, 'x86_64', 'master', 'user'), (APP, 'x86_64', 'beta', 'user')]):
            with self.subTest(rows=rows):
                fixture = FlatpakFixture(rows)
                with self.assertRaises(RuntimeError):
                    rc_update_linux.update_installed(run=fixture)
                self.assertEqual(len(fixture.calls), 1)

    def test_inventory_failure_does_not_become_a_new_install(self):
        def offline(args, **kwargs):
            raise subprocess.CalledProcessError(1, args)
        with self.assertRaises(subprocess.CalledProcessError):
            rc_update_linux.update_installed(run=offline)


if __name__ == '__main__':
    unittest.main()
