import json
import unittest

from core import updates
from core.tests import waiting


def release(tag, **extra):
    return dict({"tag_name": tag, "html_url": f"https://github.com/kalkman-code/beamer/releases/tag/{tag}",
                 "draft": False, "prerelease": False}, **extra)


class NewerReleaseTests(unittest.TestCase):
    def test_patch_notification_policy_reads_only_the_machine_readable_mark(self):
        for body, notify in (
            (None, False), ("Small fixes.", False),
            ("Fixes a crash.\n<!-- announce -->", False),
            ("<!-- beamer-notify: important -->", True),
            ("Notes\n  <!-- beamer-notify: important -->  \nMore notes", True),
            ("<!-- beamer-notify: quiet -->", False),
            ("<!-- beamer-notify: typo -->", False),
            ("Text <!-- beamer-notify: important -->", False),
            (123, False),
        ):
            with self.subTest(body=body):
                found = updates.newer_release("1.5.10", release("v1.5.12", body=body))
                self.assertEqual(found[0], "1.5.12")
                self.assertEqual(found.notify, notify)

    def test_new_minor_or_major_alerts_even_when_latest_is_a_quiet_patch(self):
        for current, latest in (("1.4.9", "v1.5.12"), ("1.9.9", "v2.0.1"),
                                ("1.5.12", "v1.6.0")):
            with self.subTest(current=current, latest=latest):
                self.assertTrue(updates.newer_release(current, release(
                    latest, body="<!-- beamer-notify: quiet -->")).notify)

    def test_every_newer_stable_patch_is_offered(self):
        self.assertIsNotNone(updates.newer_release("1.4.0", release("v1.4.1", body="Small fixes.")))
        self.assertIsNotNone(updates.newer_release("1.4.0", release("v1.4.1")))
        self.assertIsNotNone(updates.newer_release("1.4.0", release("v1.4.1", body="Fixes a crash.\n<!-- announce -->")))

    def test_a_quiet_patch_still_offers_the_minor_version_someone_is_behind(self):
        self.assertIsNotNone(updates.newer_release("1.4.2", release("v1.5.1", body="Small fixes.")))
        self.assertIsNotNone(updates.newer_release("1.9.0", release("v2.0.1")))

    def test_a_newer_tag_is_offered_with_its_page(self):
        self.assertEqual(updates.newer_release("1.3.3", release("v1.4.0")),
                         updates.Release("1.4.0", "https://github.com/kalkman-code/beamer/releases/tag/v1.4.0"))

    def test_patch_notification_requires_the_important_marker(self):
        quiet = updates.newer_release("1.6.0", release("v1.6.1", body="<!-- beamer-notify: quiet -->"))
        important = updates.newer_release("1.6.0", release("v1.6.1", body="<!-- beamer-notify: important -->"))
        feature = updates.newer_release("1.6.0", release("v1.7.0", body="<!-- beamer-notify: quiet -->"))
        self.assertFalse(quiet.notify)
        self.assertTrue(important.notify)
        self.assertTrue(feature.notify)

    def test_the_same_or_an_older_tag_is_not(self):
        self.assertIsNone(updates.newer_release("1.4.0", release("v1.4.0")))
        self.assertIsNone(updates.newer_release("1.4.0", release("v1.3.9")))

    def test_versions_compare_as_numbers(self):
        self.assertIsNotNone(updates.newer_release("1.9.0", release("v1.10.0")))
        self.assertIsNotNone(updates.newer_release("1.4", release("v1.4.1")))
        self.assertIsNotNone(updates.newer_release("1.5.9", release("v1.5.10")))
        self.assertIsNone(updates.newer_release("1.5.10", release("v1.5.9")))

    def test_drafts_prereleases_and_odd_tags_never_count(self):
        self.assertIsNone(updates.newer_release("1.3.3", release("v2.0.0", prerelease=True)))
        self.assertIsNone(updates.newer_release("1.3.3", release("v2.0.0", draft=True)))
        self.assertIsNone(updates.newer_release("1.3.3", release("v2.0.0-beta")))
        self.assertIsNone(updates.newer_release("1.3.3", {"message": "rate limited"}))
        self.assertIsNone(updates.newer_release("1.3.3", ["not", "a", "dict"]))

    def test_a_dev_build_is_never_told_to_update(self):
        self.assertIsNone(updates.newer_release("dev", release("v9.0.0")))

    def test_a_page_outside_the_project_is_replaced_by_the_releases_page(self):
        found = updates.newer_release("1.3.3", release("v1.4.0", html_url="https://example.com/beamer.exe"))
        self.assertEqual(found, updates.Release("1.4.0", updates.RELEASES_PAGE))

    def test_a_trusted_prefix_with_a_dot_segment_or_userinfo_is_replaced(self):
        # A browser resolves `..` out of the path, so a raw prefix test would open another account's file.
        for url in (
            "https://github.com/kalkman-code/beamer/../../attacker/rel/releases/download/v1/Beamer-Setup.exe",
            "https://github.com/kalkman-code/beamer/%2e%2e/%2e%2e/attacker/x",
            "https://github.com/kalkman-code/beamer/./releases",
            "https://beamerapp.co.uk/..\\evil",
            "https://beamerapp.co.uk@evil.example/beta",
            "https://beamerapp.co.uk:443@evil.example/",
            "https://beamerapp.co.uk/beta\r\nX",
            "HTTPS://GITHUB.COM/kalkman-code/beamer/releases",
            "https://github.com/kalkman-code/beamer",
        ):
            with self.subTest(url=url):
                found = updates.newer_release("1.3.3", release("v1.4.0", html_url=url))
                self.assertEqual(found, updates.Release("1.4.0", updates.RELEASES_PAGE))

    def test_a_plain_trusted_page_is_kept(self):
        for url in ("https://github.com/kalkman-code/beamer/releases/tag/v1.4.0",
                    "https://beamerapp.co.uk/beta/1.6/",
                    "https://beamerapp.co.uk/"):
            with self.subTest(url=url):
                found = updates.newer_release("1.3.3", release("v1.4.0", html_url=url))
                self.assertEqual(found, updates.Release("1.4.0", url))

    def test_version_digits_are_ascii_and_bounded(self):
        self.assertIsNone(updates.newer_release("1.3.3", release("v١.٦.٠")))
        self.assertIsNone(updates.newer_release("1.3.3", release("v1." + "9" * 4000 + ".0")))
        self.assertIsNone(updates.newer_release("1.3.3", release("v1.4.0-beta." + "9" * 4000)))
        self.assertIsNone(updates.newer_release("1.3.3", release(1.7)))
        self.assertEqual(updates.parse_version("v9999.9999.9999"), (9999, 9999, 9999))

    def test_shown_version_uses_the_same_trimmed_text_as_validation(self):
        found = updates.newer_release("1.3.3", release(" v1.4.0\n"))
        self.assertEqual(found.version, "1.4.0")


class RedirectTests(unittest.TestCase):
    def test_incomplete_body_before_the_deadline_keeps_its_original_error(self):
        from http.client import IncompleteRead
        from unittest.mock import MagicMock, patch

        error = IncompleteRead(b"partial")
        response = MagicMock()
        response.read1.side_effect = error
        context = MagicMock()
        context.__enter__.return_value = response
        with (patch.object(updates.sys, "platform", "win32"),
              patch.object(updates._OPENER, "open", return_value=context),
              patch.object(updates.time, "monotonic", return_value=0),
              patch.object(updates.threading, "Timer") as timer):
            with self.assertRaises(IncompleteRead) as caught:
                updates.fetch()
        self.assertIs(caught.exception, error)
        timer.return_value.cancel.assert_called_once_with()

    def test_trickling_body_returns_control_before_the_total_deadline(self):
        import http.server
        import threading
        import time
        from unittest.mock import patch

        class Trickle(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    self.wfile.write(b"1;")
                    while True:
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.01)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Trickle) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with patch.object(updates.sys, "platform", "win32"), patch.object(updates, "TIMEOUT_SECONDS", 0.2):
                    with self.assertRaises(OSError):
                        updates.fetch(f"http://127.0.0.1:{server.server_port}/")
            finally:
                server.shutdown()
                worker.join(2)

    def test_redirects_leave_only_for_https_on_the_two_hosts(self):
        import urllib.error
        handler = updates._Redirects()
        for target in ("http://api.github.com/x", "ftp://127.0.0.1:1/x", "https://evil.example/x",
                       "https://api.github.com.evil.example/x", "file:///etc/passwd"):
            with self.subTest(target=target), self.assertRaises(urllib.error.HTTPError):
                handler.redirect_request(None, None, 302, "Found", {}, target)
        for target in ("https://api.github.com/repos/kalkman-code/beamer/releases/latest",
                       "https://beamerapp.co.uk/beta/1.6/manifest.json"):
            with self.subTest(target=target):
                self.assertTrue(handler.allowed(target))

    def test_a_redirect_chain_is_short(self):
        self.assertLessEqual(updates._Redirects.max_redirections, 3)

    def test_macos_fetch_validates_final_url_and_handles_errors(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import sys

        def fake_foundation(data, status=200, final_url=updates.LATEST_URL, error=None):
            class FakeRequest:
                def setValue_forHTTPHeaderField_(self, value, header):
                    pass

            class FakeURL:
                def __init__(self, text):
                    self._text = text

                def absoluteString(self):
                    return self._text

            class FakeResponse:
                def statusCode(self):
                    return status

                def URL(self):
                    return FakeURL(final_url) if final_url is not None else None

            return SimpleNamespace(
                NSURL=SimpleNamespace(URLWithString_=lambda u: FakeURL(u)),
                NSURLRequestReloadIgnoringLocalCacheData=1,
                NSMutableURLRequest=SimpleNamespace(
                    requestWithURL_cachePolicy_timeoutInterval_=lambda *args: FakeRequest()),
                NSURLConnection=SimpleNamespace(
                    sendSynchronousRequest_returningResponse_error_=lambda *args: (data, FakeResponse(), error)),
            )

        with patch.object(updates.sys, "platform", "darwin"):
            with patch.dict(sys.modules, {"Foundation": fake_foundation(b'{"tag_name":"v1.6.2"}')}):
                self.assertEqual(updates.fetch(), b'{"tag_name":"v1.6.2"}')
            for bad_url in ("http://api.github.com/repos/kalkman-code/beamer/releases/latest",
                            "https://evil.example/latest", None):
                with self.subTest(bad_url=bad_url):
                    with patch.dict(sys.modules, {"Foundation": fake_foundation(b"{}", final_url=bad_url)}):
                        with self.assertRaisesRegex(OSError, "redirect refused"):
                            updates.fetch()
            with patch.dict(sys.modules, {"Foundation": fake_foundation(b"{}", status=503)}):
                with self.assertRaisesRegex(OSError, "503"):
                    updates.fetch()


class BetaTests(unittest.TestCase):
    def test_a_beta_reads_its_own_version(self):
        self.assertIsNotNone(updates.parse_version("1.5.0-beta.1"))
        self.assertIsNone(updates.parse_version("1.5.0-beta"))
        self.assertEqual(updates.parse_version("1.5.0-rc.1"), (1, 5, 0))

    def test_the_public_release_is_offered_to_a_beta_without_an_announce(self):
        self.assertEqual(updates.newer_release("1.5.0-beta.1", release("v1.5.0"))[0], "1.5.0")
        self.assertEqual(updates.newer_release("1.5.0-beta.1", release("v1.5.1"))[0], "1.5.1")
        self.assertEqual(updates.newer_release("1.5.0-beta.3", release("v1.6.0"))[0], "1.6.0")

    def test_an_older_release_is_not_offered_to_a_beta(self):
        self.assertIsNone(updates.newer_release("1.5.0-beta.1", release("v1.4.3")))
        self.assertIsNone(updates.newer_release("1.5.0-beta.1", release("v1.4.9", body="<!-- announce -->")))

    def test_an_alpha_reads_like_a_beta(self):
        self.assertEqual(updates.parse_version("1.6.0-alpha.1"), (1, 6, 0))
        self.assertEqual(updates.newer_release("1.6.0-alpha.1", release("v1.6.0"))[0], "1.6.0")
        self.assertIsNone(updates.newer_release("1.6.0-alpha.1", release("v1.5.11")))
        self.assertIsNone(updates.newer_release("1.5.11", release("v1.6.0-alpha.2")))

    def test_a_beta_is_never_offered_to_a_stable_install(self):
        self.assertIsNone(updates.newer_release("1.4.3", release("v1.5.0-beta.2")))
        self.assertIsNone(updates.newer_release("1.4.3", release("v1.5.0-beta.2", prerelease=True)))
        self.assertIsNone(updates.newer_release("1.4.3", release("v1.5.0", prerelease=True)))
        self.assertIsNone(updates.newer_release("1.4.3", release("v1.5.0-rc.1")))

    def test_a_beta_is_told_about_a_newer_beta_candidate_or_release(self):
        for current, tag in (("1.6.0-beta.1", "v1.6.0-beta.2"), ("1.6.0-beta.1", "v1.6.0-rc.1"),
                             ("1.6.0-rc.1", "v1.6.0"), ("1.6.0-beta.2", "v1.6.1"), ("1.6.0-alpha.4", "v1.6.0-beta.1")):
            with self.subTest(current=current, tag=tag):
                found = updates.newer_release(current, release(tag, prerelease="-" in tag))
                self.assertEqual((found[0], found.notify), (tag[1:], True))

    def test_a_beta_is_not_told_about_itself_or_an_older_pre_release(self):
        for current, tag in (("1.6.0-beta.2", "v1.6.0-beta.2"), ("1.6.0-beta.2", "v1.6.0-beta.1"),
                             ("1.6.0-rc.1", "v1.6.0-beta.9"), ("1.6.0-beta.1", "v1.5.15")):
            with self.subTest(current=current, tag=tag):
                self.assertIsNone(updates.newer_release(current, release(tag, prerelease="-" in tag)))

    def test_a_beta_install_reads_the_beta_manifest_for_a_later_beta(self):
        results = []
        manifest = {"version": "1.6.0-beta.2", "build": "7", "windowsSigned": False, "files": []}
        checker = updates.Checker("1.6.0-beta.1", lambda: True, results.append,
                                  fetcher=lambda: json.dumps(release("v1.5.15")).encode("utf-8"),
                                  beta_fetcher=lambda: json.dumps(manifest).encode("utf-8"),
                                  logger=updates.logging.getLogger("test-updates"))
        checker.check_once()
        self.assertEqual([(r[0], r.notify) for r in results], [("1.6.0-beta.2", True)])
        manifest["version"] = "1.6.0-beta.1"
        checker.check_once()
        self.assertIsNone(results[-1])

    def test_a_missing_beta_manifest_leaves_the_release_answer(self):
        results = []
        def missing():
            raise OSError("404")
        checker = updates.Checker("1.6.0-beta.1", lambda: True, results.append,
                                  fetcher=lambda: json.dumps(release("v1.6.0")).encode("utf-8"),
                                  beta_fetcher=missing, logger=updates.logging.getLogger("test-updates"))
        checker.check_once()
        self.assertEqual([r[0] for r in results], ["1.6.0"])

    def test_github_failure_does_not_hide_a_newer_beta_or_report_manual_failure(self):
        for manual in (False, True):
            for failure in (OSError("offline"), b'{"message":"rate limited"}', b'not json'):
                with self.subTest(manual=manual, failure=failure):
                    results, checks = [], []

                    def github():
                        if isinstance(failure, Exception):
                            raise failure
                        return failure

                    checker = updates.Checker(
                        "1.6.0-beta.1", lambda: not manual, results.append,
                        fetcher=github,
                        beta_fetcher=lambda: b'{"version":"1.6.0-beta.2","url":"https://beamerapp.co.uk/beta/1.6/"}',
                        portable=True, on_check=lambda *args: checks.append(args))
                    checker.download_url = "stale-portable-url"
                    checker.check_once(manual=manual)
                    found = updates.Release("1.6.0-beta.2", "https://beamerapp.co.uk/beta/1.6/")
                    self.assertEqual(checker.latest, found)
                    self.assertIsNone(checker.download_url)
                    self.assertFalse(checker._failed)
                    self.assertEqual(results, [] if manual else [found])
                    self.assertEqual(checks, [("checking", None), ("available", found)] if manual else [])

    def test_failed_github_and_unusable_beta_keep_cached_page_and_download(self):
        for manifest in (b'not json', b'{"version":"invalid"}', b'[]'):
            with self.subTest(manifest=manifest):
                results, checks = [], []
                checker = updates.Checker(
                    "1.6.0-beta.1", lambda: True, results.append,
                    fetcher=lambda: (_ for _ in ()).throw(OSError("offline")),
                    beta_fetcher=lambda: manifest, on_check=lambda *args: checks.append(args))
                held = updates.Release("1.6.0-beta.3", updates.RELEASES_PAGE)
                checker.latest, checker.download_url = held, "held-download"
                checker.check_once(manual=True)
                self.assertEqual(checks, [("checking", None), ("failed", None)])
                self.assertEqual(results, [])
                self.assertIs(checker.latest, held)
                self.assertEqual(checker.download_url, "held-download")

    def test_valid_current_beta_manifest_completes_when_github_is_unavailable(self):
        for version in ("1.6.0-beta.1", "1.6.0-alpha.9"):
            with self.subTest(version=version):
                checks = []
                checker = updates.Checker(
                    "1.6.0-beta.1", lambda: True, lambda found: None,
                    fetcher=lambda: (_ for _ in ()).throw(OSError("offline")),
                    beta_fetcher=lambda: json.dumps({"version": version}).encode(),
                    on_check=lambda *args: checks.append(args))
                checker.latest = updates.Release("1.6.0-beta.3", updates.RELEASES_PAGE)
                checker.download_url = "stale-download"
                checker.check_once(manual=True)
                self.assertEqual(checks, [("checking", None), ("current", None)])
                self.assertIsNone(checker.latest)
                self.assertIsNone(checker.download_url)

    def test_failed_github_still_honours_stop_and_disable_during_beta_fetch(self):
        for action, manual in (("stop", False), ("disable", False), ("stop", True)):
            with self.subTest(action=action, manual=manual):
                results, checks, calls = [], [], []
                enabled = [True]
                checker = updates.Checker(
                    "1.6.0-beta.1", lambda: enabled[0], results.append,
                    fetcher=lambda: (_ for _ in ()).throw(OSError("offline")),
                    on_check=lambda *args: checks.append(args))

                def manifest():
                    calls.append("manifest")
                    if action == "stop":
                        checker.stop()
                    else:
                        enabled[0] = False
                    return b'{"version":"1.6.0-beta.2"}'

                checker.beta_fetcher = manifest
                checker.check_once(manual=manual)
                self.assertEqual(calls, ["manifest"])
                self.assertEqual(results, [])
                self.assertIsNone(checker.latest)
                self.assertEqual(checks, [("checking", None)] if manual else [])

    def test_stopping_or_disabling_during_beta_fetch_discards_the_entire_check(self):
        for action, manual in (('stop', False), ('disable', False), ('stop', True)):
            with self.subTest(action=action, manual=manual):
                results, checks = [], []
                enabled = [True]
                checker = updates.Checker(
                    '1.6.0-beta.1', lambda: enabled[0], results.append,
                    fetcher=lambda: json.dumps(release('v1.6.0')).encode(),
                    on_check=lambda *args: checks.append(args))
                held = updates.Release('1.6.0-beta.2', updates.RELEASES_PAGE)
                checker.latest = held
                checker.download_url = 'held-download'

                def beta_fetcher():
                    if action == 'stop':
                        checker.stop()
                    else:
                        enabled[0] = False
                    return json.dumps({'version': '1.6.0-beta.3'}).encode()

                checker.beta_fetcher = beta_fetcher
                checker.check_once(manual=manual)
                self.assertEqual(results, [])
                self.assertEqual(checks, [('checking', None)] if manual else [])
                self.assertIs(checker.latest, held)
                self.assertEqual(checker.download_url, 'held-download')

    def test_a_stable_install_never_reads_the_beta_manifest(self):
        def forbidden():
            raise AssertionError("a stable install must not read the beta manifest")
        checker = updates.Checker("1.5.15", lambda: True, lambda found: None,
                                  fetcher=lambda: json.dumps(release("v1.5.15")).encode("utf-8"),
                                  beta_fetcher=forbidden, logger=updates.logging.getLogger("test-updates"))
        checker.check_once()
        self.assertIsNone(checker.latest)

    def test_a_beta_checks_for_updates_like_any_install(self):
        results = []
        checker = updates.Checker("1.5.0-beta.1", lambda: True, results.append,
                                  fetcher=lambda: json.dumps(release("v1.5.0")).encode("utf-8"),
                                  logger=updates.logging.getLogger("test-updates"))
        checker.check_once()
        self.assertEqual([r[0] for r in results], ["1.5.0"])


class CheckerTests(unittest.TestCase):
    def test_skipped_quiet_patch_does_not_consume_a_later_important_notice(self):
        results = []
        checker = updates.Checker("1.5.10", lambda: True, results.append,
                                  fetcher=lambda: json.dumps(release("v1.5.11")).encode())
        checker.check_once()
        self.assertEqual(checker.latest[0], "1.5.11")
        self.assertIsNone(updates.visible_notice(results[-1], True, ""))
        checker.fetcher = lambda: json.dumps(release(
            "v1.5.12", body="<!-- beamer-notify: important -->")).encode()
        checker.check_once()
        important = results[-1]
        self.assertEqual(updates.visible_notice(important, True, ""), important)
        checker.check_once()
        self.assertIsNone(updates.visible_notice(results[-1], True, "1.5.12"))

    def test_manual_request_arriving_after_worker_reads_flag_is_not_lost(self):
        import threading
        from unittest.mock import patch

        finished = threading.Event()
        checker = updates.Checker("1.5.11", lambda: False, lambda found: None,
                                  fetcher=lambda: json.dumps(release("v1.5.11")).encode(),
                                  on_check=lambda state, found: finished.set() if state == "current" else None)
        original = checker._manual.is_set
        injected = False

        def read_before_request():
            nonlocal injected
            pending = original()
            if not injected:
                injected = True
                checker.check_now(manual=True)
            return pending

        with patch.object(checker._manual, "is_set", side_effect=read_before_request):
            checker.check_now()
            checker.start()
            try:
                self.assertTrue(waiting.happened(finished), "an explicit request was lost at the wake boundary")
            finally:
                checker.stop()
                checker._thread.join(2)

    def test_error_payload_is_not_reported_as_up_to_date(self):
        checks = []
        checker = updates.Checker("1.5.11", lambda: True, lambda found: None,
                                  fetcher=lambda: b'{"message":"rate limited"}',
                                  on_check=lambda state, found: checks.append(state))
        checker.check_once(manual=True)
        self.assertEqual(checks, ["checking", "failed"])

    def test_explicit_check_works_with_automatic_checks_off_without_changing_setting(self):
        automatic, checks = [], []
        checker = updates.Checker("1.5.9", lambda: False, automatic.append,
                                  fetcher=lambda: json.dumps(release("v1.5.11")).encode(),
                                  on_check=lambda state, found: checks.append((state, found)))
        checker.check_once(manual=True)
        self.assertEqual(automatic, [])
        self.assertEqual(checks, [("checking", None), ("available", checker.latest)])
        self.assertEqual(checker.latest[0], "1.5.11")
        self.assertFalse(checker.enabled())

    def test_explicit_check_reports_current_and_failure_without_discarding_cached_update(self):
        checks = []
        checker = updates.Checker("1.5.11", lambda: True, lambda found: None,
                                  fetcher=lambda: json.dumps(release("v1.5.11")).encode(),
                                  on_check=lambda state, found: checks.append((state, found)))
        checker.check_once(manual=True)
        self.assertEqual(checks[-1], ("current", None))
        checker.latest = ("1.5.12", updates.RELEASES_PAGE)
        checker.fetcher = lambda: (_ for _ in ()).throw(OSError("offline"))
        checker.check_once(manual=True)
        self.assertEqual(checks[-1], ("failed", None))
        self.assertEqual(checker.latest[0], "1.5.12")

    def test_explicit_request_wakes_the_worker_and_finishes(self):
        import threading
        finished = threading.Event()
        checks = []
        def checked(state, found):
            checks.append(state)
            if state == "current":
                finished.set()
        checker = updates.Checker("1.5.11", lambda: False, lambda found: None,
                                  fetcher=lambda: json.dumps(release("v1.5.11")).encode(),
                                  on_check=checked)
        checker.start()
        try:
            checker.check_now(manual=True)
            self.assertTrue(waiting.happened(finished))
            self.assertEqual(checks, ["checking", "current"])
        finally:
            checker.stop()
            checker._thread.join(2)

    def test_switching_off_during_a_request_discards_its_answer(self):
        enabled = True
        results = []

        def fetcher():
            nonlocal enabled
            enabled = False
            return json.dumps(release("v1.6.0")).encode()

        checker = updates.Checker("1.5.9", lambda: enabled, results.append, fetcher=fetcher)
        checker.check_once()
        self.assertEqual(results, [])
        self.assertIsNone(checker.latest)

    def make(self, payload=None, enabled=True, error=None):
        results = []

        def fetcher():
            if error:
                raise error
            return json.dumps(payload).encode("utf-8")

        checker = updates.Checker("1.3.3", lambda: enabled, results.append, fetcher=fetcher,
                                  logger=updates.logging.getLogger("test-updates"))
        return checker, results

    def test_reports_a_newer_release(self):
        checker, results = self.make(release("v1.4.0"))
        checker.check_once()
        self.assertEqual(results, [updates.Release("1.4.0", "https://github.com/kalkman-code/beamer/releases/tag/v1.4.0")])

    def test_reports_none_when_current(self):
        checker, results = self.make(release("v1.3.3"))
        checker.check_once()
        self.assertEqual(results, [None])

    def test_switched_off_it_asks_nothing(self):
        checker, results = self.make(error=AssertionError("fetched while switched off"), enabled=False)
        checker.check_once()
        self.assertEqual(results, [])

    def test_a_failed_check_keeps_the_last_answer(self):
        checker, results = self.make(release("v1.4.0"))
        checker.check_once()
        checker.fetcher = lambda: (_ for _ in ()).throw(OSError("offline"))
        checker.check_once()
        self.assertEqual(checker.latest[0], "1.4.0")
        self.assertEqual(len(results), 1)

    def schedule(self, answers, steps):
        from unittest.mock import patch

        clock, asked = [1_000_000.0], []

        def fetcher():
            asked.append(clock[0] - 1_000_000.0)
            if not answers[min(len(asked), len(answers)) - 1]:
                raise OSError("offline")
            return json.dumps(release("v1.4.0")).encode("utf-8")

        checker, _results = self.make()
        checker.fetcher = fetcher
        remaining = list(steps)

        def wait(timeout):
            if not remaining:
                checker._stop.set()
                return True
            clock[0] += timeout + remaining.pop(0)
            return False

        with patch.object(checker._wake, "wait", side_effect=wait), \
                patch.object(updates.time, "time", side_effect=lambda: clock[0]):
            checker._run()
        return asked

    def test_a_check_that_failed_at_sign_in_is_tried_again_the_same_hour(self):
        asked = self.schedule([False, True], [0] * 4)
        self.assertEqual(len(asked), 2)
        self.assertLessEqual(asked[1], 3600)

    def test_an_answered_check_waits_a_whole_day(self):
        asked = self.schedule([True], [0] * 200)
        self.assertGreaterEqual(len(asked), 3)
        for earlier, later in zip(asked, asked[1:]):
            self.assertGreaterEqual(later - earlier, updates.CHECK_EVERY_SECONDS)

    def test_time_asleep_counts_towards_the_daily_check(self):
        asked = self.schedule([True], [updates.CHECK_EVERY_SECONDS + 60])
        self.assertEqual(len(asked), 2)
        self.assertLessEqual(asked[1], updates.CHECK_EVERY_SECONDS + 3600)

    def test_disabling_checks_during_a_fetch_does_not_publish_its_result(self):
        checker, results = self.make()

        def fetcher():
            checker.enabled = lambda: False
            return json.dumps(release("v1.4.0")).encode("utf-8")

        checker.fetcher = fetcher
        checker.check_once()
        self.assertEqual(results, [])
        self.assertIsNone(checker.latest)

    def test_stopping_during_a_fetch_does_not_publish_its_result(self):
        checker, results = self.make()

        def fetcher():
            checker.stop()
            return json.dumps(release("v1.4.0")).encode("utf-8")

        checker.fetcher = fetcher
        checker.check_once()
        self.assertEqual(results, [])
        self.assertIsNone(checker.latest)


class NoticeTests(unittest.TestCase):
    def test_a_quiet_patch_never_becomes_a_notice_even_after_an_explicit_check(self):
        found = updates.newer_release("1.5.10", release("v1.5.12"))
        self.assertIsNone(updates.visible_notice(found, True, ""))
        self.assertIsNone(updates.visible_notice(found, False, "", requested=True))

    def test_explicit_request_resurfaces_a_dismissed_release_with_automatic_checks_off(self):
        found = updates.Release("1.5.11", updates.RELEASES_PAGE)
        self.assertEqual(updates.visible_notice(found, False, "1.5.11", requested=True), found)
        self.assertIsNone(updates.visible_notice(found, False, "1.5.11"))
        self.assertIsNone(updates.visible_notice(found, True, "1.5.11"))

    def test_dismissal_survives_a_new_check_but_not_a_newer_version(self):
        found = updates.Release("1.5.10", "https://github.com/kalkman-code/beamer/releases/tag/v1.5.10")
        self.assertEqual(updates.visible_notice(found, True, ""), found)
        self.assertIsNone(updates.visible_notice(found, True, "1.5.10"))
        newer = updates.Release("1.5.11", updates.RELEASES_PAGE)
        self.assertEqual(updates.visible_notice(newer, True, "1.5.10"), newer)

    def test_off_setting_hides_a_cached_result_and_none_stays_hidden(self):
        self.assertIsNone(updates.visible_notice(updates.Release("1.6.0", updates.RELEASES_PAGE), False, ""))
        self.assertIsNone(updates.visible_notice(None, True, ""))

    def test_quiet_patch_stays_off_the_global_notice_even_when_requested(self):
        quiet = updates.newer_release("1.6.0", release("v1.6.1"))
        self.assertIsNone(updates.visible_notice(quiet, True, "", requested=True))


class ManualCheckTests(unittest.TestCase):
    def test_explicit_check_works_with_automatic_checks_off_without_changing_setting(self):
        events = []
        payload = release("v1.6.1")
        checker = updates.Checker("1.6.0", lambda: False, lambda found: events.append(("result", found)),
                                  fetcher=lambda: json.dumps(payload).encode(),
                                  on_check=lambda state, found: events.append((state, found)))
        checker.check_once(manual=True)
        self.assertEqual([event[0] for event in events], ["checking", "available"])
        self.assertEqual(events[-1][1][0], "1.6.1")
        self.assertFalse(checker.enabled())


class PortableCheckerTests(unittest.TestCase):
    NAME = "Beamer-Portable-1.5.10-windows-x64.zip"
    URL = "https://github.com/kalkman-code/beamer/releases/download/v1.5.10/" + NAME

    def make(self, assets, portable=True):
        payload = release("v1.5.10", assets=assets)
        results = []
        checker = updates.Checker("1.5.9", lambda: True, results.append,
                                  fetcher=lambda: json.dumps(payload).encode(), portable=portable)
        checker.check_once()
        return checker, results

    def test_portable_download_keeps_the_release_page_for_whats_new(self):
        checker, results = self.make([{"name": self.NAME, "browser_download_url": self.URL}])
        page = "https://github.com/kalkman-code/beamer/releases/tag/v1.5.10"
        self.assertEqual(checker.download_url, self.URL)
        self.assertEqual(checker.latest, updates.Release("1.5.10", page, False))
        self.assertEqual(results, [checker.latest])

    def test_missing_portable_zip_never_offers_the_installer(self):
        for assets in (None, [], {}, [None, "asset"],
                       [{"name": "Beamer-Setup-1.5.10.exe", "browser_download_url": self.URL}]):
            with self.subTest(assets=assets):
                checker, results = self.make(assets)
                self.assertEqual(checker.latest[0], "1.5.10")
                self.assertIsNone(checker.download_url)
                self.assertEqual(results, [checker.latest])

    def test_untrusted_or_wrong_release_assets_are_rejected(self):
        for url in (self.URL.replace("github.com", "github.com.evil.invalid"),
                    self.URL.replace("https:", "http:"),
                    self.URL.replace("/beamer/", "/another-project/"),
                    self.URL.replace("/v1.5.10/", "/v1.5.9/"),
                    self.URL + "?source=untrusted", self.URL + "#fragment",
                    self.URL.replace(self.NAME, "Beamer-Setup-1.5.10.exe"),
                    "https://evil.invalid/" + self.NAME):
            with self.subTest(url=url):
                checker, _ = self.make([{"name": self.NAME, "browser_download_url": url}])
                self.assertIsNone(checker.download_url)

    def test_installed_checker_keeps_its_existing_release_page_behaviour(self):
        checker, results = self.make([{"name": self.NAME, "browser_download_url": self.URL}],
                                     portable=False)
        self.assertIsNone(checker.download_url)
        self.assertEqual(results, [checker.latest])

    def test_new_answer_clears_an_asset_from_the_previous_answer(self):
        checker, _ = self.make([{"name": self.NAME, "browser_download_url": self.URL}])
        checker.fetcher = lambda: json.dumps(release("v1.5.11", assets=[])).encode()
        checker.check_once()
        self.assertEqual(checker.latest[0], "1.5.11")
        self.assertIsNone(checker.download_url)
        checker.fetcher = lambda: json.dumps(release("v1.5.9")).encode()
        checker.check_once()
        self.assertIsNone(checker.latest)
        self.assertIsNone(checker.download_url)

    def test_failed_request_keeps_matching_cached_page_and_asset(self):
        checker, _ = self.make([{"name": self.NAME, "browser_download_url": self.URL}])
        previous = checker.latest
        checker.fetcher = lambda: (_ for _ in ()).throw(OSError("synthetic offline"))
        checker.check_once()
        self.assertEqual(checker.latest, previous)
        self.assertEqual(checker.download_url, self.URL)


if __name__ == "__main__":
    unittest.main()
