import contextlib
import io
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
WIN = ROOT / "win_app"
BUILD = runpy.run_path(str(ROOT / "tools" / "rig_pointer_build.py"))
MARK = BUILD["MARK"]
COMMITTED = (WIN / "rig_pointer.py").read_text(encoding="utf-8")


def pack(folder, modules, loose=()):
    from PyInstaller.archive.writers import CArchiveWriter, ZlibArchiveWriter

    code = {name: compile(source, f"{name}.py", "exec") for name, source in modules.items()}
    pyz = folder / "PYZ.pyz"
    ZlibArchiveWriter(str(pyz), [(name, f"{name}.py", "PYMODULE") for name in modules], code)
    entries = [("PYZ.pyz", str(pyz), False, "z")]
    for name in loose:
        path = folder / Path(name).name
        path.write_text("MARK = 1\n", encoding="utf-8")
        entries.append((name, str(path), False, "x"))
    exe = folder / "Beamer.exe"
    CArchiveWriter(str(exe), entries, "python314.dll")
    return exe


class CommandTests(unittest.TestCase):
    def test_public_and_private_checks_use_the_packaged_mark(self):
        main = BUILD["main"]
        for source, expect, status in ((COMMITTED, "off", 0), (BUILD["TEST_SOURCE"], "off", 1),
                                       (BUILD["TEST_SOURCE"], "on", 0), (COMMITTED, "on", 1)):
            values = BUILD["literal_values"](compile(source, "rig_pointer.py", "exec"))
            read = mock.Mock(return_value=(True, values, []))
            with self.subTest(expect=expect, values=values), mock.patch.dict(main.__globals__, read=read), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["Beamer.exe", "--expect", expect]), status)
                read.assert_called_once_with(Path("Beamer.exe"))


class CheckTests(unittest.TestCase):
    def setUp(self):
        try:
            import PyInstaller  # noqa: F401
        except ImportError:
            self.skipTest("PyInstaller is only in the build environment")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def check(self, expect, modules, loose=()):
        exe = pack(self.folder, modules, loose)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = BUILD["main"]([str(exe), "--expect", expect])
        return code, output.getvalue()

    def test_the_committed_module_passes_as_a_public_build(self):
        code, output = self.check("off", {"capture_win": "", "rig_pointer": COMMITTED})
        self.assertEqual(code, 0, output)
        self.assertIn("RIG_POINTER_OFF", output)

    def test_a_test_build_is_refused_as_a_public_build(self):
        code, output = self.check("off", {"capture_win": "", "rig_pointer": BUILD["TEST_SOURCE"]})
        self.assertEqual(code, 1)
        self.assertIn("RIG_POINTER_REFUSED", output)

    def test_a_test_build_is_recognised(self):
        code, output = self.check("on", {"capture_win": "", "rig_pointer": BUILD["TEST_SOURCE"]})
        self.assertEqual(code, 0, output)
        self.assertEqual(self.check("on", {"capture_win": "", "rig_pointer": COMMITTED})[0], 1)

    def test_anything_but_a_literal_none_is_refused(self):
        for source in ("import os\nMARK = os.environ.get('X')", "MARK = 5", "MARK = 0", "MARK = 'x'",
                       "MARK = None\nMARK = 7", "MARK = None\nOTHER = 1", "MARK = open('x').read()",
                       "from winreg import *\nMARK = None", "def f(): return 1\nMARK = None", ""):
            with self.subTest(source=source):
                code, _ = self.check("off", {"capture_win": "", "rig_pointer": source})
                self.assertEqual(code, 1)

    def test_a_missing_module_or_a_loose_copy_is_refused(self):
        self.assertEqual(self.check("off", {"capture_win": ""})[0], 1)
        for name in ("rig_pointer.py", "rig_pointer.pyc", "lib\\rig_pointer.pyd"):
            with self.subTest(name=name):
                self.assertEqual(self.check(
                    "off", {"capture_win": "", "rig_pointer": COMMITTED}, [name])[0], 1)

    def test_an_executable_with_no_pointer_capture_passes_as_public_only(self):
        self.assertEqual(self.check("off", {"other": ""})[0], 0)
        self.assertEqual(self.check("on", {"other": ""})[0], 1)


class ApplyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.pure = [("sender", "s.py", "PYMODULE"), ("rig_pointer", "r.py", "PYMODULE")]
        self.cache = {id(self.pure): {"sender": "code", "rig_pointer": "code"}}

    def test_a_build_without_the_request_is_untouched(self):
        for arguments in ([], ["--other"], ["--rig-pointer=1"]):
            with self.subTest(arguments=arguments):
                before = list(self.pure)
                self.assertFalse(BUILD["apply"](arguments, self.pure, self.folder, self.cache))
                self.assertEqual(self.pure, before)
                self.assertEqual(self.cache[id(self.pure)], {"sender": "code", "rig_pointer": "code"})

    def test_the_request_swaps_only_the_mark_module(self):
        self.assertTrue(BUILD["apply"](["--rig-pointer"], self.pure, self.folder, self.cache))
        name, path, kind = self.pure[1]
        self.assertEqual((name, kind), ("rig_pointer", "PYMODULE"))
        self.assertEqual(runpy.run_path(path)["MARK"], MARK)
        self.assertEqual(self.pure[0], ("sender", "s.py", "PYMODULE"))
        self.assertEqual(self.cache[id(self.pure)], {"sender": "code"})

    def test_the_request_fails_when_there_is_no_module_to_swap(self):
        with self.assertRaises(ValueError):
            BUILD["apply"](["--rig-pointer"], [("sender", "s.py", "PYMODULE")], self.folder, {})


class BuildScriptTests(unittest.TestCase):
    def refuse(self, *arguments):
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            self.skipTest("PowerShell is required")
        with tempfile.TemporaryDirectory() as folder:
            alone = Path(shutil.copy(WIN / "build_win_app.ps1", folder))
            result = subprocess.run(
                [shell, "-NoProfile", "-NonInteractive", "-File", str(alone), *arguments],
                capture_output=True, text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        return " ".join((result.stdout + result.stderr).split())

    def test_only_an_unsigned_private_build_can_ask_for_it(self):
        for arguments in (("-Release",), ("-CoreFlow",), ("-Unsigned", "-CoreFlow"), ("-Qualify", "x")):
            with self.subTest(arguments=arguments):
                self.assertIn("-RigPointer", self.refuse("-RigPointer", *arguments))

    def test_every_packaged_app_is_checked_before_it_is_signed(self):
        text = (WIN / "build_win_app.ps1").read_text(encoding="utf-8")
        for package, sign in (("'app') build.spec", "Sign-BeamerArtifact $Output"),
                              ("'secure') secure_build.spec", "Sign-BeamerArtifact $Binary.FullName")):
            start = text.index(package)
            check = text.index("Assert-BeamerRigPointer", start)
            self.assertLess(check, text.index(sign, start))
        portable = (WIN / "build_portable.ps1").read_text(encoding="utf-8")
        self.assertLess(portable.index("Assert-BeamerRigPointer"),
                        portable.index("Sign-BeamerArtifact -Path $Signed"))
        self.assertNotIn("RigPointer]", portable)
        self.assertNotIn("--rig-pointer", portable)

    def test_only_the_app_spec_can_make_the_swap(self):
        users = [path.name for path in WIN.glob("*.spec") if "rig_pointer" in path.read_text(encoding="utf-8")]
        self.assertEqual(users, ["build.spec"])
        self.assertNotIn("PyInstaller.config", (WIN / "build.spec").read_text(encoding="utf-8"))
        self.assertNotRegex((WIN / "build.spec").read_text(encoding="utf-8"), r"environ.*RIG")


if __name__ == "__main__":
    unittest.main()
