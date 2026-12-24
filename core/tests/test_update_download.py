import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from dataclasses import FrozenInstanceError
from unittest.mock import patch

from core import update_download as download


VERSION = '1.6.0-beta.14'
ROOT = 'https://github.com/kalkman-code/beamer/releases/download/v' + VERSION + '/'
API = 'https://api.github.com/repos/kalkman-code/beamer/releases/tags/v' + VERSION
BODY = b'synthetic signed payload'
DIGEST = hashlib.sha256(BODY).hexdigest()


class Response(io.BytesIO):
    def __init__(self, body=b'', *, status=200, headers=None, url=None):
        super().__init__(body)
        self.status = status
        self.headers = headers or {'Content-Length': str(len(body))}
        self.url = url

    def geturl(self):
        return self.url

    read1 = io.BytesIO.read


class UpdateDownloadTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.name = f'Beamer-{VERSION}.dmg'
        self.sums = f'{DIGEST}  {self.name}\n'.encode()
        self.payload = {'tag_name': 'v' + VERSION, 'draft': False, 'assets': [
            {'name': self.name, 'browser_download_url': ROOT + self.name, 'size': len(BODY),
             'digest': 'sha256:' + DIGEST},
            {'name': 'SHA256SUMS', 'browser_download_url': ROOT + 'SHA256SUMS', 'size': len(self.sums)}]}
        self.routes = {}
        self.requests = []

    def opener(self, request, *, timeout):
        self.requests.append(request.full_url)
        default = {API: json.dumps(self.payload).encode(), ROOT + 'SHA256SUMS': self.sums,
                   ROOT + self.name: BODY}
        value = self.routes.get(request.full_url, default.get(request.full_url))
        if callable(value):
            return value()
        if isinstance(value, Response):
            return value
        if value is None:
            raise AssertionError('Unexpected network destination: ' + request.full_url)
        return Response(value, url=request.full_url)

    def run_download(self, **choices):
        return download.download_release(VERSION, 'darwin', opener=self.opener,
                                         directory=self.directory.name, **choices)

    def assert_clean(self):
        self.assertEqual([], list(Path(self.directory.name).iterdir()))

    def test_exact_tag_asset_and_checksum_return_an_immutable_owned_file(self):
        found = self.run_download()
        self.assertEqual(BODY, found.path.read_bytes())
        self.assertEqual((VERSION, DIGEST, self.name), (found.version, found.sha256, found.path.name))
        self.assertEqual([API, ROOT + 'SHA256SUMS', ROOT + self.name], self.requests)
        with self.assertRaises(FrozenInstanceError):
            found.version = '9.0.0'
        found.cleanup()
        found.cleanup()
        self.assert_clean()

    def test_windows_asset_uses_installer_name_and_not_the_portable_archive(self):
        self.name = f'Beamer-Setup-{VERSION}.exe'
        self.sums = f'{DIGEST} *{self.name}\n'.encode()
        self.payload['assets'][0].update(name=self.name, browser_download_url=ROOT + self.name)
        self.payload['assets'][1]['size'] = len(self.sums)
        found = download.download_release(VERSION, 'win32', opener=self.opener, directory=self.directory.name)
        self.assertEqual(self.name, found.path.name)
        found.cleanup()

    def test_windows_installer_is_found_when_older_updaters_are_kept_off_it(self):
        self.name = f'Beamer-Setup-{VERSION}.exe'
        self.sums = f'{DIGEST}  ./{self.name}\n'.encode()
        self.payload['assets'][0].update(name=self.name, browser_download_url=ROOT + self.name)
        self.payload['assets'][1]['size'] = len(self.sums)
        found = download.download_release(VERSION, 'win32', opener=self.opener, directory=self.directory.name)
        self.assertEqual((self.name, DIGEST), (found.path.name, found.sha256))
        found.cleanup()

    def test_every_current_release_stage_keeps_exact_version_binding(self):
        for version in ('1.6.0', '1.6.0-alpha.1', '1.6.0-beta.2', '1.6.0-rc.3'):
            with self.subTest(version=version):
                root = ROOT.replace(VERSION, version)
                name = self.name.replace(VERSION, version)
                sums = f'{DIGEST}  {name}\n'.encode()
                payload = {'tag_name': 'v' + version, 'draft': False, 'assets': [
                    {'name': name, 'browser_download_url': root + name, 'size': len(BODY)},
                    {'name': 'SHA256SUMS', 'browser_download_url': root + 'SHA256SUMS', 'size': len(sums)}]}
                routes = {API.replace(VERSION, version): json.dumps(payload).encode(),
                          root + name: BODY, root + 'SHA256SUMS': sums}
                found = download.download_release(version, 'darwin',
                    opener=lambda request, **_: Response(routes[request.full_url]),
                    directory=self.directory.name)
                self.assertEqual(version, found.version)
                found.cleanup()

    def test_untrusted_or_ambiguous_release_metadata_cannot_select_a_payload(self):
        changes = [lambda p: p.update(tag_name='v9.0.0'), lambda p: p.update(draft=True),
            lambda p: p['assets'].append(dict(p['assets'][0])),
            lambda p: p['assets'][0].update(browser_download_url=ROOT + '../other.dmg'),
            lambda p: p['assets'][0].update(browser_download_url='https://evil.example/asset'),
            lambda p: p['assets'][1].update(browser_download_url=ROOT.replace(VERSION, '9.0.0') + 'SHA256SUMS'),
            lambda p: p['assets'][0].update(size=True),
            lambda p: p['assets'][0].update(size=download.MAX_DOWNLOAD_BYTES + 1),
            lambda p: p['assets'][0].update(digest='sha256:' + '0' * 64)]
        import copy
        original = copy.deepcopy(self.payload)
        for change in changes:
            with self.subTest(change=change):
                self.payload = copy.deepcopy(original)
                change(self.payload)
                with self.assertRaises(download.UpdateDownloadError):
                    self.run_download()
                self.assert_clean()

    def test_download_redirects_allow_only_exact_project_or_github_asset_cdn(self):
        cdn = 'https://release-assets.githubusercontent.com/asset?signature=opaque'
        self.routes[ROOT + self.name] = Response(status=302, headers={'Location': cdn})
        self.routes[cdn] = BODY
        found = self.run_download()
        self.assertEqual(BODY, found.path.read_bytes())
        found.cleanup()
        for url in ('http://release-assets.githubusercontent.com/x', 'https://evil.example/x',
                    'https://github.com/other/repo/releases/download/v1/a',
                    'https://github.com@evil.example/x',
                    'https://release-assets.githubusercontent.com:443/x',
                    'https://release-assets.githubusercontent.com/%2e%2e/x'):
            with self.subTest(url=url):
                self.routes[ROOT + self.name] = Response(status=302, headers={'Location': url})
                with self.assertRaises(download.UpdateDownloadError):
                    self.run_download()
                self.assertNotIn(url, self.requests)
                self.assert_clean()

    def test_redirect_loop_and_changed_response_destination_are_rejected(self):
        self.routes[ROOT + self.name] = lambda: Response(status=302, headers={'Location': ROOT + self.name})
        with self.assertRaises(download.UpdateDownloadError):
            self.run_download()
        self.assertLessEqual(self.requests.count(ROOT + self.name), 4)
        self.assert_clean()
        self.routes[ROOT + self.name] = Response(BODY, url='https://evil.example/asset')
        with self.assertRaises(download.UpdateDownloadError):
            self.run_download()
        self.assert_clean()

    def test_cancel_before_or_during_stream_leaves_no_payload(self):
        with self.assertRaises(download.DownloadCancelled):
            self.run_download(cancelled=lambda: True)
        self.assertEqual([], self.requests)
        cancelled = []
        class Cancelling(Response):
            def read1(self, size):
                result = super().read1(size)
                cancelled.append(True)
                return result
        self.routes[ROOT + self.name] = Cancelling(BODY)
        with self.assertRaises(download.DownloadCancelled):
            self.run_download(cancelled=lambda: bool(cancelled))
        self.assert_clean()

    def test_bad_truncated_oversize_or_ambiguous_content_is_rejected_and_removed(self):
        for response in (Response(b'wrong'), Response(BODY[:-1]), Response(BODY + b'excess'),
                         Response(BODY + b'excess', headers={'Content-Length': str(len(BODY))}),
                         Response(b'x' * len(BODY)),
                         Response(BODY, headers={'Content-Length': str(len(BODY) + 1)}),
                         Response(BODY, headers={'Content-Length': 'invalid'}),
                         Response(BODY, headers={'Content-Length': str(len(BODY)), 'content-length': '1'}),
                         Response(BODY, headers={'Content-Length': str(download.MAX_DOWNLOAD_BYTES + 1)})):
            with self.subTest(response=response):
                self.routes[ROOT + self.name] = response
                with self.assertRaises(download.UpdateDownloadError):
                    self.run_download()
                self.assert_clean()
        for sums in (b'invalid', self.sums + self.sums, b'0' * 64 + b'  wrong-file.dmg\n'):
            self.sums = sums
            self.payload['assets'][1]['size'] = len(sums)
            with self.assertRaises(download.UpdateDownloadError):
                self.run_download()
            self.assert_clean()

    def test_deadline_and_unsupported_platform_fail_without_leaving_files(self):
        clock = iter((0, 1000, 1000, 1000))
        with patch.object(download.time, 'monotonic', side_effect=lambda: next(clock, 1000)):
            with self.assertRaises(download.UpdateDownloadError):
                self.run_download()
        self.assert_clean()
        with self.assertRaises(download.UpdateDownloadError):
            download.download_release(VERSION, 'linux', opener=self.opener, directory=self.directory.name)

    def test_multichunk_transfer_is_bounded_and_metadata_duplicates_are_rejected(self):
        class SmallChunks(Response):
            def read1(self, size):
                self.testcase.assertLessEqual(size, download.CHUNK_BYTES)
                return super().read1(min(3, size))
        response = SmallChunks(BODY)
        response.testcase = self
        self.routes[ROOT + self.name] = response
        found = self.run_download()
        self.assertEqual(BODY, found.path.read_bytes())
        found.cleanup()
        self.routes[API] = b'{"tag_name":"v' + VERSION.encode() + b'","tag_name":"v9.0.0"}'
        with self.assertRaises(download.UpdateDownloadError):
            self.run_download()
        self.assert_clean()

    def test_checksum_manifest_size_and_optional_api_digest_are_enforced(self):
        self.payload['assets'][1]['digest'] = 'sha256:' + '0' * 64
        with self.assertRaises(download.UpdateDownloadError):
            self.run_download()
        self.assertNotIn(ROOT + self.name, self.requests)
        self.assert_clean()
        self.payload['assets'][1].pop('digest')
        self.routes[ROOT + 'SHA256SUMS'] = self.sums[:-1]
        with self.assertRaises(download.UpdateDownloadError):
            self.run_download()
        self.assert_clean()

    def test_system_curl_preserves_tls_and_checks_every_redirect_without_a_live_process(self):
        calls = []
        class Process:
            def __init__(self, body, status=200, location=None):
                headers = f'HTTP/1.1 {status} Response\r\nContent-Length: {len(body)}\r\n'
                if location:
                    headers += f'Location: {location}\r\n'
                self.stdout = io.BytesIO(headers.encode() + b'\r\n' + body)
                self.returncode = None
                self.terminated = False
            def poll(self):
                return self.returncode
            def terminate(self):
                self.returncode, self.terminated = -15, True
            def kill(self):
                self.returncode = -9
            def wait(self, timeout):
                if self.returncode is None:
                    self.returncode = 0
                return self.returncode
        processes = []
        cdn = 'https://release-assets.githubusercontent.com/expected-payload'
        def launch(command, **choices):
            calls.append(command)
            url = command[-1]
            if url == ROOT + self.name:
                result = Process(b'', 302, cdn)
            else:
                body = {API: json.dumps(self.payload).encode(), ROOT + 'SHA256SUMS': self.sums, cdn: BODY}[url]
                result = Process(body)
            processes.append(result)
            return result
        with patch.object(download.subprocess, 'Popen', side_effect=launch), patch.object(download.sys, 'platform', 'darwin'):
            found = download.download_release(VERSION, 'darwin', directory=self.directory.name)
        self.assertEqual(BODY, found.path.read_bytes())
        self.assertEqual([API, ROOT + 'SHA256SUMS', ROOT + self.name, cdn], [command[-1] for command in calls])
        for command in calls:
            self.assertEqual('/usr/bin/curl', command[0])
            self.assertEqual('--disable', command[1])
            self.assertNotIn('--location', command)
            self.assertNotIn('-L', command)
            self.assertNotIn('--insecure', command)
            self.assertNotIn('-k', command)
            self.assertIn('=https', command)
        self.assertEqual([False, False, True, False], [process.terminated for process in processes])
        found.cleanup()

    def test_cancelling_system_curl_interrupts_an_unfinished_header_read(self):
        cancelled, terminated = threading.Event(), threading.Event()
        class Blocking:
            def readline(self, size):
                terminated.wait(2)
                return b''
            def close(self):
                pass
        class Process:
            stdout = Blocking()
            def poll(self):
                return None if not terminated.is_set() else -15
            def terminate(self):
                terminated.set()
            def kill(self):
                terminated.set()
            def wait(self, timeout):
                return -15
        timer = threading.Timer(.02, cancelled.set)
        timer.start()
        try:
            with patch.object(download.subprocess, 'Popen', return_value=Process()), patch.object(download.sys, 'platform', 'darwin'):
                with self.assertRaises(download.DownloadCancelled):
                    download.download_release(VERSION, 'darwin', cancelled=cancelled.is_set,
                                              directory=self.directory.name)
        finally:
            timer.join()
        self.assertTrue(terminated.is_set())
        self.assert_clean()


if __name__ == '__main__':
    unittest.main()
