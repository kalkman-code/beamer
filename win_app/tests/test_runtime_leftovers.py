import ctypes
import hashlib
import logging
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import runtime_leftovers
from core.tests import waiting


DEAD_PID = 0x7FFFFFF0
SID = "S-1-5-21-1111111111-222222222-3333333333-1001"
HELPER = {"base_library.zip": b"library", "python314.dll": b"python", "win32/win32api.pyd": b"api",
          "PySide6/plugins/platforms/qwindows.dll": b"qt" * 500}
HOLDERS = {
    "file": "f = open(sys.argv[1] + r'\\data.txt', 'rb')",
    "shared file": "import win32file; f = win32file.CreateFile("
                   "sys.argv[1] + r'\\PySide6\\plugins\\deep.txt', 0x80000000, 7, None, 3, 0, None)",
    "library": "import ctypes; f = ctypes.WinDLL(sys.argv[1] + r'\\PySide6\\loaded.dll')",
    "folder": "os.chdir(sys.argv[1] + r'\\PySide6')",
    "nothing": "pass",
}


@unittest.skipUnless(sys.platform == "win32", "Beamer unpacks itself only on Windows")
class SweepTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="beamer-leftovers-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root = self.base / "Beamer" / "Runtime"
        self.root.mkdir(parents=True)

    def copy(self, pid=DEAD_PID, digit=2, root=None):
        path = (root or self.root) / f"_MEI{pid:08x}{digit}"
        (path / "PySide6" / "plugins").mkdir(parents=True)
        (path / "Beamer.ico").touch()
        (path / "VERSION").touch()
        (path / "python314.dll").touch()
        (path / "data.txt").write_bytes(b"x" * 1000)
        (path / "PySide6" / "plugins" / "deep.txt").write_bytes(b"y" * 500)
        shutil.copyfile(Path(sys.base_prefix) / "python3.dll", path / "PySide6" / "loaded.dll")
        return path

    def files(self, path):
        return sorted(str(item.relative_to(path)) for item in path.rglob("*"))

    def hold(self, kind, path):
        process = subprocess.Popen(
            [sys.executable, "-c", f"import os, sys; {HOLDERS[kind]}; print('held', flush=True); sys.stdin.read()",
             str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, cwd=self.base)

        def release():
            if process.poll() is None:
                process.communicate("")
            process.stdout.close()
        self.addCleanup(release)
        self.assertEqual(process.stdout.readline().strip(), "held")
        return process, release

    def test_unused_copies_are_removed_and_measured(self):
        first, second = self.copy(), self.copy(digit=3)
        size = sum(item.stat().st_size for item in first.rglob("*") if item.is_file())
        result = runtime_leftovers.sweep(self.root)
        self.assertEqual(sorted(result.removed), sorted([first.name, second.name]))
        self.assertEqual(result.freed, 2 * size)
        self.assertEqual((result.in_use, result.failed), ([], {}))
        self.assertEqual(self.files(self.root), [])

    def test_a_copy_in_use_survives_whole_and_goes_once_released(self):
        for kind in ("file", "shared file", "library", "folder"):
            with self.subTest(kind=kind):
                path = self.copy()
                before = self.files(path)
                _process, release = self.hold(kind, path)
                result = runtime_leftovers.sweep(self.root)
                self.assertEqual((result.removed, result.in_use, result.failed), ([], [path.name], {}))
                self.assertEqual(self.files(path), before)
                release()
                self.assertEqual(runtime_leftovers.sweep(self.root).removed, [path.name])

    def test_a_copy_whose_unpacking_process_still_runs_survives(self):
        process, release = self.hold("nothing", self.base)
        path = self.copy(pid=process.pid)
        before = self.files(path)
        self.assertEqual(runtime_leftovers.sweep(self.root).in_use, [path.name])
        self.assertEqual(self.files(path), before)
        release()
        self.assertEqual(runtime_leftovers.sweep(self.root).removed, [path.name])

    def test_a_reused_process_number_does_not_keep_an_old_copy(self):
        process, _release = self.hold("nothing", self.base)
        path = self.copy(pid=process.pid)
        old = (time.time() - 86400) * 10_000_000 + 116444736000000000
        self.set_created(path, int(old))
        self.assertEqual(runtime_leftovers.sweep(self.root).removed, [path.name])

    def test_a_process_that_cannot_be_inspected_keeps_its_copy(self):
        path = self.copy(pid=4)
        self.assertEqual(runtime_leftovers.sweep(self.root).in_use, [path.name])
        self.assertTrue(path.is_dir())

    @staticmethod
    def set_created(path, ticks):
        import pywintypes
        import win32con
        import win32file
        handle = win32file.CreateFile(str(path), win32con.GENERIC_WRITE, 7, None, win32con.OPEN_EXISTING,
                                      win32con.FILE_FLAG_BACKUP_SEMANTICS, None)
        try:
            win32file.SetFileTime(handle, pywintypes.Time((ticks - 116444736000000000) / 10_000_000), None, None, True)
        finally:
            handle.Close()

    def test_only_names_beamer_makes_are_considered(self):
        kept = ["_MEI123", "_MEI7ffffff0", "_MEI7ffffff0x", "x_MEI7ffffff02", "_MEI7ffffff02.old",
                "Updates", "_MEIabcdefgh2"]
        for name in kept:
            (self.root / name).mkdir()
            (self.root / name / "keep.txt").touch()
        (self.root / "_MEI7ffffff04").touch()
        before = self.files(self.root)
        result = runtime_leftovers.sweep(self.root)
        self.assertEqual((result.removed, result.in_use, result.failed), ([], [], {}))
        self.assertEqual(self.files(self.root), before)

    def junction(self, target, link):
        import _winapi
        _winapi.CreateJunction(str(target), str(link))

    def test_links_are_never_followed_or_removed(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "precious.txt").write_text("keep")
        self.junction(outside, self.root / f"_MEI{DEAD_PID:08x}5")
        inner = self.copy()
        self.junction(outside, inner / "PySide6" / "linked")
        before = self.files(inner)
        result = runtime_leftovers.sweep(self.root)
        self.assertEqual(result.removed, [])
        self.assertEqual(sorted(result.failed), sorted([inner.name, f"_MEI{DEAD_PID:08x}5"]))
        self.assertEqual((outside / "precious.txt").read_text(), "keep")
        self.assertEqual(self.files(inner), before)

    def test_a_redirected_runtime_folder_is_refused(self):
        elsewhere = self.base / "elsewhere"
        for name, link in (("Runtime", self.base / "a" / "Beamer" / "Runtime"), ("", self.base / "b" / "Beamer")):
            with self.subTest(link=str(link)):
                target = elsewhere / ("one" if name else "two")
                victim = self.copy(root=target if name else target / "Runtime")
                link.parent.mkdir(parents=True)
                self.junction(target, link)
                result = runtime_leftovers.sweep(link if name else link / "Runtime")
                self.assertEqual(result.removed, [])
                self.assertEqual(len(result.failed), 1)
                self.assertTrue((victim / "data.txt").is_file())

    def test_the_running_copy_is_kept(self):
        path = self.copy()
        self.assertEqual(runtime_leftovers.sweep(self.root, keep=[path.name]).removed, [])
        self.assertTrue(path.is_dir())

    def test_a_missing_folder_is_not_a_failure(self):
        result = runtime_leftovers.sweep(self.base / "absent")
        self.assertEqual((result.removed, result.in_use, result.failed), ([], [], {}))

    def test_a_refused_copy_is_logged_once_kept_and_tried_again(self):
        refused, other = self.copy(), self.copy(digit=3)
        victim = str(refused / "PySide6" / "plugins" / "deep.txt")
        os.chmod(victim, 0o444)
        self.addCleanup(lambda: os.path.exists(victim) and os.chmod(victim, 0o666))
        before = self.files(refused)
        with self.assertLogs(runtime_leftovers.LOGGER, logging.INFO) as logs:
            self.assertFalse(runtime_leftovers.clear([self.root]))
        self.assertEqual([record.levelno for record in logs.records].count(logging.WARNING), 1)
        self.assertEqual(self.files(refused), before)
        self.assertFalse(other.exists())
        os.chmod(victim, 0o666)
        with self.assertLogs(runtime_leftovers.LOGGER, logging.INFO):
            self.assertTrue(runtime_leftovers.clear([self.root]))
        self.assertFalse(refused.exists())

    def helper_copy(self, digit=2, pid=DEAD_PID):
        path = self.root / f"_MEI{pid:08x}{digit}"
        for name, content in HELPER.items():
            (path / name).parent.mkdir(parents=True, exist_ok=True)
            (path / name).write_bytes(content)
        return path

    def sweep_released(self):
        digests = {name: hashlib.sha256(content).hexdigest() for name, content in HELPER.items()}
        table = {digests["base_library.zip"]: runtime_leftovers.fingerprint(digests)}
        with mock.patch.object(runtime_leftovers, "RELEASED_HELPERS", table):
            return runtime_leftovers.sweep(self.root, released=True)

    def test_a_released_helpers_exact_copy_is_removed(self):
        path = self.helper_copy()
        result = self.sweep_released()
        self.assertEqual((result.removed, result.failed), ([path.name], {}))
        self.assertEqual(result.freed, sum(map(len, HELPER.values())))
        self.assertFalse(path.exists())

    def test_anything_but_an_exact_copy_of_a_released_helper_is_kept(self):
        def add(path):
            (path / "notes.txt").write_text("mine")

        def add_folder_file(path):
            (path / "win32" / "notes.txt").write_text("mine")

        def change(path):
            (path / "win32" / "win32api.pyd").write_bytes(b"another build")

        def change_library(path):
            (path / "base_library.zip").write_bytes(b"another program")

        def rename(path):
            (path / "win32" / "win32api.pyd").rename(path / "win32" / "win32gui.pyd")

        def remove(path):
            (path / "win32" / "win32api.pyd").unlink()

        def empty(path):
            for name in HELPER:
                (path / name).unlink()

        for digit, spoil in enumerate((add, add_folder_file, change, change_library, rename, remove, empty), 2):
            with self.subTest(change=spoil.__name__):
                path = self.helper_copy(digit)
                spoil(path)
                before = self.files(path)
                result = self.sweep_released()
                self.assertEqual((result.removed, result.in_use, result.failed), ([], [], {}))
                self.assertEqual(self.files(path), before)

    def test_a_released_helper_in_use_is_kept_whole(self):
        path = self.helper_copy()
        (path / "data.txt").write_bytes(b"x")
        with mock.patch.dict(HELPER, {"data.txt": b"x"}):
            before = self.files(path)
            _process, release = self.hold("file", path)
            self.assertEqual(self.sweep_released().in_use, [path.name])
            self.assertEqual(self.files(path), before)
            release()
            self.assertEqual(self.sweep_released().removed, [path.name])

    def test_a_running_helpers_copy_is_kept(self):
        process, _release = self.hold("nothing", self.base)
        path = self.helper_copy(pid=process.pid)
        self.assertEqual(self.sweep_released().in_use, [path.name])
        self.assertTrue(path.is_dir())

    def test_each_kind_of_copy_is_only_cleared_by_its_own_rule(self):
        beamer, helper = self.copy(digit=8), self.helper_copy()
        self.assertEqual(self.sweep_released().removed, [helper.name])
        helper = self.helper_copy()
        self.assertEqual(runtime_leftovers.sweep(self.root).removed, [beamer.name])
        self.assertTrue(helper.is_dir())

    def test_another_programs_copy_that_cannot_be_opened_is_not_reported(self):
        self.helper_copy()
        with mock.patch.object(runtime_leftovers, "_open_child", side_effect=PermissionError("denied")):
            result = self.sweep_released()
        self.assertEqual((result.removed, result.failed), ([], {}))

    def uninstall(self, *arguments, elevated=True, profile=None):
        with mock.patch.object(runtime_leftovers, "_is_elevated", return_value=elevated), \
                mock.patch.object(runtime_leftovers, "_profile", side_effect=profile or (lambda sid: self.base)) as found:
            return runtime_leftovers.clear_for_uninstall(list(arguments)), found

    def test_an_elevated_uninstall_clears_the_named_users_folder_only(self):
        mine = self.copy(root=self.base / "AppData" / "Local" / "Beamer" / "Runtime")
        other = self.copy()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.base)}):
            result, found = self.uninstall("--user-sid", SID)
        self.assertEqual(result, runtime_leftovers.CLEARED)
        found.assert_called_once_with(SID)
        self.assertFalse(mine.exists())
        self.assertTrue(other.is_dir())
        self.assertEqual(self.uninstall("--user-sid", SID)[0], runtime_leftovers.CLEARED)

    def test_an_elevated_uninstall_says_when_a_copy_is_left(self):
        path = self.copy(root=self.base / "AppData" / "Local" / "Beamer" / "Runtime")
        _process, release = self.hold("file", path)
        before = self.files(path)
        self.assertEqual(self.uninstall("--user-sid", SID)[0], runtime_leftovers.LEFT)
        self.assertEqual(self.files(path), before)
        release()
        self.assertEqual(self.uninstall("--user-sid", SID)[0], runtime_leftovers.CLEARED)

    def test_an_elevated_uninstall_does_not_follow_a_redirected_folder(self):
        victim = self.copy(root=self.base / "elsewhere" / "Beamer" / "Runtime")
        (self.base / "AppData").mkdir()
        self.junction(self.base / "elsewhere", self.base / "AppData" / "Local")
        self.assertEqual(self.uninstall("--user-sid", SID)[0], runtime_leftovers.LEFT)
        self.assertTrue((victim / "data.txt").is_file())

    def test_a_wrong_uninstall_call_touches_nothing(self):
        path = self.copy(root=self.base / "AppData" / "Local" / "Beamer" / "Runtime")
        for arguments in ((), ("--user-sid",), ("--user-sid", ""), ("--user-sid", SID, "more"), ("--user", SID),
                          ("--user-sid", "S-1-5-18"), ("--user-sid", "S-1-5-32-544"), ("--user-sid", SID + "\\.."),
                          ("--user-sid", SID + "\n"), ("--user-sid", "nobody")):
            with self.subTest(arguments=arguments), self.assertLogs(runtime_leftovers.LOGGER, logging.ERROR):
                result, found = self.uninstall(*arguments)
                self.assertEqual(result, runtime_leftovers.REFUSED)
                found.assert_not_called()
        with self.assertLogs(runtime_leftovers.LOGGER, logging.ERROR):
            self.assertEqual(self.uninstall("--user-sid", SID, elevated=False)[0], runtime_leftovers.REFUSED)
        with self.assertLogs(runtime_leftovers.LOGGER, logging.ERROR):
            self.assertEqual(self.uninstall("--user-sid", SID, profile=OSError("no profile"))[0],
                             runtime_leftovers.REFUSED)
        self.assertTrue((path / "data.txt").is_file())

    def test_the_profile_comes_from_the_machine_and_must_be_a_local_folder(self):
        import win32api
        import winreg
        drive = win32api.GetWindowsDirectory()[:2]
        for value, expected in ((r"C:\Users\someone", r"C:\Users\someone"),
                                (r"%SystemDrive%\Users\someone", drive + r"\Users\someone"),
                                (r"%USERPROFILE%\x", None), (r"\\server\share\someone", None), ("C:someone", None),
                                (r"C:\Users\..\Windows", None), ("", None)):
            with self.subTest(value=value), mock.patch.object(winreg, "OpenKey") as opened, \
                    mock.patch.object(winreg, "QueryValueEx", return_value=(value, 2)), \
                    mock.patch.dict(os.environ, {"SystemDrive": "Z:"}):
                if expected is None:
                    with self.assertRaises(OSError):
                        runtime_leftovers._profile(SID)
                else:
                    self.assertEqual(str(runtime_leftovers._profile(SID)), expected)
                self.assertEqual(opened.call_args.args[0], winreg.HKEY_LOCAL_MACHINE)
                self.assertTrue(opened.call_args.args[1].endswith("\\" + SID))

    def test_the_real_profile_of_this_account_is_found(self):
        import win32security
        sid = win32security.ConvertSidToStringSid(runtime_leftovers._own_sids()[0])
        if not runtime_leftovers.USER_SID.fullmatch(sid):
            self.skipTest("needs an ordinary Windows account")
        self.assertTrue(runtime_leftovers._profile(sid).is_dir())
        self.assertIsInstance(runtime_leftovers._is_elevated(), bool)

    def test_work_is_spread_out(self):
        self.copy()
        sleeps = []
        runtime_leftovers.sweep(self.root, pause=0.01, sleep=sleeps.append)
        self.assertGreaterEqual(sleeps.count(0.01), 6)


class ClaimTests(unittest.TestCase):
    name = f"_MEI{DEAD_PID:08x}2"
    files = ("Beamer.ico", "VERSION", "python314.dll", "data.txt")

    def sweep(self, *, files=None, created=10, attributes=runtime_leftovers.DIRECTORY, keep=(), owner="user",
              owners=None, default_owner="user"):
        items = self.files if files is None else files
        folder = runtime_leftovers.Entry(self.name, runtime_leftovers.DIRECTORY, 0, 10)

        def entries(handle):
            if handle == "root":
                return [folder]
            return [runtime_leftovers.Entry(name, 0, 5, 11) for name in items]

        def basic(handle, query, buffer, size):
            self.assertEqual(query, 0)
            is_folder = handle == self.name
            struct.pack_into("<Q24xI", buffer, 0, created if is_folder else 11, attributes if is_folder else 0)
            return True

        def security_info(handle, *_args):
            descriptor = mock.Mock()
            descriptor.GetSecurityDescriptorOwner.return_value = (owners or {}).get(handle, owner)
            return descriptor

        kernel = mock.Mock()
        kernel.GetFileInformationByHandleEx.side_effect = basic
        security = mock.Mock()
        security.GetSecurityInfo.side_effect = security_info
        information = {security.TokenUser: ("user", 0), security.TokenOwner: default_owner}
        security.GetTokenInformation.side_effect = lambda _token, kind: information[kind]
        with mock.patch.dict(sys.modules, win32security=security, win32api=mock.Mock(), win32con=mock.Mock(),
                             pywintypes=mock.Mock(error=OSError)), \
                mock.patch.object(runtime_leftovers, "KERNEL", kernel, create=True), \
                mock.patch.object(runtime_leftovers, "_open_root", return_value="root"), \
                mock.patch.object(runtime_leftovers, "_entries", side_effect=entries), \
                mock.patch.object(runtime_leftovers, "_owner_running", return_value=False), \
                mock.patch.object(runtime_leftovers, "_open_child", side_effect=lambda parent, name, top: name) as opened:
            result = runtime_leftovers.sweep("Runtime", keep=keep)
        handles = ["root"] + [call.args[1] for call in opened.call_args_list]
        self.assertEqual(kernel.CloseHandle.call_args_list, [mock.call(handle) for handle in reversed(handles)])
        if security.OpenProcessToken.called:
            security.OpenProcessToken.return_value.Close.assert_called_once_with()
        return result, [call.args[0] for call in kernel.SetFileInformationByHandle.call_args_list]

    def test_a_name_alone_does_not_make_someone_elses_folder_a_beamer_copy(self):
        for files in (("data.txt",), ("python314.dll", "VERSION"), ("Beamer.ico", "VERSION")):
            with self.subTest(files=files):
                result, deleted = self.sweep(files=files)
                self.assertEqual((deleted, result.removed), ([], []))

    def test_the_folder_must_still_be_the_one_listed_before_the_owner_check(self):
        for change in (dict(created=20), dict(attributes=0)):
            with self.subTest(change=change):
                result, deleted = self.sweep(**change)
                self.assertEqual((deleted, result.removed), ([], []))

    def test_running_copy_is_kept_regardless_of_path_casing(self):
        result, deleted = self.sweep(keep=[self.name.upper()])
        self.assertEqual((deleted, result.removed), ([], []))

    def test_a_shared_portable_folder_keeps_other_and_unknown_owners_copies(self):
        for owner in ("someone else", None):
            with self.subTest(owner=owner):
                result, deleted = self.sweep(owner=owner)
                self.assertEqual((deleted, result.removed), ([], []))

    def test_one_file_with_a_different_or_unknown_owner_keeps_the_whole_copy(self):
        for owner in ("someone else", None):
            with self.subTest(owner=owner):
                result, deleted = self.sweep(owners={"data.txt": owner})
                self.assertEqual((deleted, result.removed, result.freed), ([], [], 0))

    def test_an_elevated_beamer_removes_copies_it_unpacked_elevated_or_not(self):
        for owner in ("administrators", "user"):
            with self.subTest(owner=owner):
                result, deleted = self.sweep(owner=owner, default_owner="administrators")
                self.assertEqual(result.removed, [self.name])
                self.assertEqual(deleted[-1], self.name)

    def test_an_ordinary_beamer_leaves_elevated_copies_alone(self):
        result, deleted = self.sweep(owner="administrators")
        self.assertEqual((deleted, result.removed), ([], []))

    def test_an_elevated_beamer_keeps_a_copy_with_mixed_or_foreign_owners(self):
        for owner, inside in (("administrators", "user"), ("user", "administrators"),
                              ("administrators", "someone else"), ("someone else", "administrators"),
                              ("administrators", None), (None, "administrators")):
            with self.subTest(owner=owner, inside=inside):
                result, deleted = self.sweep(owner=owner, owners={"data.txt": inside},
                                             default_owner="administrators")
                self.assertEqual((deleted, result.removed, result.freed), ([], [], 0))

    def test_unused_beamer_copy_still_goes_children_first(self):
        result, deleted = self.sweep()
        self.assertEqual(result.removed, [self.name])
        self.assertEqual(deleted[-1], self.name)
        self.assertCountEqual(deleted[:-1], self.files)
        self.assertEqual(result.freed, 20)

    def test_a_copy_half_removed_when_beamer_closed_is_finished_next_time(self):
        files = ("Beamer.ico", "VERSION", "python314.dll", "python3.dll", "zlib1.dll", "_ssl.pyd", "data.txt")
        _result, deleted = self.sweep(files=files)
        for removed in range(1, len(files) - 3):
            left = tuple(name for name in files if name not in deleted[:removed])
            with self.subTest(left=left):
                self.assertEqual(self.sweep(files=left)[0].removed, [self.name])

    def test_drop_helpers_unpack_the_same_identifiers_as_the_app(self):
        for recipe in ("build.spec", "build_portable.spec"):
            source = (Path(__file__).resolve().parents[1] / recipe).read_text(encoding="utf-8")
            helper = source.split("drop_analysis = Analysis(", 1)[1].split("drop_executable =", 1)[0]
            with self.subTest(recipe=recipe):
                self.assertIn("Beamer.ico", helper)
                self.assertIn("VERSION", helper)


class StartTests(unittest.TestCase):
    def test_background_clean_up_cannot_stop_startup_when_a_thread_is_unavailable(self):
        with mock.patch.object(runtime_leftovers, "roots", return_value=[Path("somewhere")]), \
                mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("no thread")), \
                self.assertLogs(runtime_leftovers.LOGGER, logging.ERROR):
            self.assertIsNone(runtime_leftovers.start())

    def test_start_returns_at_once_and_waits_before_sweeping(self):
        began, finished = threading.Event(), threading.Event()
        caller = threading.get_ident()
        seen = []

        def clear(roots, **options):
            seen.append((threading.get_ident(), list(roots), options))
            if options.get("released"):
                finished.set()
        with mock.patch.object(runtime_leftovers, "roots", return_value=[Path("somewhere")]), \
                mock.patch.object(runtime_leftovers, "clear", side_effect=clear):
            thread = runtime_leftovers.start(delay=30, wait=lambda delay: (seen.append(delay), began.wait(waiting.HANG_SECONDS)))
            self.assertTrue(thread.daemon)
            self.assertFalse(finished.is_set())
            began.set()
            self.assertTrue(waiting.happened(finished))
            thread.join(waiting.HANG_SECONDS)
        self.assertEqual(seen[0], 30)
        self.assertNotEqual(seen[1][0], caller)
        self.assertEqual(seen[1][1], [Path("somewhere")])
        self.assertGreater(seen[1][2]["pause"], 0)
        self.assertEqual([options.get("released", False) for _thread, _roots, options in seen[1:]], [False, True])

    def test_released_helpers_are_looked_for_in_the_temporary_folder(self):
        self.assertEqual(runtime_leftovers.helper_roots(), [])
        with mock.patch.object(runtime_leftovers.sys, "platform", "win32"), \
                mock.patch.object(runtime_leftovers.sys, "frozen", True, create=True), \
                mock.patch.dict(sys.modules, win32api=mock.Mock(GetTempPath=mock.Mock(return_value="somewhere"))):
            with mock.patch.object(runtime_leftovers.portable_runtime, "enabled", return_value=False):
                self.assertEqual(runtime_leftovers.helper_roots(), [Path("somewhere")])
            with mock.patch.object(runtime_leftovers.portable_runtime, "enabled", return_value=True), \
                    mock.patch.object(runtime_leftovers.portable_runtime, "data_path", return_value=Path("p/data")):
                self.assertEqual(runtime_leftovers.helper_roots(), [Path("p/data/tmp")])

    def test_the_released_helper_table_is_well_formed(self):
        self.assertEqual(len(runtime_leftovers.RELEASED_HELPERS), 10)
        for pair in runtime_leftovers.RELEASED_HELPERS.items():
            for digest in pair:
                self.assertRegex(digest, r"\A[0-9a-f]{64}\Z")

    def test_source_runs_have_nothing_to_clear(self):
        self.assertEqual(runtime_leftovers.roots(), [])
        self.assertIsNone(runtime_leftovers.start())

    def test_installed_and_portable_copies_have_their_own_folder(self):
        with mock.patch.object(runtime_leftovers.sys, "platform", "win32"), \
                mock.patch.object(runtime_leftovers.sys, "frozen", True, create=True):
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(Path(tempfile.gettempdir()).resolve())}), \
                    mock.patch.object(runtime_leftovers.portable_runtime, "enabled", return_value=False):
                self.assertEqual(runtime_leftovers.roots(),
                                 [Path(tempfile.gettempdir()).resolve() / "Beamer" / "Runtime"])
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": "relative"}), \
                    mock.patch.object(runtime_leftovers.portable_runtime, "enabled", return_value=False):
                self.assertEqual(runtime_leftovers.roots(), [])
            with mock.patch.object(runtime_leftovers.portable_runtime, "enabled", return_value=True), \
                    mock.patch.object(runtime_leftovers.portable_runtime, "data_path", return_value=Path("p/data")):
                self.assertEqual(runtime_leftovers.roots(), [Path("p/data/tmp")])


if __name__ == "__main__":
    unittest.main()
