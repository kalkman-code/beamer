"""Unit tests for the macOS permission state machine, TCC reset, and fresh-process probe.

Every TCC, preflight, and subprocess call is mocked; nothing touches the host system.
"""

from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import mac_permissions
import macos_compat
from core import first_setup
from core.audio_macos import MacAudioAdapter


class PermissionStateMachineTests(unittest.TestCase):
    def test_all_five_states_across_every_service(self):
        for key in (
            "accessibility",
            "post_event",
            "input_monitoring",
            "system_audio",
            "screen_recording",
            "microphone",
        ):
            with self.subTest(service=key):
                self.assertEqual(
                    mac_permissions.classify_permission_state(key, "not_determined"),
                    mac_permissions.NOT_DETERMINED,
                )
                self.assertEqual(
                    mac_permissions.classify_permission_state(key, False),
                    mac_permissions.NOT_DETERMINED,
                )
                self.assertEqual(
                    mac_permissions.classify_permission_state(key, "denied", fresh_process_granted=False),
                    mac_permissions.DENIED,
                )
                self.assertEqual(
                    mac_permissions.classify_permission_state(
                        key, "not_determined", fresh_process_granted=False, previously_asked=True
                    ),
                    mac_permissions.STALE,
                )
                self.assertEqual(
                    mac_permissions.classify_permission_state(
                        key, "denied", fresh_process_granted=False, previously_granted=True
                    ),
                    mac_permissions.STALE,
                )
                self.assertEqual(
                    mac_permissions.classify_permission_state(
                        key, "denied", fresh_process_granted=True, previously_granted=True
                    ),
                    mac_permissions.GRANTED_NEEDS_RELAUNCH,
                )
                self.assertEqual(
                    mac_permissions.classify_permission_state(
                        key, False, fresh_process_granted=True, previously_asked=True
                    ),
                    mac_permissions.GRANTED_NEEDS_RELAUNCH,
                )
                self.assertEqual(
                    mac_permissions.classify_permission_state(key, True),
                    mac_permissions.GRANTED,
                )
                self.assertEqual(
                    mac_permissions.classify_permission_state(key, "ready"),
                    mac_permissions.GRANTED,
                )

    def test_unknown_service_rejected(self):
        with self.assertRaises(ValueError):
            mac_permissions.classify_permission_state("camera", "not_determined")

    def test_primary_action_plan_for_every_state(self):
        self.assertEqual(
            mac_permissions.primary_action_for_state(mac_permissions.NOT_DETERMINED).kind,
            "request",
        )
        self.assertEqual(
            mac_permissions.primary_action_for_state(mac_permissions.DENIED).kind,
            "confirm_reset",
        )
        self.assertEqual(
            mac_permissions.primary_action_for_state(mac_permissions.STALE).kind,
            "confirm_reset",
        )
        self.assertEqual(
            mac_permissions.primary_action_for_state(mac_permissions.GRANTED_NEEDS_RELAUNCH).kind,
            "relaunch",
        )
        self.assertEqual(
            mac_permissions.primary_action_for_state(mac_permissions.GRANTED).kind,
            "none",
        )
        with self.assertRaises(ValueError):
            mac_permissions.primary_action_for_state("bogus")

    def test_needs_fresh_probe_rules(self):
        self.assertFalse(mac_permissions.needs_fresh_probe("input_monitoring", True))
        self.assertFalse(mac_permissions.needs_fresh_probe("system_audio", "ready"))
        self.assertTrue(mac_permissions.needs_fresh_probe("input_monitoring", False))
        self.assertTrue(mac_permissions.needs_fresh_probe("screen_recording", False))
        self.assertTrue(mac_permissions.needs_fresh_probe("system_audio", "denied"))
        self.assertFalse(mac_permissions.needs_fresh_probe("accessibility", False))
        self.assertTrue(
            mac_permissions.needs_fresh_probe("accessibility", False, previously_asked=True)
        )
        self.assertTrue(mac_permissions.needs_fresh_probe("microphone", "denied"))

    def test_combined_accessibility_state_requires_both_grants(self):
        self.assertEqual(
            mac_permissions.combined_accessibility_state(
                mac_permissions.GRANTED, mac_permissions.GRANTED
            ),
            ("accessibility", mac_permissions.GRANTED),
        )
        self.assertEqual(
            mac_permissions.combined_accessibility_state(
                mac_permissions.GRANTED, mac_permissions.NOT_DETERMINED
            ),
            ("post_event", mac_permissions.NOT_DETERMINED),
        )
        self.assertEqual(
            mac_permissions.combined_accessibility_state(
                mac_permissions.GRANTED, mac_permissions.DENIED
            ),
            ("post_event", mac_permissions.DENIED),
        )
        self.assertEqual(
            mac_permissions.combined_accessibility_state(
                mac_permissions.GRANTED, mac_permissions.GRANTED_NEEDS_RELAUNCH
            ),
            ("post_event", mac_permissions.GRANTED_NEEDS_RELAUNCH),
        )
        self.assertEqual(
            mac_permissions.combined_accessibility_state(
                mac_permissions.GRANTED_NEEDS_RELAUNCH, mac_permissions.NOT_DETERMINED
            ),
            ("post_event", mac_permissions.NOT_DETERMINED),
        )
        self.assertEqual(
            mac_permissions.combined_accessibility_state(
                mac_permissions.GRANTED_NEEDS_RELAUNCH, mac_permissions.GRANTED
            ),
            ("accessibility", mac_permissions.GRANTED_NEEDS_RELAUNCH),
        )
        self.assertEqual(
            mac_permissions.combined_accessibility_state(
                mac_permissions.NOT_DETERMINED, mac_permissions.GRANTED
            ),
            ("accessibility", mac_permissions.NOT_DETERMINED),
        )


class TccResetTests(unittest.TestCase):
    def test_reset_runs_single_service_for_beamer_bundle_only(self):
        expected = {
            "accessibility": "Accessibility",
            "post_event": "Accessibility",
            "input_monitoring": "ListenEvent",
            "system_audio": "AudioCapture",
            "screen_recording": "ScreenCapture",
            "microphone": "Microphone",
        }
        for key, service in expected.items():
            calls = []

            def fake_runner(cmd, **kwargs):
                calls.append((cmd, kwargs))
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            result = mac_permissions.reset_tcc_permission(key, runner=fake_runner)
            self.assertTrue(result.ok, key)
            self.assertEqual(result.service, service)
            self.assertEqual(result.bundle_id, "uk.co.kalkman.beamer")
            self.assertEqual(
                calls[0][0],
                ["/usr/bin/tccutil", "reset", service, "uk.co.kalkman.beamer"],
            )
            self.assertEqual(len(calls), 1)

    def test_reset_refuses_foreign_bundle_and_unknown_or_all_service(self):
        runner = mock.Mock(side_effect=AssertionError("runner must not be called"))
        with self.assertRaises(ValueError):
            mac_permissions.reset_tcc_permission("accessibility", bundle_id="com.apple.Terminal", runner=runner)
        with self.assertRaises(ValueError):
            mac_permissions.reset_tcc_permission("All", runner=runner)
        with self.assertRaises(ValueError):
            mac_permissions.reset_tcc_permission("unknown", runner=runner)
        runner.assert_not_called()

    def test_reset_handles_failure_and_oserror_cleanly(self):
        fail_runner = mock.Mock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="TCC error"))
        result = mac_permissions.reset_tcc_permission("input_monitoring", runner=fail_runner)
        self.assertFalse(result.ok)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "TCC error")

        err_runner = mock.Mock(side_effect=subprocess.TimeoutExpired(["/usr/bin/tccutil"], 5))
        result = mac_permissions.reset_tcc_permission("microphone", runner=err_runner)
        self.assertFalse(result.ok)
        self.assertEqual(result.returncode, -1)

    def test_reset_and_request_sequence_and_abort_on_failure(self):
        events = []

        def ok_runner(cmd, **_kwargs):
            events.append(("reset", cmd))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        result = mac_permissions.reset_and_request(
            "microphone",
            lambda: events.append(("request", "microphone")),
            reset_runner=ok_runner,
            on_before_request=lambda: events.append(("invalidate", "microphone")),
        )
        self.assertTrue(result.ok)
        self.assertEqual(
            events,
            [
                ("reset", ["/usr/bin/tccutil", "reset", "Microphone", "uk.co.kalkman.beamer"]),
                ("invalidate", "microphone"),
                ("request", "microphone"),
            ],
        )

        # On reset failure, neither invalidation nor requester runs.
        events.clear()
        bad_runner = mock.Mock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="denied"))
        result = mac_permissions.reset_and_request(
            "input_monitoring",
            lambda: events.append(("request", "input_monitoring")),
            reset_runner=bad_runner,
            on_before_request=lambda: events.append(("invalidate", "input_monitoring")),
        )
        self.assertFalse(result.ok)
        self.assertEqual(events, [])


class FreshProcessProbeTests(unittest.TestCase):
    def test_python_subprocess_probe_parses_granted_denied_and_error(self):
        seen = []

        def make_runner(returncode):
            def run(cmd, **kwargs):
                seen.append((cmd, kwargs))
                return SimpleNamespace(returncode=returncode, stdout="", stderr="")
            return run

        self.assertIs(
            mac_permissions.probe_permission_fresh(
                "input_monitoring", python_executable="/fake/python", runner=make_runner(0)
            ),
            True,
        )
        self.assertEqual(seen[-1][0][0], "/fake/python")
        self.assertEqual(seen[-1][0][1], "-c")
        self.assertIn("IOHIDCheckAccess", seen[-1][0][2])

        self.assertIs(
            mac_permissions.probe_permission_fresh(
                "screen_recording", python_executable="/fake/python", runner=make_runner(1)
            ),
            False,
        )
        self.assertIn("CGPreflightScreenCaptureAccess", seen[-1][0][2])

        self.assertIsNone(
            mac_permissions.probe_permission_fresh(
                "input_monitoring", python_executable="/fake/python", runner=make_runner(2)
            )
        )
        self.assertIsNone(
            mac_permissions.probe_permission_fresh(
                "input_monitoring",
                python_executable="/fake/python",
                runner=mock.Mock(side_effect=OSError("boom")),
            )
        )

    def test_audio_helper_probe_for_microphone_and_system_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "beamer-audio"
            helper.write_text("#!/bin/sh\n", encoding="utf-8")
            helper.chmod(0o755)
            commands = []

            def run_ready(cmd, **_kwargs):
                commands.append(cmd)
                return SimpleNamespace(returncode=0, stdout="ready\n", stderr="")

            def run_denied(cmd, **_kwargs):
                commands.append(cmd)
                return SimpleNamespace(returncode=0, stdout="denied\n", stderr="")

            self.assertIs(
                mac_permissions.probe_permission_fresh(
                    "microphone", audio_helper=str(helper), runner=run_ready
                ),
                True,
            )
            self.assertEqual(commands[-1], [str(helper), "mic-preflight"])

            self.assertIs(
                mac_permissions.probe_permission_fresh(
                    "system_audio", audio_helper=str(helper), runner=run_denied
                ),
                False,
            )
            self.assertEqual(commands[-1], [str(helper), "system-audio-preflight"])

            # Without an executable helper, microphone returns None and system_audio falls back to python probe.
            self.assertIsNone(
                mac_permissions.probe_permission_fresh("microphone", audio_helper="/no/such/helper")
            )


class SupportingHelpersTests(unittest.TestCase):
    def test_iohid_access_state_maps_granted_denied_not_determined(self):
        for raw, expected in ((0, "granted"), (1, "denied"), (2, "not_determined"), (99, "unavailable")):
            library = SimpleNamespace(IOHIDCheckAccess=mock.Mock(return_value=raw))
            with mock.patch.object(macos_compat.ctypes, "CDLL", return_value=library):
                self.assertEqual(macos_compat.iohid_access_state(1), expected)
                library.IOHIDCheckAccess.assert_called_once_with(1)
        with mock.patch.object(macos_compat.ctypes, "CDLL", side_effect=OSError("missing")):
            self.assertEqual(macos_compat.iohid_access_state(1), "unavailable")

    def test_setup_record_persists_granted_and_clear_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "setup.json"
            record = first_setup.SetupRecord(path)
            record.mark_asked("input_monitoring")
            record.mark_granted("input_monitoring")
            reloaded = first_setup.SetupRecord(path)
            self.assertIn("input_monitoring", reloaded.asked)
            self.assertIn("input_monitoring", reloaded.granted)
            reloaded.clear_asked("input_monitoring")
            after = first_setup.SetupRecord(path)
            self.assertNotIn("input_monitoring", after.asked)
            self.assertNotIn("input_monitoring", after.granted)

    def test_audio_adapter_invalidate_permission_cache(self):
        adapter = MacAudioAdapter(helper="/fake/beamer-audio", supported=True, mac_version=(15, 0))
        adapter._permission_checks["mic-preflight"] = (999999.0, "denied")
        adapter._permission_checks["system-audio-preflight"] = (999999.0, "denied")
        adapter.invalidate_permission_cache("microphone")
        self.assertNotIn("mic-preflight", adapter._permission_checks)
        self.assertIn("system-audio-preflight", adapter._permission_checks)
        adapter.invalidate_permission_cache("system_audio")
        self.assertNotIn("system-audio-preflight", adapter._permission_checks)


if __name__ == "__main__":
    unittest.main()
