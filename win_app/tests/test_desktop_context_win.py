import sys
import threading
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parents[2]))

from core.tests import waiting
import desktop_context_win as context


class DesktopContextTest(unittest.TestCase):
    def adapter(self):
        adapter = context.DesktopContextAdapter()
        adapter._foreground = mock.Mock(return_value={"id": "editor.exe", "name": "editor"})
        adapter._audio = mock.Mock(return_value={"volume": 0.4, "muted": False})
        adapter._media = mock.Mock(return_value={"app_id": "player.exe", "title": "Track", "artist": "Artist", "state": "playing"})
        adapter._presentation = mock.Mock(return_value={"app_id": "powerpnt.exe", "slide": 2, "total": 5})
        return adapter

    def test_default_does_not_read_title_media_presentation_or_notes(self):
        adapter = self.adapter()
        result = adapter.snapshot()
        self.assertEqual(result, {"app": {"id": "editor.exe", "name": "editor"}, "audio": {"volume": 0.4, "muted": False}, "media": None, "presentation": None})
        adapter._foreground.assert_called_once_with(False)
        adapter._media.assert_not_called()
        adapter._presentation.assert_not_called()

    def test_only_literal_true_enables_sensitive_reads(self):
        adapter = self.adapter()
        adapter.snapshot(include_window_title=1, include_media="yes", include_presentation=[True], include_notes=True)
        adapter._foreground.assert_called_once_with(False)
        adapter._media.assert_not_called()
        adapter._presentation.assert_not_called()

    def test_notes_require_presentation_and_explicit_permission(self):
        adapter = self.adapter()
        adapter.snapshot(include_presentation=True)
        adapter._presentation.assert_called_once_with(False)
        adapter._presentation.reset_mock()
        adapter.snapshot(include_presentation=True, include_notes=True)
        adapter._presentation.assert_called_once_with(True)

    def test_opt_in_reads_requested_sections(self):
        adapter = self.adapter()
        result = adapter.snapshot(include_window_title=True, include_media=True, include_presentation=True)
        adapter._foreground.assert_called_once_with(True)
        self.assertEqual(result["media"]["state"], "playing")
        self.assertEqual(result["presentation"]["slide"], 2)

    def test_failure_is_section_local_and_silent(self):
        adapter = self.adapter()
        adapter._audio.side_effect = RuntimeError("private error detail")
        with mock.patch("logging.Logger._log") as log:
            result = adapter.snapshot(include_media=True)
        self.assertIsNone(result["audio"])
        self.assertEqual(result["media"]["title"], "Track")
        self.assertEqual(result["app"]["id"], "editor.exe")
        log.assert_not_called()

    def test_hung_reads_share_a_deadline_and_do_not_accumulate_or_reuse_data(self):
        adapter = self.adapter()
        entered = threading.Event()
        release = threading.Event()

        def hung(_include_title):
            entered.set()
            release.wait()
            return {"id": "old.exe", "name": "old", "window_title": "private"}

        adapter._foreground.side_effect = hung
        asked, futures, ticks = [], [], []

        class Read(Future):
            def __init__(self):
                super().__init__()
                futures.append(self)

            def result(self, timeout=None):
                asked.append(timeout)
                if self is futures[0] and not release.is_set():
                    waiting.happened(entered)
                    raise TimeoutError
                return super().result(waiting.HANG_SECONDS)

        def monotonic():
            ticks.append(None)
            return 1000.0 + 0.01 * len(ticks)

        with mock.patch.object(context, "Future", Read), mock.patch.object(context, "time", NS(monotonic=monotonic)):
            try:
                first = adapter.snapshot(include_window_title=True)
                self.assertTrue(entered.is_set())
                self.assertIsNone(first["app"])
                self.assertEqual(first["audio"]["volume"], 0.4)
                self.assertEqual(len(asked), 2)
                self.assertLess(context._READ_SECONDS, 0.8)
                self.assertGreater(context._READ_SECONDS, asked[0])
                self.assertGreater(asked[0], asked[1], "each read was given a deadline of its own")
                self.assertIsNone(adapter.snapshot()["app"])
                self.assertEqual(adapter._foreground.call_count, 1)
            finally:
                release.set()
            waiting.ended(adapter._threads["app"])
            adapter._foreground.side_effect = None
            self.assertNotIn("window_title", adapter.snapshot()["app"])


class NativeForegroundTest(unittest.TestCase):
    def libraries(self):
        def query(_handle, _flags, output, size):
            output.value = r"C:\Users\private\Editor.EXE"
            return 1

        user = NS(GetForegroundWindow=mock.Mock(return_value=42),
                  GetWindowThreadProcessId=lambda _window, pid: setattr(pid._obj, "value", 27),
                  GetWindowTextW=mock.Mock(side_effect=lambda _window, output, _length: setattr(output, "value", "Private document") or 16))
        kernel = NS(OpenProcess=mock.Mock(return_value=99), QueryFullProcessImageNameW=mock.Mock(side_effect=query), CloseHandle=mock.Mock())
        return user, kernel

    def test_process_path_is_reduced_to_stable_basename(self):
        user, kernel = self.libraries()
        with mock.patch.object(context, "_win32", return_value=(user, kernel)):
            self.assertEqual(context._read_foreground(False), {"id": "editor.exe", "name": "Editor"})
        user.GetWindowTextW.assert_not_called()
        kernel.CloseHandle.assert_called_once_with(99)

    def test_window_title_is_read_only_on_request(self):
        user, kernel = self.libraries()
        with mock.patch.object(context, "_win32", return_value=(user, kernel)):
            self.assertEqual(context._read_foreground(True)["window_title"], "Private document")

    def test_no_foreground_and_denied_process_are_unavailable(self):
        user, kernel = self.libraries()
        user.GetForegroundWindow.return_value = 0
        with mock.patch.object(context, "_win32", return_value=(user, kernel)):
            self.assertIsNone(context._read_foreground(False))
            user.GetForegroundWindow.return_value = 42
            kernel.OpenProcess.return_value = 0
            self.assertIsNone(context._read_foreground(False))

    def test_failed_process_query_closes_handle(self):
        user, kernel = self.libraries()
        kernel.QueryFullProcessImageNameW.side_effect = None
        kernel.QueryFullProcessImageNameW.return_value = 0
        with mock.patch.object(context, "_win32", return_value=(user, kernel)):
            self.assertIsNone(context._read_foreground(False))
        kernel.CloseHandle.assert_called_once_with(99)


class NativeAudioTest(unittest.TestCase):
    def test_audio_is_native_normalised_default_endpoint(self):
        volume = NS(GetMasterVolumeLevelScalar=mock.Mock(return_value=0.43), GetMute=mock.Mock(return_value=1))
        utilities = NS(GetSpeakers=mock.Mock(return_value=NS(EndpointVolume=volume)))
        with mock.patch.dict(sys.modules, {"pycaw.pycaw": NS(AudioUtilities=utilities)}):
            self.assertEqual(context._read_audio(), {"volume": 0.43, "muted": True})

    def test_nonfinite_or_out_of_range_volume_is_unavailable(self):
        for value in (float("nan"), float("inf"), -0.1, 1.1):
            endpoint = NS(GetMasterVolumeLevelScalar=lambda: value, GetMute=lambda: 0)
            with mock.patch.dict(sys.modules, {"pycaw.pycaw": NS(AudioUtilities=NS(GetSpeakers=lambda: NS(EndpointVolume=endpoint)))}):
                self.assertIsNone(context._read_audio())


class PowerPointTest(unittest.TestCase):
    def application(self, notes="Speaker notes"):
        body = NS(PlaceholderFormat=NS(Type=2), HasTextFrame=-1, TextFrame=NS(TextRange=NS(Text=notes)))
        page = NS(Shapes=NS(Placeholders=NS(Count=1, Item=lambda _index: body)))
        slide = NS(SlideIndex=3, HasNotesPage=-1, NotesPage=page)
        presentation = NS(Slides=NS(Count=8))
        window = NS(View=NS(Slide=slide), Presentation=presentation)
        return NS(SlideShowWindows=NS(Count=1, Item=lambda _index: window)), slide

    def test_slideshow_reads_current_slide_and_total(self):
        app, slide = self.application()
        self.assertEqual(context._powerpoint_context(app, False), {"app_id": "powerpnt.exe", "slide": 3, "total": 8})

    def test_notes_page_is_never_accessed_without_permission(self):
        app, slide = self.application()
        del slide.NotesPage
        del slide.HasNotesPage
        self.assertEqual(context._powerpoint_context(app, False)["slide"], 3)

    def test_notes_only_read_body_placeholder_and_are_bounded(self):
        app, slide = self.application("x" * 10000)
        self.assertEqual(len(context._powerpoint_context(app, True)["notes"]), 4096)

    def test_notes_failure_does_not_remove_slide_context(self):
        app, slide = self.application()
        del slide.NotesPage
        self.assertEqual(context._powerpoint_context(app, True), {"app_id": "powerpnt.exe", "slide": 3, "total": 8})

    def test_no_notes_page_is_not_created(self):
        app, slide = self.application()
        slide.HasNotesPage = 0
        del slide.NotesPage
        self.assertNotIn("notes", context._powerpoint_context(app, True))

    def test_editing_view_and_invalid_slide_are_unavailable(self):
        app, slide = self.application()
        app.SlideShowWindows.Count = 0
        self.assertIsNone(context._powerpoint_context(app, False))
        app.SlideShowWindows.Count = 1
        slide.SlideIndex = 9
        self.assertIsNone(context._powerpoint_context(app, False))

    def test_powerpoint_attaches_to_existing_instance_only(self):
        app, _slide = self.application()
        client = NS(GetActiveObject=mock.Mock(return_value=app), CreateObject=mock.Mock())
        with mock.patch.dict(sys.modules, {"comtypes.client": client}):
            self.assertEqual(context._read_presentation(False)["slide"], 3)
        client.GetActiveObject.assert_called_once_with("PowerPoint.Application", dynamic=True)
        client.CreateObject.assert_not_called()


class MediaTest(unittest.IsolatedAsyncioTestCase):
    async def test_gsmtc_uses_only_current_session_and_read_methods(self):
        async def properties():
            return NS(title="Track", artist="Artist")

        session = NS(source_app_user_model_id="player.exe", try_get_media_properties_async=properties,
                     get_playback_info=lambda: NS(playback_status=4))
        manager = NS(get_current_session=lambda: session)
        self.assertEqual(await context._media_context(manager), {"app_id": "player.exe", "title": "Track", "artist": "Artist", "state": "playing"})

    async def test_media_states_and_bounded_text(self):
        async def properties():
            return NS(title="x" * 10000, artist=None)

        for native, expected in ((5, "paused"), (3, "stopped"), (0, "stopped")):
            session = NS(source_app_user_model_id="player.exe", try_get_media_properties_async=properties,
                         get_playback_info=lambda: NS(playback_status=native))
            result = await context._media_context(NS(get_current_session=lambda: session))
            self.assertEqual(result["state"], expected)
            self.assertEqual(len(result["title"]), 512)
            self.assertEqual(result["artist"], "")

    async def test_no_current_media_session_is_unavailable(self):
        self.assertIsNone(await context._media_context(NS(get_current_session=lambda: None)))


if __name__ == "__main__":
    unittest.main()
