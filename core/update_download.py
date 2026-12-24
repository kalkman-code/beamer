"""Download an explicitly selected release; platform helpers verify its signature before install."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from core import updates


MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024
MAX_CHECKSUM_BYTES = 16 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 300.0
CHUNK_BYTES = 64 * 1024
_API = 'https://api.github.com/repos/kalkman-code/beamer/releases/tags/v'
_DOWNLOAD = 'https://github.com/kalkman-code/beamer/releases/download/v'
_CDNS = frozenset(('release-assets.githubusercontent.com', 'objects.githubusercontent.com'))


class UpdateDownloadError(OSError):
    pass


class DownloadCancelled(UpdateDownloadError):
    pass


@dataclass(frozen=True)
class DownloadedRelease:
    path: Path
    sha256: str
    version: str

    def cleanup(self):
        self.path.unlink(missing_ok=True)
        try:
            self.path.parent.rmdir()
        except FileNotFoundError:
            pass


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirects())


def _check(cancelled, deadline):
    if cancelled():
        raise DownloadCancelled('The update download was cancelled')
    if time.monotonic() >= deadline:
        raise UpdateDownloadError('The update download took too long')


def _allowed(url, expected, *, manifest=False):
    if not isinstance(url, str) or not url.isprintable() or any(c.isspace() for c in url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != 'https' or parts.fragment or parts.username or parts.port:
            return False
        decoded = urllib.parse.unquote(parts.path).replace('\\', '/')
        if any(part in ('.', '..') for part in decoded.split('/')):
            return False
        return url == expected or (not manifest and parts.netloc in _CDNS)
    except ValueError:
        return False


def _guard(check, interrupt):
    stopped = threading.Event()
    def watch():
        while not stopped.wait(.05):
            try:
                check()
            except UpdateDownloadError:
                try:
                    interrupt()
                except OSError:
                    pass
                return
    thread = threading.Thread(target=watch, name='Beamer-update-download-deadline', daemon=True)
    thread.start()
    return stopped, thread


class _CurlResponse:
    """System curl supplies macOS trust without a bundled Python certificate store."""
    def __init__(self, request, cancelled, deadline):
        self.url = request.full_url
        self._complete = False
        self.process = subprocess.Popen([
            '/usr/bin/curl', '--disable', '--silent', '--show-error', '--http1.1', '--include',
            '--suppress-connect-headers', '--proto', '=https', '--max-redirs', '0',
            '--connect-timeout', str(updates.TIMEOUT_SECONDS),
            '--max-time', str(max(.1, deadline - time.monotonic())),
            '--header', 'Accept: ' + request.get_header('Accept'), '--url', self.url],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._stopped, self._thread = _guard(lambda: _check(cancelled, deadline), self.process.terminate)
        try:
            remaining = 64 * 1024
            first = self.process.stdout.readline(remaining + 1)
            remaining -= len(first)
            match = re.fullmatch(rb'HTTP/1\.[01] ([0-9]{3})(?: [^\r\n]*)?\r?\n', first)
            if match is None:
                raise UpdateDownloadError('The download server returned an invalid response')
            self.status, self.headers = int(match[1]), {}
            while True:
                line = self.process.stdout.readline(max(1, remaining + 1))
                remaining -= len(line)
                if remaining < 0 or not line:
                    raise UpdateDownloadError('The download response headers are invalid or too large')
                if line in (b'\r\n', b'\n'):
                    break
                name, separator, value = line.partition(b':')
                if not separator:
                    raise UpdateDownloadError('The download response headers are invalid')
                key = name.decode('ascii').lower()
                if key in self.headers and key in ('content-length', 'location'):
                    raise UpdateDownloadError('The download response headers are ambiguous')
                self.headers[key] = value.decode('latin-1').strip()
        except BaseException:
            self.__exit__(*sys.exc_info())
            _check(cancelled, deadline)
            raise

    def geturl(self):
        return self.url

    def read1(self, size):
        chunk = self.process.stdout.read1(size)
        if not chunk:
            self._complete = True
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        self._stopped.set()
        self._thread.join(.2)
        if not self._complete and self.process.poll() is None:
            self.process.terminate()
        try:
            code = self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            code = self.process.wait(timeout=2)
        self.process.stdout.close()
        if kind is None and self._complete and code:
            raise UpdateDownloadError('The update download failed')


def _read(url, expected, limit, cancelled, deadline, opener, *, manifest=False, size=None, target=None):
    current = url
    for redirect in range(4):
        _check(cancelled, deadline)
        if not _allowed(current, expected, manifest=manifest):
            raise UpdateDownloadError('The update download destination is not allowed')
        request = urllib.request.Request(current, headers={
            'Accept': 'application/vnd.github+json' if manifest else 'application/octet-stream',
            'User-Agent': 'Beamer-update'})
        try:
            if opener is not None:
                response = opener(request, timeout=min(updates.TIMEOUT_SECONDS, deadline - time.monotonic()))
            elif sys.platform == 'darwin':
                response = _CurlResponse(request, cancelled, deadline)
            else:
                response = _OPENER.open(request, timeout=min(updates.TIMEOUT_SECONDS, deadline - time.monotonic()))
        except urllib.error.HTTPError as error:
            response = error
        except OSError:
            _check(cancelled, deadline)
            raise
        with response:
            _check(cancelled, deadline)
            final = response.geturl()
            if final is not None and final != current:
                raise UpdateDownloadError('The download transport followed an unchecked redirect')
            headers = {}
            for key, value in response.headers.items():
                key = key.lower()
                if key in headers and key in ('content-length', 'location'):
                    raise UpdateDownloadError('The download response headers are ambiguous')
                headers[key] = value
            status = getattr(response, 'status', getattr(response, 'code', None))
            if status in (301, 302, 303, 307, 308):
                if redirect == 3 or 'location' not in headers:
                    raise UpdateDownloadError('Too many or invalid update redirects')
                current = urllib.parse.urljoin(current, headers['location'])
                continue
            if status != 200:
                raise UpdateDownloadError('The download server did not return a release file')
            raw_length = headers.get('content-length')
            length = None
            if raw_length is not None:
                if not isinstance(raw_length, str) or not re.fullmatch('[0-9]{1,12}', raw_length):
                    raise UpdateDownloadError('The download size is invalid')
                length = int(raw_length)
                if length > limit or (size is not None and length != size):
                    raise UpdateDownloadError('The download size does not match the release')
            transport = getattr(getattr(getattr(response, 'fp', None), 'raw', None), '_sock', None)
            guard = _guard(lambda: _check(cancelled, deadline), lambda: transport.shutdown(socket.SHUT_RDWR)) if transport else None
            count, digest, result = 0, hashlib.sha256(), bytearray()
            try:
                while True:
                    _check(cancelled, deadline)
                    try:
                        chunk = response.read1(min(CHUNK_BYTES, limit - count + 1))
                    except (OSError, http.client.IncompleteRead):
                        _check(cancelled, deadline)
                        raise
                    _check(cancelled, deadline)
                    if not chunk:
                        break
                    count += len(chunk)
                    if count > limit or (size is not None and count > size):
                        raise UpdateDownloadError('The release file is larger than expected')
                    digest.update(chunk)
                    if target is None:
                        result.extend(chunk)
                    else:
                        target.write(chunk)
                if (length is not None and count != length) or (size is not None and count != size) or count == 0:
                    raise UpdateDownloadError('The release file is empty or incomplete')
                return bytes(result), digest.hexdigest()
            finally:
                if guard:
                    guard[0].set()
                    guard[1].join(.2)
    raise UpdateDownloadError('Too many update redirects')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise UpdateDownloadError('The release metadata contains duplicate properties')
        result[key] = value
    return result


def _manifest(version, platform, cancelled, deadline, opener):
    api = _API + version
    raw, _ = _read(api, api, updates.MAX_BYTES, cancelled, deadline, opener, manifest=True)
    payload = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    if (not isinstance(payload, dict) or payload.get('draft') is not False
            or payload.get('tag_name') != 'v' + version or not isinstance(payload.get('assets'), list)):
        raise UpdateDownloadError('The selected release version is unavailable')
    name = f'Beamer-{version}.dmg' if platform == 'darwin' else f'Beamer-Setup-{version}.exe'
    found = []
    for filename, bound in ((name, MAX_DOWNLOAD_BYTES), ('SHA256SUMS', MAX_CHECKSUM_BYTES)):
        matches = [asset for asset in payload['assets'] if isinstance(asset, dict) and asset.get('name') == filename]
        url = _DOWNLOAD + version + '/' + filename
        if len(matches) != 1 or matches[0].get('browser_download_url') != url:
            raise UpdateDownloadError('The release has no unique matching installer and checksum file')
        asset = matches[0]
        size = asset.get('size')
        digest = asset.get('digest')
        if type(size) is not int or not 0 < size <= bound:
            raise UpdateDownloadError('The release asset size is invalid')
        if digest is not None:
            if not isinstance(digest, str) or re.fullmatch('sha256:[0-9a-fA-F]{64}', digest) is None:
                raise UpdateDownloadError('The release asset checksum is invalid')
            digest = digest[7:].lower()
        found.append((url, size, digest))
    return name, found[0][0], found[1][0], found[0][1], found[1][1], found[0][2], found[1][2]


def download_release(version, platform, *, cancelled=None, opener=None, directory=None):
    """Resolve one exact tag and return a checksum-verified private file, never an installer action.

    `opener`, when supplied, is a callable taking a urllib Request and keyword timeout, returning
    a response context manager with status, headers, geturl and read1. It must not follow redirects.
    The caller owns cleanup after the platform installer has staged or rejected this file.
    """
    if (not isinstance(version, str) or updates._VERSION.fullmatch(version) is None
            or platform not in ('darwin', 'win32')):
        raise UpdateDownloadError('This release or platform requires a manual download')
    version = version.removeprefix('v')
    cancelled = cancelled or (lambda: False)
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT_SECONDS
    folder = None
    try:
        _check(cancelled, deadline)
        folder = Path(tempfile.mkdtemp(prefix='beamer-update-', dir=directory))
        name, asset_url, sums_url, size, sums_size, asset_digest, sums_digest = _manifest(
            version, platform, cancelled, deadline, opener)
        sums, actual_sums = _read(sums_url, sums_url, MAX_CHECKSUM_BYTES, cancelled, deadline, opener, size=sums_size)
        if sums_digest is not None and sums_digest != actual_sums:
            raise UpdateDownloadError('The release checksum list failed verification')
        checksums = []
        for line in sums.decode('ascii').splitlines():
            match = re.fullmatch(r'([0-9a-fA-F]{64}) [ *](?:\./)?(.+)', line)
            if match and match[2] == name:
                checksums.append(match[1].lower())
        if len(checksums) != 1 or (asset_digest is not None and asset_digest != checksums[0]):
            raise UpdateDownloadError('The release has no unique matching checksum')
        path = folder / name
        with path.open('xb') as target:
            os.chmod(path, 0o600)
            _, actual = _read(asset_url, asset_url, MAX_DOWNLOAD_BYTES, cancelled, deadline, opener,
                              size=size, target=target)
        _check(cancelled, deadline)
        if actual != checksums[0]:
            raise UpdateDownloadError('The downloaded file failed its SHA-256 check')
        return DownloadedRelease(path, actual, version)
    except BaseException as error:
        if folder is not None:
            shutil.rmtree(folder)
        if isinstance(error, UpdateDownloadError):
            raise
        if isinstance(error, Exception):
            raise UpdateDownloadError('The selected release could not be downloaded safely') from error
        raise
