import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from core import program_restart


class ProgramRestartTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "beamer"
        (self.root / "_internal").mkdir(parents=True)
        self.path = self.root / "Beamer"
        self.path.write_bytes(b"old")
        self.program = program_restart.Program(self.path)
        self.now = os.stat(self.path).st_ctime
        self.clock = self.enterContext(mock.patch.object(program_restart.time, "time", side_effect=lambda: self.now))
        self.packaged = self.enterContext(mock.patch.object(program_restart, "packaged", return_value=True))
        self.busy, self.restarts, self.later = False, [], []
        self.waiter = program_restart.RestartWhenFree(
            busy=lambda: self.busy, restart=lambda: self.restarts.append(True),
            later=lambda delay, call: self.later.append((delay, call)), program=self.program)

    def replace(self):
        new = self.root / "Beamer.dpkg-new"
        new.write_bytes(b"new")
        os.replace(new, self.path)
        self.now = os.stat(self.path).st_ctime + program_restart.SETTLE_SECONDS + 1

    def step(self):
        delay, call = self.later.pop(0)
        call()
        return delay

    def test_opening_an_unchanged_program_does_nothing(self):
        self.waiter.opened()
        self.assertEqual(self.later, [])

    def test_opening_after_a_replacement_restarts_once(self):
        self.replace()
        self.waiter.opened()
        self.waiter.opened()
        self.assertEqual(len(self.later), 1)
        self.assertEqual(self.restarts, [])
        self.assertEqual(self.step(), 0)
        self.assertEqual(self.restarts, [True])
        self.assertEqual(self.later, [])

    def test_a_replacement_waits_until_control_ends(self):
        self.replace()
        self.busy = True
        self.waiter.opened()
        self.step()
        self.assertEqual(self.step(), program_restart.POLL_MS)
        self.assertEqual(self.restarts, [])
        self.busy = False
        self.step()
        self.assertEqual(self.restarts, [True])

    def test_a_package_still_being_unpacked_is_not_started(self):
        self.replace()
        unfinished = self.root / "_internal" / "library.so.dpkg-new"
        unfinished.write_bytes(b"part")
        self.now = os.stat(unfinished).st_ctime + 60
        self.assertFalse(self.program.settled())
        rpm = unfinished.with_name("library.so;6769f3a1")
        unfinished.rename(rpm)
        self.assertFalse(self.program.settled())
        finished = rpm.with_name("library.so")
        rpm.rename(finished)
        self.now = os.stat(finished).st_ctime + 1
        self.assertFalse(self.program.settled())
        self.now += program_restart.SETTLE_SECONDS
        self.assertTrue(self.program.settled())

    def test_a_removed_program_is_never_restarted(self):
        self.path.unlink()
        self.waiter.opened()
        self.assertEqual(self.later, [])
        self.path.write_bytes(b"new")
        self.now = os.stat(self.path).st_ctime + 60
        self.waiter.opened()
        self.path.unlink()
        for _ in range(len(self.later)):
            self.step()
        self.assertEqual(self.restarts, [])
        self.assertEqual(self.later, [])

    def test_only_a_packaged_linux_program_restarts_itself(self):
        self.replace()
        self.packaged.return_value = False
        self.waiter.opened()
        self.assertEqual(self.later, [])
        for platform, frozen, expected in (("linux", True, True), ("linux", False, False), ("win32", True, False)):
            with self.subTest(platform=platform, frozen=frozen):
                self.assertEqual(really_packaged(platform, frozen), expected)


def really_packaged(platform, frozen, _real=program_restart.packaged):
    with mock.patch.object(program_restart, "sys", mock.Mock(platform=platform, frozen=frozen)):
        return _real()


if __name__ == "__main__":
    unittest.main()
