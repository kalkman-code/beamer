"""The symbol generator authenticates every fetch, including redirected fetches."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from tools import libei_symbols as generator


class GeneratorTests(unittest.TestCase):
    def test_all_release_package_sources_use_https(self):
        for target, spec in generator.TARGETS.items():
            for arch, url in spec['packages'].items():
                self.assertTrue(url.startswith('https://'), (target, arch, url))

    def generate(self, download):
        with tempfile.TemporaryDirectory() as temporary:
            table = Path(temporary) / 'symbols.json'
            with mock.patch.object(generator, 'TABLE', table), \
                    mock.patch.object(generator, 'ROOT', Path(temporary)), \
                    mock.patch.object(generator.subprocess, 'run', side_effect=download), \
                    mock.patch.object(generator, 'exports', return_value=['ei_new_sender']):
                generator.main()
            return json.loads(table.read_text())

    def test_every_download_verifies_tls_and_forbids_http_redirects(self):
        fetched = []

        def download(command, *, check):
            self.assertTrue(check)
            self.assertEqual(command[0], 'curl')
            self.assertIn('-fsSL', command)
            self.assertNotIn('-k', command)
            self.assertNotIn('--insecure', command)
            for option in ('--proto', '--proto-redir'):
                self.assertIn(option, command)
                self.assertEqual(command[command.index(option) + 1], '=https')
            fetched.append(command[-1])
            Path(command[command.index('-o') + 1]).write_bytes(b'authenticated package')

        result = self.generate(download)
        urls = [url for spec in generator.TARGETS.values() for url in spec['packages'].values()]
        self.assertEqual(fetched, urls)
        for target, row in result['targets'].items():
            for arch, package in row['packages'].items():
                self.assertEqual(package['url'], generator.TARGETS[target]['packages'][arch])
                self.assertEqual(package['sha256'], hashlib.sha256(b'authenticated package').hexdigest())

    def test_insecure_configured_source_is_rejected_before_curl(self):
        targets = {'old': {'libei': '1', 'repository': 'release',
                           'packages': {'x86_64': 'http://example.org/libei.deb'}}}
        with mock.patch.object(generator, 'TARGETS', targets):
            with self.assertRaisesRegex(ValueError, 'HTTPS'):
                self.generate(lambda *a, **kw: self.fail('insecure source reached curl'))

    def test_failed_tls_or_download_does_not_replace_previous_table(self):
        with tempfile.TemporaryDirectory() as temporary:
            table = Path(temporary) / 'symbols.json'
            table.write_text('previous verified table')
            with mock.patch.object(generator, 'TABLE', table), \
                    mock.patch.object(generator.subprocess, 'run',
                                      side_effect=subprocess.CalledProcessError(60, ['curl'])):
                with self.assertRaises(subprocess.CalledProcessError):
                    generator.main()
            self.assertEqual(table.read_text(), 'previous verified table')


if __name__ == '__main__':
    unittest.main()
