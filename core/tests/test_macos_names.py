import ast
import contextlib
import io
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import macos_names  # noqa: E402
import macos_sdk_names  # noqa: E402

FLOOR = (13, 0)


class MacNameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = macos_sdk_names.from_table()
        cls.names = macos_names.load_names()

    def states(self, source, names=None, floor=FLOOR):
        tree = ast.parse(source)
        scan = macos_names.PythonFile("sample.py", tree, names or self.table, floor, macos_names.own_names([macos_names.flatten(tree)[0]]))
        return {(use.name, use.line): use.state for use in scan.scan() if use.state != "old"}

    def native(self, source, suffix=".mm"):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"sample{suffix}"
            path.write_text(source, encoding="utf-8")
            return {(use.name, use.line): use.state
                    for use in macos_names.scan_native_text([path], self.table, FLOOR) if use.state != "old"}

    def test_the_oldest_macos_is_the_one_the_app_declares(self):
        setup = (ROOT / "mac_app/setup.py").read_text(encoding="utf-8")
        self.assertIn('"LSMinimumSystemVersion": MACOS_MINIMUM', setup)
        self.assertEqual(macos_names.oldest_supported(), FLOOR)
        self.assertGreaterEqual(macos_names.oldest_supported(), macos_sdk_names.TABLE_FLOOR)

    def test_beamer_uses_no_unguarded_name(self):
        uses = macos_names.scan_python(macos_names.python_sources(), self.names, FLOOR)
        uses += macos_names.scan_native_text(macos_names.native_sources(), self.names, FLOOR)
        self.assertGreater(len(uses), 25 if not self.names.complete else 5000)
        self.assertEqual([macos_names.describe(use, FLOOR) for use in uses
                          if use.state in ("unguarded", "unknown")], [])

    def test_the_ventura_crash_is_named_with_its_file_and_line(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "mac_app") as folder:
            path = Path(folder) / "heading.py"
            source = (ROOT / "mac_app/support_page.py").read_text(encoding="utf-8")
            path.write_text(source.replace("macos_compat.heading_role(AppKit)", "AppKit.NSAccessibilityHeadingRole"),
                            encoding="utf-8")
            line = path.read_text(encoding="utf-8").splitlines().index(
                next(text for text in path.read_text(encoding="utf-8").splitlines()
                     if "AppKit.NSAccessibilityHeadingRole" in text)) + 1
            errors = io.StringIO()
            with mock.patch.object(macos_names, "python_sources", return_value=[path]), \
                    mock.patch.object(macos_names, "native_sources", return_value=[]), \
                    mock.patch.object(macos_names, "load_names", return_value=self.table), \
                    mock.patch.object(sys, "argv", ["macos_names.py"]), contextlib.redirect_stderr(errors):
                self.assertEqual(macos_names.main(), 1)
            shown = path.relative_to(ROOT).as_posix()
            self.assertIn(f"{shown}:{line}: NSAccessibilityHeadingRole needs macOS 26.0, Beamer supports 13.0",
                          errors.getvalue())

    def test_every_way_of_naming_something_new_is_seen(self):
        for source, name in (
                ("import AppKit\nAppKit.NSGlassEffectView", "NSGlassEffectView"),
                ("import AppKit as a\na.NSGlassEffectView", "NSGlassEffectView"),
                ("from AppKit import \\\n  NSGlassEffectView", "NSGlassEffectView"),
                ("def f(appkit):\n return appkit.NSGlassEffectView", "NSGlassEffectView"),
                ("import AppKit\ngetattr(AppKit, 'NSGlassEffectView')", "NSGlassEffectView"),
                ("import objc\nobjc.lookUpClass('NSGlassEffectView')", "NSGlassEffectView"),
                ("def f(self):\n self.sc.SCScreenshotManager", "SCScreenshotManager"),
                ("def f(view, t):\n view.displayLinkWithTarget_selector_(t, 'go:')", "displayLinkWithTarget:selector:"),
                ("def f(view):\n view.performSelector_('displayLinkWithTarget:selector:')",
                 "displayLinkWithTarget:selector:"),
                ("def f(view):\n view.performSelector_(b'displayLinkWithTarget:selector:')",
                 "displayLinkWithTarget:selector:"),
                ("def f(lib):\n lib.AudioHardwareCreateProcessTap", "AudioHardwareCreateProcessTap"),
                ("def f(lib):\n getattr(lib, n)\nn = 'AudioHardwareCreateProcessTap'", "AudioHardwareCreateProcessTap"),
                ("def f(c):\n c.setCaptureResolution_(1)", "setCaptureResolution:")):
            with self.subTest(source):
                found = self.states(source)
                self.assertEqual({key[0]: state for key, state in found.items()}.get(name), "unguarded", found)

    def test_code_kept_in_a_string_is_read_at_its_own_line(self):
        source = "\n\nPROBE = '''\nimport AppKit\nAppKit.NSGlassEffectView\n'''\n"
        self.assertEqual(self.states(source), {("NSGlassEffectView", 5): "unguarded"})

    def test_a_real_guard_is_accepted(self):
        for source in (
                "import AppKit\nif hasattr(AppKit, 'NSGlassEffectView'):\n AppKit.NSGlassEffectView",
                "import AppKit\nx = AppKit.NSGlassEffectView if hasattr(AppKit, 'NSGlassEffectView') else None",
                "import AppKit\ntry:\n AppKit.NSGlassEffectView\nexcept AttributeError:\n pass",
                "import AppKit\ndef f():\n if not hasattr(AppKit, 'NSGlassEffectView'):\n  return\n"
                " AppKit.NSGlassEffectView",
                "import AppKit\ndef f():\n if macos_version() < (26, 0):\n  return\n AppKit.NSGlassEffectView",
                "import AppKit\nif macos_version() >= (26, 0):\n AppKit.NSGlassEffectView",
                "import AppKit\nready = hasattr(AppKit, 'NSGlassEffectView')\nif ready:\n AppKit.NSGlassEffectView",
                "import objc\ntry:\n objc.lookUpClass('NSGlassEffectView')\nexcept objc.error:\n pass"):
            with self.subTest(source):
                self.assertEqual(set(self.states(source).values()), {"guarded"})
        self.assertEqual(self.states("import AppKit\ngetattr(AppKit, 'NSGlassEffectView', None)"), {})

    def test_a_guard_that_does_not_cover_the_use_is_refused(self):
        for source in (
                "import AppKit\nif macos_version() >= (15, 0):\n AppKit.NSGlassEffectView",
                "import AppKit\nif not hasattr(AppKit, 'NSGlassEffectView'):\n AppKit.NSGlassEffectView",
                "import AppKit\nif hasattr(AppKit, 'NSGlassEffectView'):\n pass\nAppKit.NSGlassEffectView",
                "import AppKit\nif hasattr(AppKit, 'NSScreen'):\n AppKit.NSGlassEffectView",
                "import AppKit\ntry:\n AppKit.NSGlassEffectView\nexcept ValueError:\n pass",
                "import AppKit\ntry:\n def f():\n  return AppKit.NSGlassEffectView\nexcept AttributeError:\n pass",
                "import AppKit\ntry:\n pass\nexcept AttributeError:\n AppKit.NSGlassEffectView",
                "import AppKit\nif macos_version() >= (26, 0) or True:\n AppKit.NSGlassEffectView"):
            with self.subTest(source):
                self.assertEqual(set(self.states(source).values()), {"unguarded"})

    def test_a_method_added_later_to_an_old_class_needs_its_class_known(self):
        self.assertEqual(self.states("def f(thing):\n thing.modifierFlags()"), {("modifierFlags", 2): "unguarded"})
        self.assertEqual(self.states("def f(event):\n event.modifierFlags()"), {})

    def test_beamers_own_methods_are_not_system_names(self):
        self.assertEqual(self.states("class A:\n def displayLinkWithTarget_selector_(self, a, b): pass\n"
                                     "def f(a):\n a.displayLinkWithTarget_selector_(1, 2)"), {})

    def test_native_text_lookups_are_seen(self):
        self.assertEqual(self.native("\nid f(id v) { return [v performSelector:@selector(displayLinkWithTarget:selector:)]; }"),
                         {("displayLinkWithTarget:selector:", 2): "unguarded"})
        self.assertEqual(self.native('void f() {\n p = dlsym(h, "AudioHardwareCreateProcessTap"); }', ".c"),
                         {("AudioHardwareCreateProcessTap", 2): "unguarded"})
        self.assertEqual(self.native('void f() {\n if (@available(macOS 14.2, *)) dlsym(h, "AudioHardwareCreateProcessTap"); }'),
                         {("AudioHardwareCreateProcessTap", 2): "guarded"})
        self.assertEqual(self.native("// @selector(displayLinkWithTarget:selector:)\n"), {})

    def test_every_helper_the_build_compiles_is_checked(self):
        sources = {path.relative_to(ROOT).as_posix() for path in macos_names.native_sources()}
        for name in ("native/headless_viewer_mac/headless_viewer.mm", "native/headless_mac/headless_source.mm",
                     "native/video_source_mac/physical_source.mm", "native/video_codec/vt_codec.cpp",
                     "native/beamto_mac/main.m", "native/screen_view_mac/screen_view_mac.mm",
                     "tools/audio_follow/mac_audio.swift", "tools/audio_follow/mac_sender_opus.c"):
            self.assertIn(name, sources)

    def test_the_build_runs_the_check_before_it_makes_the_app(self):
        script = (ROOT / "mac_app/build_dmg.sh").read_text(encoding="utf-8")
        self.assertIn("set -euo pipefail", script)
        self.assertLess(script.index("tools/macos_names.py"), script.index("setup.py py2app"))
        commands = re.findall(r"xcrun clang(?:\+\+)? (?!--version)[^\n]*", script)
        self.assertGreater(len(commands), 5)
        self.assertEqual([line for line in commands if "-Werror=unguarded-availability" not in line], [])

    @unittest.skipUnless(sys.platform == "darwin", "needs Apple's compilers and SDK")
    def test_the_compilers_refuse_a_new_name_in_a_helper(self):
        cases = {".mm": ("#import <AppKit/AppKit.h>\nid f() {\n return NSAccessibilityHeadingRole; }\n", 3),
                 ".c": ("#include <CoreAudio/CoreAudio.h>\n#include <CoreGraphics/CoreGraphics.h>\n"
                        "void f(CGContextRef c, CGGradientRef g, CGPoint p) {\n CGContextDrawConicGradient(c, g, p, 0); }\n", 4),
                 ".swift": ("import AppKit\nfunc f() -> NSAccessibility.Role {\n return NSGlassEffectView().accessibilityRole()! }\n", 3)}
        with tempfile.TemporaryDirectory() as folder:
            for suffix, (source, line) in cases.items():
                path = Path(folder) / f"sample{suffix}"
                path.write_text(source, encoding="utf-8")
                with self.subTest(suffix):
                    problems = macos_names.compile_native([path], FLOOR)
                    self.assertTrue(any(f"sample{suffix}:{line}:" in problem for problem in problems), problems)

    @unittest.skipUnless(sys.platform == "darwin", "needs Apple's compilers and SDK")
    def test_the_shipped_helpers_compile_for_the_oldest_macos(self):
        self.assertEqual(macos_names.compile_native(macos_names.native_sources(), FLOOR), [])

    @unittest.skipUnless(sys.platform == "darwin", "needs Apple's SDK")
    def test_a_name_missing_from_this_macs_sdk_is_refused(self):
        self.assertEqual(self.states("import AppKit\nAppKit.NSNameFromAFutureMac", self.names),
                         {("NSNameFromAFutureMac", 2): "unknown"})


if __name__ == "__main__":
    unittest.main()
