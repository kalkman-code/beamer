"""Installer preparation against synthetic bundles and injected native command results."""

import hashlib
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from mac_app import update_install


class MacUpdateInstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.target = self.root / "Beamer.app"
        self.bundle(self.target, "1.6.0-beta.14")
        self.asset = self.root / "update.dmg"
        self.asset.write_bytes(b"synthetic disk image")
        self.digest = hashlib.sha256(self.asset.read_bytes()).hexdigest()
        self.calls = []
        self.command_options = []
        self.source_version = "1.6.0-beta.16"
        self.source_plist_extra = {}
        self.source_team = self.staged_team = update_install.TEAM_ID
        self.source_authority = self.staged_authority = f"Developer ID Application: Toby Kalkman ({update_install.TEAM_ID})"
        self.source_adhoc = self.staged_adhoc = False
        self.extra_bundle = self.external_resource = False
        self.fail_detach = self.fail_staged_signature = False
        self.home = self.root / "home"
        self.home.mkdir()
        self.home_patch = patch.object(update_install.Path, "home", return_value=self.home)
        self.home_patch.start()
        self.addCleanup(self.home_patch.stop)
        self.child = Mock()
        self.child.poll.return_value = None
        self.popen = Mock(side_effect=self.launch_child)

    def bundle(self, path, version, extra_plist=None):
        (path / "Contents" / "Resources").mkdir(parents=True)
        (path / "Contents" / "Resources" / "VERSION").write_text(version + "\n")
        plist = {
            "CFBundleIdentifier": "uk.co.kalkman.beamer",
            "CFBundleShortVersionString": version.split("-")[0],
        }
        if extra_plist:
            plist.update(extra_plist)
        (path / "Contents" / "Info.plist").write_bytes(plistlib.dumps(plist))

    def runner(self, command, **kwargs):
        self.calls.append(command)
        self.command_options.append(kwargs)
        if command[0].endswith("hdiutil") and command[1] == "attach":
            mount = Path(command[command.index("-mountpoint") + 1])
            source = mount / "Beamer.app"
            self.bundle(source, self.source_version, self.source_plist_extra)
            if self.extra_bundle:
                self.bundle(mount / "nested" / "Beamer.app", self.source_version)
            if self.external_resource:
                (source / "Contents" / "outside").symlink_to(self.asset)
        if command[0].endswith("hdiutil") and command[1] == "detach" and self.fail_detach:
            return subprocess.CompletedProcess(command, 1, "", "busy mount")
        if command[0].endswith("ditto"):
            shutil.copytree(command[1], command[2], symlinks=True)
        if command[0].endswith("codesign"):
            stage = ".Beamer-update-" in command[-1]
            if command[1] == "--verify" and stage and self.fail_staged_signature:
                return subprocess.CompletedProcess(command, 1, "", "invalid staged signature")
            if command[1] == "-dv":
                is_target = Path(command[-1]) == self.target
                team = (update_install.TEAM_ID if is_target
                        else self.staged_team if stage else self.source_team)
                authority = (f"Developer ID Application: Toby Kalkman ({update_install.TEAM_ID})" if is_target
                             else self.staged_authority if stage else self.source_authority)
                adhoc = False if is_target else (self.staged_adhoc if stage else self.source_adhoc)
                lines = [f"TeamIdentifier={team}"]
                if authority:
                    lines.append(f"Authority={authority}")
                if adhoc:
                    lines.append("Signature=adhoc")
                return subprocess.CompletedProcess(command, 0, "", "\n".join(lines) + "\n")
        return subprocess.CompletedProcess(command, 0, "", "")

    def launch_child(self, command, **kwargs):
        helper = Path(command[1])
        (helper.parent / "ready").write_text("ready\n")
        return self.child

    def prepare(self, **kwargs):
        return update_install.prepare_update(self.asset, "1.6.0-beta.16", self.digest,
            self.target, pid=42, runner=self.runner, popen=self.popen, **kwargs)

    def test_prepare_verifies_exact_prerelease_without_starting_a_helper(self):
        prepared = self.prepare()
        self.addCleanup(prepared.cleanup)
        self.popen.assert_not_called()
        self.assertTrue(prepared.helper.is_file())
        self.assertEqual(self.calls[-1][1], "detach")
        script = prepared.helper.read_text()
        self.assertIn("/usr/bin/unzip -tq", script)
        self.assertIn("/usr/bin/ditto -c -k --keepParent", script)
        self.assertIn("^Authority=Developer ID Application: .+", script)
        self.assertIn("Signature=adhoc", script)
        self.assertNotIn(".old-", script)
        self.assertNotIn(".Trash", script)
        self.assertIn("1.6.0-beta.16", script)
        self.assertTrue(prepared.stage.name.endswith(".noindex"))
        self.assertFalse((prepared.helper.parent / "update.dmg").exists())

    def test_rollback_relaunch_requires_ready_exited_requester_and_verified_original(self):
        prepared = self.prepare()
        self.addCleanup(prepared.cleanup)
        script = prepared.helper.read_text()
        cleanup = script.split("cleanup() {", 1)[1].split("\n}", 1)[0]
        self.assertIn('[ -f "$workdir/ready" ]', cleanup)
        self.assertIn('! /bin/kill -0 "$pid" 2>/dev/null && verify "$target" "$old_version" '
                      '&& original "$target"', cleanup)
        self.assertEqual(cleanup.count('/usr/bin/open -a "$target"'), 1)
        self.assertLess(cleanup.index("restore ||"), cleanup.index('verify "$target" "$old_version"'))
        self.assertTrue(script.endswith("start_new\ninstalled=1\n"))

    def run_helper(self, *, closes=True, tamper=False, new_app="stays", edit=lambda script: script):
        tools = self.root / "tools"
        tools.mkdir(exist_ok=True)
        opened, started = self.root / "opened", self.root / "started"
        log = self.home / "Library/Logs/Beamer/Beamer.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("quit requested: reason=update source=version=1.6.0-beta.16\n")
        stand_in = """#!/bin/bash
echo "$2" >>%s
[ "$(cat "$2/Contents/Resources/VERSION")" = 1.6.0-beta.16 ] || exit 0
seconds=20
case %s in
  refused) exit 1 ;;
  unseen) exit 0 ;;
  ends) seconds=0.3 ;;
  crashes) seconds=0.3; echo "quit requested: reason=event-loop-exit" >>%s ;;
  quits) seconds=0.3; echo "quit requested: reason=tray" >>%s ;;
esac
(exec -a "$2/Contents/MacOS/Beamer" /bin/sleep "$seconds") </dev/null >/dev/null 2>&1 &
echo $! >>%s
[ %s != errs ]
""" % (shlex.quote(str(opened)), new_app, shlex.quote(str(log)), shlex.quote(str(log)),
       shlex.quote(str(started)), new_app)
        for name, body in (("codesign", '#!/bin/sh\nif [ "$1" = -dv ]; then echo TeamIdentifier=%s; '
                                        'echo "Authority=Developer ID Application: Synthetic"; fi\n' % update_install.TEAM_ID),
                           ("open", stand_in)):
            (tools / name).write_text(body)
            (tools / name).chmod(0o755)
        requester = subprocess.Popen(["/bin/sleep", "30"])
        self.addCleanup(requester.wait)
        self.addCleanup(requester.kill)
        prepared = update_install.prepare_update(self.asset, "1.6.0-beta.16", self.digest,
            self.target, pid=requester.pid, runner=self.runner, popen=self.popen)
        script = prepared.helper.read_text()
        for original, replacement in (('[ "$attempt" -lt 1500 ]', '[ "$attempt" -lt 10 ]'),
                                      ("/bin/sleep 0.5", "/bin/sleep 0.05"),
                                      ("/usr/bin/codesign", shlex.quote(str(tools / "codesign"))),
                                      ("/usr/bin/open", shlex.quote(str(tools / "open")))):
            self.assertIn(original, script)
            script = script.replace(original, replacement)
        prepared.helper.write_text(edit(script))
        helper = subprocess.Popen(["/bin/sh", str(prepared.helper)])
        self.helper, self.stage = prepared.helper, prepared.stage
        ready = prepared.helper.parent / "ready"
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(ready.exists())
        if tamper:
            (prepared.stage / "Beamer.app/Contents/Resources/VERSION").write_text("9.9.9\n")
        if closes:
            requester.kill()
            requester.wait()
        result = helper.wait(timeout=60)
        for pid in started.read_text().split() if started.exists() else []:
            command = subprocess.run(["/bin/ps", "-wwo", "comm=", "-p", pid], capture_output=True, text=True).stdout
            if command.strip() == str(self.target / "Contents/MacOS/Beamer"):
                os.kill(int(pid), signal.SIGTERM)
        version = (self.target / "Contents/Resources/VERSION").read_text().strip()
        return result, version, opened.read_text().split() if opened.exists() else []

    def test_a_new_app_that_does_not_keep_running_gives_way_to_the_old_one(self):
        inode = self.target.stat().st_ino
        for new_app in ("refused", "unseen", "ends", "crashes"):
            with self.subTest(new_app=new_app):
                (self.root / "opened").unlink(missing_ok=True)
                result, version, opened = self.run_helper(new_app=new_app)
                self.assertNotEqual(result, 0)
                self.assertEqual(version, "1.6.0-beta.14")
                self.assertEqual(self.target.stat().st_ino, inode)
                self.assertEqual(opened, [str(self.target)] * 2)
                self.assertFalse(self.stage.exists())
                self.assertFalse((self.helper.parent / "Beamer-before.zip").exists())
                self.assertEqual(update_install.take_failure("1.6.0-beta.14").version, "1.6.0-beta.16")

    def test_a_new_app_that_runs_or_is_quit_on_request_stays_installed(self):
        for new_app in ("quits", "errs"):
            with self.subTest(new_app=new_app):
                shutil.rmtree(self.target)
                self.bundle(self.target, "1.6.0-beta.14")
                (self.root / "opened").unlink(missing_ok=True)
                result, version, opened = self.run_helper(new_app=new_app)
                self.assertEqual(result, 0)
                self.assertEqual(version, "1.6.0-beta.16")
                self.assertEqual(opened, [str(self.target)])
                self.assertFalse(self.stage.exists())
                self.assertIsNone(update_install.take_failure("1.6.0-beta.14"))

    def test_a_stopped_helper_never_moves_a_running_new_app(self):
        result, version, _opened = self.run_helper(
            edit=lambda script: script.replace('      limit=10; missing=0;', '      kill -TERM $$; limit=10; missing=0;'))
        self.assertNotEqual(result, 0)
        self.assertEqual(version, "1.6.0-beta.16")
        self.assertIsNone(update_install.take_failure("1.6.0-beta.14"))

    def test_a_killed_helper_leaves_one_complete_app(self):
        for line, expected in (('if ! exchange "$staged" "$target"; then', "1.6.0-beta.14"),
                               ('verify "$target" "$version"\nstart_new', "1.6.0-beta.16")):
            with self.subTest(line=line):
                shutil.rmtree(self.target)
                self.bundle(self.target, "1.6.0-beta.14")
                result, version, opened = self.run_helper(
                    edit=lambda script: script.replace(line, "kill -KILL $$\n" + line))
                self.assertEqual(result, -signal.SIGKILL)
                self.assertEqual(version, expected)
                self.assertEqual(opened, [])
                self.assertEqual(update_install.take_failure(version) is None, version == "1.6.0-beta.16")

    def test_a_note_already_in_place_is_kept_when_no_new_one_can_be_written(self):
        result, version, _opened = self.run_helper(tamper=True, edit=lambda script: script.replace(
            "  set +e", "  set +e; rm -f \"$workdir/failure\""))
        self.assertNotEqual(result, 0)
        self.assertEqual(version, "1.6.0-beta.14")
        self.assertEqual(update_install.take_failure("1.6.0-beta.14").version, "1.6.0-beta.16")

    def test_a_disk_that_cannot_exchange_folders_still_updates_and_rolls_back(self):
        for new_app, expected in (("refused", "1.6.0-beta.14"), ("stays", "1.6.0-beta.16")):
            with self.subTest(new_app=new_app):
                _result, version, _opened = self.run_helper(
                    new_app=new_app, edit=lambda script: script.replace("/usr/bin/osascript", "/usr/bin/false"))
                self.assertEqual(version, expected)
                self.assertFalse(self.stage.exists())

    def test_a_failure_after_beamer_closes_is_reported_once_at_the_next_start(self):
        result, version, opened = self.run_helper(tamper=True)
        self.assertNotEqual(result, 0)
        self.assertEqual(version, "1.6.0-beta.14")
        self.assertEqual(opened, [str(self.target)])
        self.assertEqual(update_install.take_failure("1.6.0-beta.14").version, "1.6.0-beta.16")
        self.assertIsNone(update_install.take_failure("1.6.0-beta.14"))

    def test_a_helper_that_gives_up_on_a_hung_beamer_is_reported_at_the_next_start(self):
        result, version, opened = self.run_helper(closes=False)
        self.assertNotEqual(result, 0)
        self.assertEqual(version, "1.6.0-beta.14")
        self.assertEqual(opened, [])
        self.assertIsNotNone(update_install.take_failure("1.6.0-beta.14"))

    def test_a_finished_update_reports_no_failure(self):
        result, version, opened = self.run_helper()
        self.assertEqual(result, 0)
        self.assertEqual(version, "1.6.0-beta.16")
        self.assertEqual(opened, [str(self.target)])
        self.assertIsNone(update_install.take_failure("1.6.0-beta.14"))

    def test_a_failure_note_for_a_version_already_installed_is_cleared_silently(self):
        note = update_install._recovery_folder() / update_install._FAILURE_NOTE
        note.parent.mkdir(parents=True)
        for text in ("1.6.0-beta.16\n", "1.6.0-beta.15\n", "not a version\n"):
            with self.subTest(text=text):
                note.write_text(text)
                self.assertIsNone(update_install.take_failure("1.6.0-beta.16"))
                self.assertFalse(note.exists())

    def test_launch_waits_for_verified_ready_marker_and_is_single_use(self):
        prepared = self.prepare()
        self.assertTrue(prepared.launch())
        self.assertFalse(prepared.launch())
        self.popen.assert_called_once()
        self.assertEqual(self.popen.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(self.popen.call_args.kwargs["start_new_session"])
        prepared.cleanup()
        self.assertTrue(prepared.helper.exists(), "cleanup must not race a running helper")

    def test_prepare_rejects_bad_hash_before_mounting(self):
        self.digest = "0" * 64
        with self.assertRaisesRegex(update_install.UpdateInstallError, "checksum"):
            self.prepare()
        self.assertEqual(self.calls, [])
        self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])

    def test_metadata_and_signing_failures_detach_and_remove_private_stage(self):
        for field, value in (("source_team", "YNL35YT683-OTHER"),
                             ("staged_team", "OTHERTEAM"),
                             ("source_authority", "Apple Development: Toby Kalkman (YNL35YT683)"),
                             ("staged_authority", "Beamer Self Signed"),
                             ("source_authority", ""),
                             ("source_adhoc", True),
                             ("staged_adhoc", True),
                             ("source_version", "1.6.0-beta.15"),
                             ("extra_bundle", True),
                             ("external_resource", True),
                             ("fail_staged_signature", True)):
            with self.subTest(field=field):
                old = getattr(self, field)
                setattr(self, field, value)
                try:
                    with self.assertRaises(update_install.UpdateInstallError):
                        self.prepare()
                    self.assertEqual(self.calls[-1][1], "detach")
                    self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])
                    self.popen.assert_not_called()
                finally:
                    setattr(self, field, old)

    def test_dev_run_falls_back_without_native_commands(self):
        runner = Mock()
        self.assertIsNone(update_install.prepare_update(self.asset, "1.6.0-beta.16", self.digest,
            self.root / "app.py", runner=runner))
        runner.assert_not_called()

    def test_existing_app_symlink_is_not_a_replacement_target(self):
        other = self.root / "other"
        other.mkdir()
        link = other / "Beamer.app"
        link.symlink_to(self.target)
        with self.assertRaisesRegex(update_install.UpdateInstallError, "symlink"):
            update_install.prepare_update(self.asset, "1.6.0-beta.16", self.digest, link,
                runner=self.runner)
        self.assertEqual(self.calls, [])

    def test_cleanup_is_idempotent_and_does_not_touch_the_target(self):
        prepared = self.prepare()
        directory = prepared.helper.parent
        prepared.cleanup()
        prepared.cleanup()
        self.assertFalse(prepared.stage.exists())
        self.assertFalse(directory.exists())
        self.assertTrue(self.target.is_dir())
        self.assertEqual((self.target / "Contents/Resources/VERSION").read_text().strip(), "1.6.0-beta.14")

    def test_an_app_this_user_cannot_move_is_refused_before_anything_is_staged(self):
        self.target.chmod(0o555)
        self.addCleanup(self.target.chmod, 0o755)
        with self.assertRaisesRegex(update_install.UpdateInstallError, "cannot be replaced"):
            self.prepare()
        self.assertEqual(self.calls, [])

    def recovery_folder(self, name, age, marked=True):
        folder = self.home / "Library/Application Support/Beamer/UpdateRecovery" / name
        folder.mkdir(parents=True)
        (folder / "Beamer-before.zip").write_bytes(b"old app")
        if marked:
            (folder / update_install._MARKER).write_text(update_install._MARKER_CONTENT)
        os.utime(folder, (time.time() - age,) * 2)
        return folder

    def test_preparing_an_update_removes_only_its_own_old_recovery_folders(self):
        week = update_install.STALE_RECOVERY_SECONDS
        stale = self.recovery_folder("update-stale", week + 60)
        recent = self.recovery_folder("update-recent", week - 60)
        unknown = self.recovery_folder("update-unknown", week + 60, marked=False)
        mounted = self.recovery_folder("update-mounted", week + 60)
        (mounted / "mount.noindex").mkdir()
        os.utime(mounted, (time.time() - week - 60,) * 2)
        for folder in (recent, unknown, mounted):
            folder.parent.chmod(0o700)
        with patch.object(update_install.os.path, "ismount",
                          side_effect=lambda path: Path(path) == mounted / "mount.noindex"):
            prepared = self.prepare()
        self.addCleanup(prepared.cleanup)
        self.assertFalse(stale.exists())
        for folder in (recent, unknown, mounted):
            self.assertTrue(folder.is_dir(), folder.name)

    def test_preparing_an_update_removes_only_its_own_old_staging_folders(self):
        week = update_install.STALE_RECOVERY_SECONDS
        folders = {}
        for name, age, marked in (("stale", week + 60, True), ("recent", week - 60, True), ("unknown", week + 60, False)):
            folder = self.root / f".Beamer-update-{name}.noindex"
            folder.mkdir()
            if marked:
                (folder / update_install._MARKER).write_text(update_install._MARKER_CONTENT)
            os.utime(folder, (time.time() - age,) * 2)
            folders[name] = folder
        prepared = self.prepare()
        self.addCleanup(prepared.cleanup)
        self.assertEqual({name for name, folder in folders.items() if folder.exists()}, {"recent", "unknown"})

    def test_helper_launch_failure_cleans_unlaunched_private_files(self):
        self.popen.side_effect = OSError("cannot start helper")
        prepared = self.prepare()
        with self.assertRaisesRegex(OSError, "cannot start helper"):
            prepared.launch()
        self.assertFalse(prepared.stage.exists())
        self.assertFalse(prepared.helper.parent.exists())

    def test_detach_failure_retains_mount_for_safe_later_cleanup(self):
        self.fail_detach = True
        with self.assertRaisesRegex(update_install.UpdateInstallError, "busy mount"):
            self.prepare()
        mount = Path(next(command for command in self.calls if command[1] == "attach")[-2])
        self.assertTrue(mount.exists())
        self.assertTrue((mount.parent / "update.dmg").is_file())
        self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])

    def test_launch_refuses_a_helper_that_exits_before_ready(self):
        self.popen.side_effect = None
        self.popen.return_value = self.child
        self.child.poll.return_value = 1
        prepared = self.prepare()
        with self.assertRaisesRegex(update_install.UpdateInstallError, "helper"):
            prepared.launch()
        self.assertFalse(prepared.stage.exists())

    def test_launch_refuses_ready_marker_from_an_exited_helper(self):
        self.child.poll.return_value = 1
        prepared = self.prepare()
        with self.assertRaisesRegex(update_install.UpdateInstallError, "helper"):
            prepared.launch()
        self.assertFalse(prepared.stage.exists())
        self.assertFalse(prepared.helper.parent.exists())

    def test_download_size_limit_rejects_before_mount_and_cleans_its_copy(self):
        with patch.object(update_install, "MAX_DMG_BYTES", 8):
            with self.assertRaisesRegex(update_install.UpdateInstallError, "size limit"):
                self.prepare()
        self.assertEqual(self.calls, [])
        recovery = self.home / "Library/Application Support/Beamer/UpdateRecovery"
        self.assertEqual(list(recovery.iterdir()), [])

    def test_cleanup_refuses_a_directory_without_its_ownership_marker(self):
        prepared = self.prepare()
        marker = prepared.stage / update_install._MARKER
        marker.unlink()
        retained = prepared.stage / "unrecognised.txt"
        retained.write_text("keep this synthetic file")
        with self.assertRaises(update_install.UpdateInstallError):
            prepared.cleanup()
        self.assertTrue(retained.is_file())
        marker.write_text("Beamer updater\n")
        prepared.cleanup()

    def test_ready_timeout_stops_only_its_child_before_cleaning_private_files(self):
        self.popen.side_effect = None
        self.popen.return_value = self.child
        self.child.terminate.side_effect = lambda: setattr(self.child.poll, "return_value", 1)
        prepared = self.prepare()
        with patch.object(update_install.time, "monotonic",
                          side_effect=[0, 0, update_install.READY_TIMEOUT_SECONDS + 1]), \
                patch.object(update_install.time, "sleep"):
            with self.assertRaisesRegex(update_install.UpdateInstallError, "ready"):
                prepared.launch()
        self.child.terminate.assert_called_once_with()
        self.child.wait.assert_called_once_with(timeout=5)
        self.assertFalse(prepared.stage.exists())

    def set_current_version(self, version):
        contents = self.target / "Contents"
        (contents / "Resources/VERSION").write_text(version + "\n")
        (contents / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "uk.co.kalkman.beamer",
            "CFBundleShortVersionString": version.split("-")[0],
        }))

    def test_stale_equal_and_stable_to_prerelease_updates_fail_before_mounting(self):
        for current, offered in (("1.6.0-beta.16", "1.6.0-beta.16"),
                                 ("1.6.0-beta.17", "1.6.0-beta.16"),
                                 ("1.6.0-rc.1", "1.6.0-beta.16"),
                                 ("1.6.0", "1.6.0-beta.16"),
                                 ("1.6.0", "1.6.1-beta.1")):
            with self.subTest(current=current, offered=offered):
                self.set_current_version(current)
                self.calls.clear()
                with self.assertRaisesRegex(update_install.UpdateInstallError, "upgrade"):
                    update_install.prepare_update(self.asset, offered, self.digest, self.target,
                        pid=42, runner=self.runner, popen=self.popen)
                self.assertFalse(any(command[0].endswith("hdiutil") for command in self.calls))
                self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])

    def test_allowed_prerelease_and_stable_upgrades_follow_current_update_ordering(self):
        for current, offered in (("1.6.0-alpha.9", "1.6.0-beta.16"),
                                 ("1.6.0-beta.99", "1.6.0-rc.1"),
                                 ("1.6.0-rc.1", "1.6.0"),
                                 ("1.5.18", "1.6.0")):
            with self.subTest(current=current, offered=offered):
                self.set_current_version(current)
                self.source_version = offered
                prepared = update_install.prepare_update(self.asset, offered, self.digest,
                    self.target, pid=42, runner=self.runner, popen=self.popen)
                self.assertIsInstance(prepared, update_install.PreparedUpdate)
                prepared.cleanup()

    def test_native_preparation_commands_have_a_bounded_timeout(self):
        prepared = self.prepare()
        self.addCleanup(prepared.cleanup)
        self.assertTrue(self.command_options)
        self.assertTrue(all(options.get("timeout") == 45 for options in self.command_options))

    def test_timed_out_stage_verification_still_detaches_and_cleans(self):
        def timeout_staged(command, **kwargs):
            if command[0].endswith("codesign") and ".Beamer-update-" in command[-1]:
                raise subprocess.TimeoutExpired(command, 45)
            return self.runner(command, **kwargs)

        with self.assertRaisesRegex(update_install.UpdateInstallError, "timed out"):
            update_install.prepare_update(self.asset, self.source_version, self.digest,
                self.target, pid=42, runner=timeout_staged, popen=self.popen)
        self.assertEqual(self.calls[-1][1], "detach")
        self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])
        self.popen.assert_not_called()

    def test_codesign_verify_enforces_developer_id_requirement_in_prepare_and_helper(self):
        prepared = self.prepare()
        self.addCleanup(prepared.cleanup)
        verify_calls = [cmd for cmd in self.calls if cmd[0].endswith("codesign") and cmd[1] == "--verify"]
        self.assertEqual(len(verify_calls), 3)
        expected_req = f"-R={update_install._DEVELOPER_ID_REQUIREMENT}"
        for cmd in verify_calls:
            self.assertIn(expected_req, cmd)
            self.assertIn("anchor apple generic", expected_req)
            self.assertIn("field.1.2.840.113635.100.6.1.13", expected_req)
        script = prepared.helper.read_text()
        self.assertIn("anchor apple generic", script)
        self.assertIn("field.1.2.840.113635.100.6.1.13", script)
        syntax = subprocess.run(["/bin/sh", "-n", str(prepared.helper)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

    def test_ventura_accepts_1_6_minimum_os_on_intel_and_apple_silicon(self):
        self.set_current_version("1.6.1")
        self.source_version = "1.6.4"
        self.source_plist_extra = {
            "LSMinimumSystemVersion": "13.0",
            "LSMinimumSystemVersionByArchitecture": {"x86_64": "13.0", "arm64": "13.0"},
        }
        for host_os in ("13.0", "13.7.8"):
            for arch in ("x86_64", "arm64"):
                with self.subTest(host_os=host_os, arch=arch):
                    with patch.object(update_install.platform, "mac_ver", return_value=(host_os, ("", "", ""), arch)), \
                            patch.object(update_install.platform, "machine", return_value=arch):
                        prepared = update_install.prepare_update(
                            self.asset, "1.6.4", self.digest, self.target,
                            pid=42, runner=self.runner, popen=self.popen)
                        self.assertIsInstance(prepared, update_install.PreparedUpdate)
                        prepared.cleanup()

    def test_older_macos_or_higher_architecture_minimum_is_rejected_before_staging(self):
        self.set_current_version("1.6.1")
        self.source_version = "1.6.4"
        cases = (
            ("12.7.6", "x86_64", {"LSMinimumSystemVersion": "13.0",
                                  "LSMinimumSystemVersionByArchitecture": {"x86_64": "13.0", "arm64": "13.0"}},
             "macOS 13.0"),
            ("13.7.8", "x86_64", {"LSMinimumSystemVersion": "14.0",
                                  "LSMinimumSystemVersionByArchitecture": {"x86_64": "14.0", "arm64": "14.0"}},
             "macOS 14.0"),
            ("13.7.8", "x86_64", {"LSMinimumSystemVersion": "13.0",
                                  "LSMinimumSystemVersionByArchitecture": {"x86_64": "14.2", "arm64": "13.0"}},
             "macOS 14.2"),
        )
        for host_os, arch, extra, expected in cases:
            with self.subTest(host_os=host_os, arch=arch, extra=extra):
                self.source_plist_extra = extra
                self.calls.clear()
                with patch.object(update_install.platform, "mac_ver", return_value=(host_os, ("", "", ""), arch)), \
                        patch.object(update_install.platform, "machine", return_value=arch):
                    with self.assertRaisesRegex(update_install.UpdateInstallError, expected):
                        update_install.prepare_update(
                            self.asset, "1.6.4", self.digest, self.target,
                            pid=42, runner=self.runner, popen=self.popen)
                self.assertEqual(self.calls[-1][1], "detach")
                self.assertFalse(any(cmd[0].endswith("ditto") for cmd in self.calls))
                self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])
                self.popen.assert_not_called()

    def test_invalid_minimum_macos_metadata_is_rejected_before_staging(self):
        self.set_current_version("1.6.1")
        self.source_version = "1.6.4"
        for extra in ({"LSMinimumSystemVersion": "ventura"},
                      {"LSMinimumSystemVersionByArchitecture": "13.0"},
                      {"LSMinimumSystemVersionByArchitecture": {"x86_64": "not-a-version"}}):
            with self.subTest(extra=extra):
                self.source_plist_extra = extra
                self.calls.clear()
                with patch.object(update_install.platform, "mac_ver", return_value=("13.7.8", ("", "", ""), "x86_64")), \
                        patch.object(update_install.platform, "machine", return_value="x86_64"):
                    with self.assertRaisesRegex(update_install.UpdateInstallError, "minimum macOS"):
                        update_install.prepare_update(
                            self.asset, "1.6.4", self.digest, self.target,
                            pid=42, runner=self.runner, popen=self.popen)
                self.assertEqual(self.calls[-1][1], "detach")
                self.assertEqual(list(self.root.glob(".Beamer-update-*.noindex")), [])


if __name__ == "__main__":
    unittest.main()
