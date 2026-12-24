"""Packaging must allow an ordinary Explorer launch without requesting elevation."""

import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


class WindowsLaunchManifestTests(unittest.TestCase):
    def test_main_executable_does_not_request_administrator_or_uiaccess(self):
        source = Path(__file__).resolve().parents[2] / "win_app"
        options, executables = {}, {}

        def executable(*args, **kwargs):
            options.update(kwargs)
            executables[kwargs["name"]] = kwargs

        # This inspects EXE options, so supply the runtime inputs without building native binaries.
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            runtime = Path(directory)
            (runtime / "headless-viewer.dll").touch()
            helper = runtime / "windows_audio.exe"
            opus = runtime / "opus.dll"
            helper.touch()
            opus.touch()
            licences = runtime / "Licences" / "GStreamer"
            licences.mkdir(parents=True)
            (licences / "COPYING").write_text("Synthetic licence fixture", encoding="utf-8")
            with mock.patch.dict("os.environ", {"BEAMER_HEADLESS_RUNTIME_DIR": directory,
                    "BEAMER_AUDIO_WINDOWS_HELPER": str(helper), "BEAMER_AUDIO_OPUS_LIBRARY": str(opus)}):
                runpy.run_path(str(source / "build.spec"), init_globals={
                    "SPECPATH": str(source), "workpath": str(runtime / "work"),
                    "Analysis": lambda *args, **kwargs: SimpleNamespace(
                        binaries=[], pure=[], scripts=[], datas=[]),
                    "PYZ": lambda value: value,
                    "EXE": executable,
                })
        self.assertFalse(options.get("uac_admin", False))
        self.assertFalse(options.get("uac_uiaccess", False))
        self.assertEqual({name: values.get("runtime_tmpdir") for name, values in executables.items()},
                         dict.fromkeys(("Beamer", "BeamerDropHelper"), r"%LOCALAPPDATA%\Beamer\Runtime"))

    def test_the_secure_service_never_unpacks_into_a_shared_folder(self):
        source = Path(__file__).resolve().parents[2] / "win_app"
        options, collected = {}, []
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory, \
                mock.patch.dict("os.environ", {"BEAMER_BUILD": "1"}):
            runpy.run_path(str(source / "secure_build.spec"), init_globals={
                "SPECPATH": str(source), "workpath": directory,
                "Analysis": lambda *args, **kwargs: SimpleNamespace(binaries=[], pure=[], scripts=[], datas=[]),
                "PYZ": lambda value: value,
                "EXE": lambda *args, **kwargs: options.update(kwargs),
                "COLLECT": lambda *args, **kwargs: collected.append(kwargs["name"]),
            })
        self.assertTrue(options["exclude_binaries"])
        self.assertNotIn("runtime_tmpdir", options)
        self.assertEqual(collected, ["BeamerSecure"])

    def test_portable_build_requires_and_bundles_enabled_audio_runtime(self):
        source = Path(__file__).resolve().parents[2] / "win_app"
        inputs = {}

        def analysis(*args, **kwargs):
            # The drop helper's own Analysis follows; these checks are about the main build's.
            if not args[0][0].endswith("drop_helper_main.py"):
                inputs.update(kwargs)
            return SimpleNamespace(binaries=[], pure=[], scripts=[], datas=[])

        namespace = {"SPECPATH": str(source), "Analysis": analysis,
                     "PYZ": lambda value: value, "EXE": lambda *args, **kwargs: None,
                     "COLLECT": lambda *args, **kwargs: None}
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            runtime = Path(directory)
            namespace["workpath"] = str(runtime / "work")
            helper = runtime / "windows_audio.exe"
            opus = runtime / "opus.dll"
            helper.touch()
            opus.touch()
            headless = runtime / 'headless'
            headless.mkdir()
            viewer = headless / 'headless-viewer.dll'
            viewer.touch()
            licences = headless / 'Licences/GStreamer'
            licences.mkdir(parents=True)
            (licences / 'COPYING').write_text('Synthetic GStreamer licence fixture', encoding='utf-8')
            # A cleared environment has no PATH for git, so the build number is given.
            with mock.patch.dict("os.environ", {"BEAMER_BUILD": "1"}, clear=True):
                with self.assertRaisesRegex(ValueError, "BEAMER_AUDIO_WINDOWS_HELPER"):
                    runpy.run_path(str(source / "build_portable.spec"), init_globals=namespace)
                with mock.patch.dict("os.environ", {"BEAMER_AUDIO_WINDOWS_HELPER": str(helper)}):
                    with self.assertRaisesRegex(ValueError, "BEAMER_AUDIO_OPUS_LIBRARY"):
                        runpy.run_path(str(source / "build_portable.spec"), init_globals=namespace)
                with mock.patch.dict("os.environ", {"BEAMER_AUDIO_WINDOWS_HELPER": str(helper),
                        "BEAMER_AUDIO_OPUS_LIBRARY": str(opus)}):
                    with self.assertRaisesRegex(ValueError, 'native headless viewer runtime'):
                        runpy.run_path(str(source / "build_portable.spec"), init_globals=namespace)
                    with mock.patch.dict("os.environ", {"BEAMER_HEADLESS_RUNTIME_DIR": str(headless)}):
                        runpy.run_path(str(source / "build_portable.spec"), init_globals=namespace)
        self.assertEqual(inputs['binaries'], [(str(helper), '.'), (str(opus), '.'), (str(viewer), '.')])
        self.assertIn((str(source.parent / 'tools' / 'audio_follow' / 'opus-COPYING.txt'), 'Licences'),
                      inputs['datas'])


if __name__ == "__main__":
    unittest.main()
