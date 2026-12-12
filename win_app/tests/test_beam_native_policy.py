"""Beam native ownership and launch policy through inert platform seams."""
from pathlib import Path, PurePosixPath
from types import SimpleNamespace as NS
import threading
import unittest
from unittest.mock import Mock, mock_open, patch

import beam_native_win as native
from core.beam_runner import RunAbort, StepFailure


class BeamNativePolicyTests(unittest.TestCase):
    def backend(self, cls=native.WindowsBackend):
        injector = NS(_state_lock=threading.RLock(), _lock=threading.RLock(),
                      _mods_down={"ctrl"}, _named_down={"tab": (9, 15, 0)},
                      _char_vk_down={"c": 67}, _buttons_down={"left"},
                      _state=NS(mods_down={"ctrl"}, chars_down={"c": (54, None)}, named_down={31}),
                      NAME_TO_CODE={"tab": 23}, KEYCODE_OFFSET=8)
        parts = NS(WAYLAND=False, desktop=NS(), injector=injector)
        app = NS(beam_endpoint=NS(runtime=NS(hardware_held=lambda: {("key", "shift")})))
        backend = cls(app, parts, Mock())
        backend.platform = "linux" if cls is native.X11Backend else "windows"
        backend.before_effect = Mock()
        return backend

    def test_owned_input_inventory_and_forget_match_each_backend(self):
        for cls in (native.WindowsBackend, native.X11Backend):
            backend = self.backend(cls)
            self.assertEqual(backend.injected_inputs(), {("key", "ctrl"), ("key", "tab"),
                                                        ("key", "c"), ("button", "left")})
            for kind, name in (("key", "ctrl"), ("key", "tab"), ("key", "c"), ("button", "left")):
                backend.forget_owned(kind, name)
            self.assertEqual(backend.injected_inputs(), set())
            self.assertTrue(backend.physically_held("key", "shift"))
            self.assertFalse(backend.physically_held("key", "ctrl"))

    def test_unreviewed_app_or_object_never_reaches_process_launch(self):
        backend = self.backend()
        with patch.object(backend, "resolve_app", return_value=None), \
                patch.object(native.subprocess, "Popen") as launch:
            with self.assertRaises(RunAbort):
                backend.open_app("unknown")
            with self.assertRaises(RunAbort):
                backend._launch_object("unknown", "/synthetic/file")
        launch.assert_not_called()
        backend.before_effect.assert_not_called()

    def test_launch_failure_is_fixed_message_without_private_path(self):
        backend = self.backend()
        with patch.object(backend, "resolve_app", return_value="/synthetic/app"), \
                patch.object(native.subprocess, "Popen", side_effect=OSError("private path")):
            for call in (lambda: backend.open_app("/synthetic/app"),
                         lambda: backend._launch_object("/synthetic/app", "/synthetic/file")):
                with self.assertRaises(StepFailure) as failed:
                    call()
                self.assertNotIn("private", str(failed.exception))

    def test_object_launch_uses_literal_arguments_and_checks_effect_gate(self):
        backend = self.backend()
        with patch.object(backend, "resolve_app", return_value="/synthetic/app"), \
                patch.object(native.subprocess, "Popen") as launch:
            backend._launch_object("/synthetic/app", "/synthetic/file; x")
        launch.assert_called_once_with(["/synthetic/app", "/synthetic/file; x"], shell=False, close_fds=True)
        backend.before_effect.assert_called_once()

    def test_beamer_callback_runs_through_bridge_and_propagates_effect_refusal(self):
        backend = self.backend()
        backend.app.bridge = NS(beam_call=NS(emit=lambda callback: callback()))
        backend.cancel_event = threading.Event()
        backend.beamer("pause")
        backend.beamer_action.assert_called_once_with("pause")
        backend.before_effect.side_effect = RunAbort("cancelled")
        with self.assertRaises(RunAbort):
            backend.beamer("resume")
        backend.beamer_action.assert_called_once()
        backend.cancel_event.set()

    def test_x11_session_observation_does_not_assume_unknown_is_unlocked(self):
        backend = self.backend(native.X11Backend)
        for observed, expected in ((True, False), (False, True), (None, None)):
            backend.parts.desktop.refresh_lock_state = lambda: observed
            self.assertIs(backend.session_ready(), expected)
        backend.parts.WAYLAND = True
        self.assertIsNone(backend.session_ready())

    def test_x11_mount_policy_uses_most_specific_local_mount(self):
        backend = self.backend(native.X11Backend)
        for filesystem, expected in (("ext4", True), ("nfs", False), ("cifs", False)):
            mounts = "1 0 0:1 / / rw - ext4 disk rw\n2 1 0:2 / /synthetic rw - " + filesystem + " disk rw\n"
            with patch.object(Path, "resolve", return_value=PurePosixPath("/synthetic/app")), \
                    patch("builtins.open", mock_open(read_data=mounts)):
                self.assertEqual(backend.local_file("/synthetic/app"), expected)

    def test_native_pointer_placement_rounds_and_has_no_fallback_input(self):
        backend = self.backend()
        backend.parts.desktop.user32 = NS(SetCursorPos=Mock(return_value=1))
        backend.move(12.7, -4.2)
        backend.parts.desktop.user32.SetCursorPos.assert_called_once_with(13, -4)
        backend = self.backend(native.X11Backend)
        backend.parts.injector.move_to = Mock()
        backend.move(12.7, -4.2)
        backend.parts.injector.move_to.assert_called_once_with(13, -4)
