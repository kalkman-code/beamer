"""Whether a newer Beamer has been released, for both apps.

One HTTPS request to GitHub's public releases API at startup and once a day while automatic
checks are on, or on an explicit check. All newer releases appear on the Updates page. Only
important patches and newer minor/major versions raise a notice; nothing downloads or installs.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import NamedTuple

LATEST_URL = "https://api.github.com/repos/kalkman-code/beamer/releases/latest"
RELEASES_PAGE = "https://github.com/kalkman-code/beamer/releases/latest"
# GitHub's "latest" never lists a pre-release, so a beta install also reads this manifest,
# {"version": "1.6.0-beta.2", "url": optional, ...} (the shape the beta uploads carry). It is a
# plain unauthenticated release file. Until it exists the read fails
# quietly and the GitHub answer stands.
BETA_MANIFEST_URL = "https://beamerapp.co.uk/beta/1.6/manifest.json"
TRUSTED_URLS = ("https://github.com/kalkman-code/beamer/", "https://beamerapp.co.uk/")
CHECK_EVERY_SECONDS = 24 * 60 * 60
RETRY_SECONDS = 15 * 60
TIMEOUT_SECONDS = 10.0
MAX_BYTES = 256 * 1024

LOGGER = logging.getLogger(__name__)
# ASCII digits only and at most four of them: `\d` alone matches every Unicode digit and any
# length, and the text is shown in the menu bar and saved as the dismissed version.
_VERSION = re.compile(r"^v?(\d{1,4})\.(\d{1,4})(?:\.(\d{1,4}))?(?:-(alpha|beta|rc)\.(\d{1,4}))?$", re.ASCII)
_STAGES = ("alpha", "beta", "rc")
_TRUSTED_HOSTS = ("github.com", "beamerapp.co.uk")
_FETCH_HOSTS = ("api.github.com", "beamerapp.co.uk")


def trusted_page(url):
    """Whether `url` is a page the Download button may open: https, one of the two hosts, no
    userinfo or port, and a path with no `.` or `..` segment, so that what the browser resolves is
    what was checked. A raw prefix test let `https://github.com/kalkman-code/beamer/../../x` through."""
    if not isinstance(url, str) or not url.isprintable() or not url.startswith(TRUSTED_URLS):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if parts.scheme != "https" or parts.netloc not in _TRUSTED_HOSTS or parts.username or parts.port:
        return False
    path = urllib.parse.unquote(parts.path).replace("\\", "/")
    return not any(segment in (".", "..") for segment in path.split("/"))


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to https on the hosts the check already trusts: the default
    handler would follow a compromised answer to http:// or ftp://, where the LAN can forge it."""

    max_redirections = 3

    @staticmethod
    def allowed(url):
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            return False
        return parts.scheme == "https" and parts.netloc in _FETCH_HOSTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.allowed(newurl):
            raise urllib.error.HTTPError(newurl, code, "redirect refused: outside the update hosts", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Release(NamedTuple):
    version: str
    url: str
    notify: bool = True


def _parse(text):
    """((major, minor, patch), (stage, number) or None for a release) or None."""
    if not isinstance(text, str):
        return None
    match = _VERSION.match(text.strip())
    if not match:
        return None
    pre = (_STAGES.index(match.group(4)), int(match.group(5))) if match.group(4) else None
    return tuple(int(part or 0) for part in match.groups()[:3]), pre


def _order(version, pre):
    """Sorts a release after every pre-release of the same version."""
    return version, (1, 0, 0) if pre is None else (0, *pre)


def parse_version(text):
    """(major, minor, patch) for "1.4", "1.4.0", "v1.4.0" or a beta such as "1.5.0-beta.1" (which
    reads as its release), else None: a local "dev" build or a tag in any other shape never reads as
    older or newer than anything."""
    parsed = _parse(text)
    return parsed[0] if parsed else None


def newer_release(current, payload):
    """Release(version, url, notify) when the API's JSON names a release worth offering over
    `current`, else None. Every newer stable version counts, including patch releases. Drafts and
    prereleases never count for a stable install, nor does a tag that names a beta. A beta install
    is offered its own release (1.5.0-beta.1 to 1.5.0), any newer beta or release candidate, and
    anything newer than that, never an older one, and is always told."""
    if not isinstance(payload, dict) or payload.get("draft"):
        return None
    tag = payload.get("tag_name")
    theirs, ours = _parse(tag), _parse(current)
    if theirs is None or ours is None:
        return None
    (their_version, their_pre), (our_version, our_pre) = theirs, ours
    if (their_pre is not None or payload.get("prerelease")) and our_pre is None:
        return None
    if _order(their_version, their_pre) <= _order(our_version, our_pre):
        return None
    url = payload.get("html_url")
    if not trusted_page(url):
        url = RELEASES_PAGE
    body = payload.get("body")
    important = isinstance(body, str) and any(
        line.strip() == "<!-- beamer-notify: important -->" for line in body.splitlines())
    return Release(tag.strip().lstrip("v"), url,
                   important or our_pre is not None or their_version[:2] > our_version[:2])


def visible_notice(found, enabled, dismissed, requested=False):
    """Quiet releases stay on the Updates page, including after an explicit request.

    A requested alerting release resurfaces until dismissed again. Dismissal is per version,
    so skipping or dismissing a quiet patch cannot suppress a later important release.
    """
    return found if (enabled or requested) and found and getattr(found, "notify", True) and (requested or found[0] != dismissed) else None


def _portable_download(version, payload):
    name = f"Beamer-Portable-{version}-windows-x64.zip"
    url = f"https://github.com/kalkman-code/beamer/releases/download/v{version}/{name}"
    assets = payload.get("assets")
    if isinstance(assets, list):
        for asset in assets:
            if (isinstance(asset, dict) and asset.get("name") == name
                    and asset.get("browser_download_url") == url):
                return url
    return None


def fetch(url=LATEST_URL):
    """The response body as bytes. The Mac goes through Foundation, which trusts the system's
    certificates; a bundled Python has no certificate store of its own there."""
    if sys.platform == "darwin":
        import Foundation

        request = Foundation.NSMutableURLRequest.requestWithURL_cachePolicy_timeoutInterval_(
            Foundation.NSURL.URLWithString_(url), Foundation.NSURLRequestReloadIgnoringLocalCacheData, TIMEOUT_SECONDS)
        request.setValue_forHTTPHeaderField_("application/vnd.github+json", "Accept")
        data, response, error = Foundation.NSURLConnection.sendSynchronousRequest_returningResponse_error_(
            request, None, None)
        if data is None or error is not None or response is None or response.statusCode() != 200:
            raise OSError(f"update check failed: {error or (response.statusCode() if response else 'no response')}")
        final_url = response.URL() if hasattr(response, "URL") else None
        final_text = str(final_url.absoluteString()) if final_url is not None else ""
        if not _Redirects.allowed(final_text):
            raise OSError("update check failed: redirect refused: outside the update hosts")
        return bytes(data)[:MAX_BYTES]
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    deadline = time.monotonic() + 3 * TIMEOUT_SECONDS
    with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
        # Buffered reads and chunk headers can trickle forever within the socket timeout.
        # Shutdown wakes those reads; closing the buffered reader from another thread can block.
        transport = response.fp.raw._sock

        def expire():
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(max(0, deadline - time.monotonic()), expire)
        timer.daemon = True
        timer.start()
        try:
            data = bytearray()
            while len(data) < MAX_BYTES:
                if time.monotonic() > deadline:
                    raise OSError("update check failed: the reply took too long")
                chunk = response.read1(min(16384, MAX_BYTES - len(data)))
                if not chunk:
                    break
                data += chunk
            if time.monotonic() > deadline:
                raise OSError("update check failed: the reply took too long")
            return bytes(data)
        except http.client.IncompleteRead as exc:
            if time.monotonic() >= deadline:
                raise OSError("update check failed: the reply took too long") from exc
            raise
        finally:
            timer.cancel()


_OPENER = urllib.request.build_opener(_Redirects())


class Checker:
    """Checks now and every CHECK_EVERY_SECONDS on its own thread while `enabled()` says so, and
    calls `on_result(Release or None)` on that thread after each check that got an answer;
    the owner marshals it. A failed check keeps the last answer and logs once. Explicit checks use
    `on_check(state, found)` instead, also on the worker thread, so the UI can show progress/errors
    and display the requested answer even while automatic checks are off."""

    def __init__(self, current, enabled, on_result, fetcher=fetch, logger=None, portable=False,
                 on_check=None, beta_fetcher=None):
        self.current = current
        self.enabled = enabled
        self.on_result = on_result
        self.fetcher = fetcher
        self.logger = logger or LOGGER
        self.portable = portable
        self.on_check = on_check
        if beta_fetcher is None and fetcher is fetch:
            beta_fetcher = lambda: fetch(BETA_MANIFEST_URL)
        self.beta_fetcher = beta_fetcher
        self.latest = None
        self.download_url = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._manual = threading.Event()
        self._thread = None
        self._failed = False

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="Beamer-updates", daemon=True)
            self._thread.start()

    def check_now(self, manual=False):
        """Wake the worker; an explicit check also works with automatic checks off."""
        if manual:
            self._manual.set()
        self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _checked(self, state, found=None):
        if self.on_check is not None:
            try:
                self.on_check(state, found)
            except Exception:
                self.logger.exception("manual update callback failed")

    def check_once(self, manual=False):
        if self._stop.is_set():
            return
        if parse_version(self.current) is None:
            if manual:
                self._checked("failed")
            return
        if not manual and not self.enabled():
            return
        if manual:
            self._checked("checking")
        failure = None
        try:
            payload = json.loads(self.fetcher().decode("utf-8"))
            if not isinstance(payload, dict) or _parse(payload.get("tag_name")) is None:
                raise ValueError("release response has no recognised version")
        except Exception as exc:
            payload, failure = None, exc
        if (not manual and not self.enabled()) or self._stop.is_set():
            return
        manifest = self._beta_manifest()
        if (not manual and not self.enabled()) or self._stop.is_set():
            return
        if payload is None and manifest is None:
            if not self._failed:
                self.logger.info("could not check for a newer Beamer: %s", failure)
            self._failed = True
            if manual and not self._stop.is_set():
                self._checked("failed")
            return
        self._failed = False
        if (not manual and not self.enabled()) or self._stop.is_set():
            return
        latest = newer_release(self.current, payload)
        beta = newer_release(self.current, manifest)
        if beta and (latest is None or _order(*_parse(beta[0])) > _order(*_parse(latest[0]))):
            latest, payload = beta, {}
        self.latest = latest
        self.download_url = (_portable_download(self.latest[0], payload)
                             if self.portable and self.latest else None)
        if self.latest:
            self.logger.info("Beamer %s is available", self.latest[0])
        if manual:
            self._checked("available" if self.latest else "current", self.latest)
            return
        try:
            self.on_result(self.latest)
        except Exception:
            self.logger.exception("update result callback failed")

    def _beta_manifest(self):
        """A valid beta response, including when it offers no newer version."""
        if self.beta_fetcher is None or _parse(self.current)[1] is None:
            return None
        try:
            manifest = json.loads(self.beta_fetcher().decode("utf-8"))
            version = manifest["version"]
            if _parse(version) is None:
                raise ValueError("beta manifest has no recognised version")
            return {"tag_name": version, "prerelease": True, "html_url": manifest.get("url")}
        except Exception as exc:
            self.logger.debug("no beta manifest: %s", exc)
            return None

    def _run(self):
        checked = time.time()
        self.check_once()
        while not self._stop.is_set():
            woken = self._wake.wait(RETRY_SECONDS)
            self._wake.clear()
            manual = self._manual.is_set()
            if manual:
                self._manual.clear()
            now = time.time()
            if woken or manual or self._failed or not 0 <= now - checked < CHECK_EVERY_SECONDS:
                checked = now
                self.check_once(manual=manual)
