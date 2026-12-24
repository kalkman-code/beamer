"""Check native desktop context without requesting consent or launching apps."""

import sys
import os
import plistlib
from pathlib import Path
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

if not __package__:
    import automation_guard  # noqa: F401

import desktop_context_mac as context
from core.tests import waiting


class Script:
    def __init__(self, values):
        self.values = values
        self.reads = []

    def read(self, *path):
        self.reads.append(path)
        return self.values[path]

    def count(self, path, element):
        self.reads.append((*path, "count", element))
        return self.values[(*path, "count", element)]


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.native = Mock()
        self.native.frontmost.return_value = {"id": "test.app", "name": "Editor", "pid": 17}
        self.native.audio.return_value = {"volume": .35, "muted": False}
        self.native.window_title.return_value = "A private title"
        self.native.script.return_value = None
        self.adapter = context.DesktopContextAdapter(native=self.native)

    def snapshot(self, **flags):
        results = []
        worker = threading.Thread(target=lambda: results.append(self.adapter.snapshot(**flags)))
        worker.start()
        waiting.ended(worker)
        self.assertFalse(worker.is_alive(), "snapshot did not finish")
        return results[0]

    def test_default_reads_only_identity_and_audio(self):
        self.assertEqual(self.snapshot(), {
            "app": {"id": "test.app", "name": "Editor"},
            "audio": {"volume": .35, "muted": False}, "media": None, "presentation": None,
        })
        self.native.window_title.assert_not_called()
        self.native.script.assert_not_called()

    def test_truthy_values_do_not_enable_private_fields(self):
        self.snapshot(include_window_title=1, include_media="yes", include_presentation=1,
                      include_notes="yes")
        self.native.window_title.assert_not_called()
        self.native.script.assert_not_called()

    def test_title_is_explicit_bounded_and_failure_keeps_identity(self):
        self.native.window_title.return_value = "x" * 5000
        self.assertEqual(len(self.snapshot(include_window_title=True)["app"]["window_title"]), 512)
        self.native.window_title.side_effect = RuntimeError("must never be logged")
        self.assertEqual(self.snapshot(include_window_title=True)["app"],
                         {"id": "test.app", "name": "Editor"})

    def test_sections_fail_independently_and_invalid_audio_is_absent(self):
        self.native.frontmost.side_effect = RuntimeError("private")
        self.assertIsNotNone(self.snapshot()["audio"])
        for audio in ({"volume": 2, "muted": False}, {"volume": float("nan"), "muted": False},
                      {"volume": True, "muted": False}, {"volume": .5, "muted": 1}):
            self.native.audio.return_value = audio
            self.assertIsNone(self.snapshot()["audio"])

    def test_main_thread_never_runs_native_queries(self):
        self.assertEqual(self.adapter.snapshot(), dict.fromkeys(("app", "audio", "media", "presentation")))
        self.native.frontmost.assert_not_called()

    def test_access_request_requires_explicit_categories_and_returns_only_safe_statuses(self):
        self.assertEqual(self.adapter.request_access(), {})
        self.assertEqual(self.adapter.request_access(include_media=1, include_presentation="yes"), {})
        self.native.request_access.assert_not_called()
        self.native.request_access.side_effect = lambda app: {
            "com.apple.Music": "granted", "com.spotify.client": None,
            "com.apple.iWork.Keynote": "denied", "com.microsoft.Powerpoint": "unexpected private text",
        }[app]
        self.assertEqual(self.adapter.request_access(include_media=True, include_presentation=True), {
            "com.apple.Music": "granted", "com.apple.iWork.Keynote": "denied",
            "com.microsoft.Powerpoint": "unavailable",
        })

    def test_frontmost_app_does_not_choose_automation_targets(self):
        self.native.frontmost.return_value = {"id": "com.apple.iChat", "name": "Messages", "pid": 17}
        self.native.request_access.return_value = "granted"
        media = ("com.apple.Music", "com.spotify.client")
        slides = ("com.apple.iWork.Keynote", "com.microsoft.Powerpoint")
        sample = self.snapshot(include_media=True, include_presentation=True)
        self.assertEqual(sample["app"]["id"], "com.apple.iChat")
        self.native.request_access.assert_not_called()
        self.assertEqual(self.native.script.call_args_list, [call(app) for app in media + slides])
        for category, targets in (("include_media", media), ("include_presentation", slides)):
            with self.subTest(category=category):
                self.native.request_access.reset_mock()
                self.assertEqual(self.adapter.request_access(**{category: True}), dict.fromkeys(targets, "granted"))
                self.assertEqual(self.native.request_access.call_args_list, [call(app) for app in targets])
        self.native.frontmost.assert_called_once_with()

    def test_music_and_spotify_are_separate_and_playing_wins(self):
        music = Script({("player state",): "paused", ("current track", "name"): "Song",
                        ("current track", "artist"): "Artist"})
        spotify = Script({("player state",): "playing", ("current track", "name"): "Other",
                          ("current track", "artist"): "Someone"})
        self.native.script.side_effect = lambda app: {
            "com.apple.Music": music, "com.spotify.client": spotify,
        }.get(app)
        self.assertEqual(self.snapshot(include_media=True)["media"], {
            "app_id": "com.spotify.client", "title": "Other", "artist": "Someone", "state": "playing",
        })

    def test_stopped_player_does_not_query_a_nonexistent_track(self):
        music = Script({("player state",): "stopped"})
        self.native.script.side_effect = lambda app: music if app == "com.apple.Music" else None
        self.assertEqual(self.snapshot(include_media=True)["media"], {
            "app_id": "com.apple.Music", "title": "", "artist": "", "state": "stopped",
        })
        self.assertEqual(music.reads, [("player state",)])

    def test_keynote_never_reads_notes_without_explicit_consent(self):
        keynote = Script({("playing",): True, ("#document", "current slide", "slide number"): 3,
                          ("#document", "count", "slide"): 8,
                          ("#document", "current slide", "presenter notes"): "Secret notes"})
        self.native.script.side_effect = lambda app: keynote if app == "com.apple.iWork.Keynote" else None
        result = self.snapshot(include_presentation=True, include_notes=1)["presentation"]
        self.assertEqual(result, {"app_id": "com.apple.iWork.Keynote", "slide": 3, "total": 8})
        self.assertFalse(any("presenter notes" in path for path in keynote.reads))
        self.assertEqual(self.snapshot(include_presentation=True, include_notes=True)
                         ["presentation"]["notes"], "Secret notes")

    def test_notes_failure_keeps_slide_numbers(self):
        keynote = Script({("playing",): True, ("#document", "current slide", "slide number"): 2,
                          ("#document", "count", "slide"): 5})
        self.native.script.side_effect = lambda app: keynote if app == "com.apple.iWork.Keynote" else None
        self.assertEqual(self.snapshot(include_presentation=True, include_notes=True)["presentation"],
                         {"app_id": "com.apple.iWork.Keynote", "slide": 2, "total": 5})

    def test_powerpoint_reads_active_show_and_rejects_invalid_ranges(self):
        path = ("active presentation", "slide show window", "slide show view", "slide", "slide index")
        powerpoint = Script({path: 4, ("active presentation", "count", "slide"): 9})
        self.native.script.side_effect = lambda app: powerpoint if app == "com.microsoft.Powerpoint" else None
        self.assertEqual(self.snapshot(include_presentation=True)["presentation"],
                         {"app_id": "com.microsoft.Powerpoint", "slide": 4, "total": 9})
        powerpoint.values[path] = 10
        self.assertIsNone(self.snapshot(include_presentation=True)["presentation"])

    def test_powerpoint_notes_use_only_current_slides_notes_placeholder_when_consented(self):
        path = ("active presentation", "slide show window", "slide show view", "slide")
        notes = (*path, "notes page", "#place holder:2", "text frame", "text range", "content")
        powerpoint = Script({(*path, "slide index"): 2, ("active presentation", "count", "slide"): 9,
                             notes: "Current speaker notes"})
        self.native.script.side_effect = lambda app: powerpoint if app == "com.microsoft.Powerpoint" else None
        self.snapshot(include_presentation=True)
        self.assertNotIn(notes, powerpoint.reads)
        self.assertEqual(self.snapshot(include_presentation=True, include_notes=True)
                         ["presentation"]["notes"], "Current speaker notes")


class NativeBoundaryTests(unittest.TestCase):
    def test_unsupported_targets_never_reach_a_permission_check(self):
        native = context._MacNative()
        app = SimpleNamespace(processIdentifier=lambda: 17)
        with patch.object(native, "_running", return_value=app) as running, \
                patch.object(native, "_allowed", return_value=True) as allowed:
            for target in ("com.apple.iChat", "com.apple.Messages", "com.apple.Finder", "com.apple.Music.other"):
                with self.subTest(target=target):
                    self.assertIsNone(native.request_access(target))
            running.assert_not_called()
            allowed.assert_not_called()

    def test_explicit_native_access_request_is_only_path_that_asks_for_consent(self):
        native = context._MacNative()
        with patch.object(native, "_running", return_value=None), patch.object(native, "_allowed") as allowed:
            self.assertIsNone(native.request_access("com.apple.Music"))
            allowed.assert_not_called()
        app = SimpleNamespace(processIdentifier=lambda: 17)
        for target in ("com.apple.Music", "com.spotify.client", "com.apple.iWork.Keynote", "com.microsoft.Powerpoint"):
            with self.subTest(target=target), patch.object(native, "_running", return_value=app) as running, \
                    patch.object(native, "_allowed", return_value=True) as allowed:
                self.assertEqual(native.request_access(target), "granted")
                running.assert_called_once_with(target)
                allowed.assert_called_once_with(17, ask=True)

    def test_title_preflight_explicitly_disables_accessibility_prompt(self):
        ax = Mock()
        ax.kAXTrustedCheckOptionPrompt = "prompt"
        ax.AXIsProcessTrustedWithOptions.return_value = False
        # Only this one key: patch.dict restores sys.modules whole and so dropped objc, Foundation
        # and CoreFoundation, first imported inside it, which broke every later native sample.
        saved = sys.modules.get("ApplicationServices")
        sys.modules["ApplicationServices"] = ax
        try:
            self.assertIsNone(context._MacNative().window_title(17))
        finally:
            if saved is None:
                sys.modules.pop("ApplicationServices", None)
            else:
                sys.modules["ApplicationServices"] = saved
        ax.AXIsProcessTrustedWithOptions.assert_called_once_with({"prompt": False})
        ax.AXUIElementCreateApplication.assert_not_called()

    def test_automation_preflight_never_asks_for_permission(self):
        ae = Mock()
        ae.AECreateDesc.return_value = 0
        ae.AEDeterminePermissionToAutomateTarget.return_value = -1744
        with patch.object(context.ctypes, "CDLL", return_value=ae):
            self.assertFalse(context._MacNative()._allowed(17))
        self.assertIs(ae.AEDeterminePermissionToAutomateTarget.call_args.args[-1], False)
        ae.AEDisposeDesc.assert_called_once()

    def test_missing_or_denied_running_app_never_sends_event(self):
        native = context._MacNative()
        with patch.object(native, "_running", return_value=None), patch.object(native, "_allowed") as allowed:
            self.assertIsNone(native.script("com.spotify.client"))
            allowed.assert_not_called()
        app = SimpleNamespace(processIdentifier=lambda: 17)
        with patch.object(native, "_running", return_value=app), \
                patch.object(native, "_allowed", return_value=False), \
                patch.object(context, "_ScriptSession") as session:
            self.assertIsNone(native.script("com.spotify.client"))
            session.assert_not_called()

    def test_dictionary_requires_real_properties_and_only_maps_known_enums(self):
        dictionary = context._Dictionary(b'''<dictionary><suite>
          <class name="application" code="capp"><property name="player state" code="pPlS" type="state"/>
          <property name="current track" code="pTrk" type="track"/></class>
          <class name="track" code="cTrk"><property name="name" code="pnam" type="text"/></class>
          <enumeration name="state" code="stat"><enumerator name="playing" code="kPSP"/></enumeration>
        </suite></dictionary>''')
        self.assertEqual(dictionary.property("application", "current track"), ("pTrk", "track"))
        with self.assertRaises(KeyError):
            dictionary.property("track", "presenter notes")
        self.assertEqual(dictionary.enums[context._fourcc("kPSP")], "playing")

    def test_iwork_standard_dictionary_include_supplies_document_elements(self):
        dictionary = context._Dictionary(b'''<dictionary xmlns:xi="http://www.w3.org/2001/XInclude">
          <xi:include href="file:///System/Library/ScriptingDefinitions/CocoaStandard.sdef"
                      xpointer="xpointer(/dictionary/suite)"/>
          <suite><class-extension extends="document">
            <property name="current slide" code="Kcsl" type="slide"/>
          </class-extension><class name="slide" code="Ksld"/></suite>
        </dictionary>''')
        self.assertEqual(dictionary.element("application", "document"), "docu")
        self.assertEqual(dictionary.property("document", "current slide"), ("Kcsl", "slide"))

    def test_send_disallows_prompts_and_has_a_deadline(self):
        descriptor = Mock()
        reply = Mock()
        reply.paramDescriptorForKeyword_.side_effect = lambda code: None if code == context._fourcc("errn") else Mock()
        descriptor.sendEventWithOptions_timeout_error_.return_value = (reply, None)
        session = context._ScriptSession.__new__(context._ScriptSession)
        session.deadline = context.time.monotonic() + .2
        session._send(descriptor)
        mode, timeout, error = descriptor.sendEventWithOptions_timeout_error_.call_args.args
        self.assertTrue(mode & 0x00020000)
        self.assertTrue(mode & 0x10)
        self.assertLessEqual(timeout, .25)
        session.deadline = 0
        with self.assertRaises(TimeoutError):
            session._send(descriptor)


class SafeNativeIdleTests(unittest.TestCase):
    def test_native_preflight_for_own_pid_is_noninteractive(self):
        ae = Mock()
        ae.AECreateDesc.return_value = 0
        ae.AEDeterminePermissionToAutomateTarget.return_value = 0
        with patch.object(context.ctypes, "CDLL", return_value=ae):
            self.assertIsInstance(context._MacNative()._allowed(os.getpid()), bool)
        self.assertIs(ae.AEDeterminePermissionToAutomateTarget.call_args.args[-1], False)
        ae.AEDisposeDesc.assert_called_once()

    def test_native_default_sample_is_allowlisted_without_content(self):
        results = []
        front = SimpleNamespace(bundleIdentifier=lambda: "com.example.App", localizedName=lambda: "Example",
                                processIdentifier=lambda: os.getpid())
        workspace = SimpleNamespace(frontmostApplication=lambda: front)
        appkit = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace))
        ax = Mock()
        ax.kAXTrustedCheckOptionPrompt = "prompt"
        ax.AXIsProcessTrustedWithOptions.return_value = False
        readings = {"dOut": 7, "vmvc": .5, "mute": 0}
        with patch.dict(sys.modules, {"AppKit": appkit, "ApplicationServices": ax}), \
                patch.object(context, "_audio_property", side_effect=lambda _device, key, *_: readings[key]):
            worker = threading.Thread(target=lambda: results.append(context.DesktopContextAdapter().snapshot()))
            worker.start()
            waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        result = results[0]
        self.assertEqual(set(result), {"app", "audio", "media", "presentation"})
        self.assertIsNone(result["media"])
        self.assertIsNone(result["presentation"])
        self.assertIsNotNone(result["app"])
        self.assertEqual(result["audio"], {"volume": 0.5, "muted": False})
        self.assertEqual(set(result["app"]), {"id", "name"})


class BundlePermissionTests(unittest.TestCase):
    def test_bundle_declares_automation_permission_and_includes_adapter(self):
        directory = Path(__file__).resolve().parents[1]
        setup = (directory / "setup.py").read_text()
        self.assertIn('"desktop_context_mac"', setup)
        self.assertIn('"NSAppleEventsUsageDescription"', setup)
        entitlements = plistlib.loads((directory / "entitlements.plist").read_bytes())
        self.assertIs(entitlements.get("com.apple.security.automation.apple-events"), True)


if __name__ == "__main__":
    unittest.main()
