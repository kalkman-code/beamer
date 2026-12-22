"""Native features share one Objective-C class registry in the running app."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock


class StartupImportsTests(unittest.TestCase):
    def test_hidden_startup_prohibits_activation_before_entering_rumps(self):
        import kvm_bridge_app as app
        from core import node_receiver_runtime

        for flags, prohibited in (([], False), (["--hidden"], True),
                                  (["--response-diagnostics"], True)):
            with self.subTest(flags=flags):
                native = mock.Mock()
                policy = [app.AppKit.NSApplicationActivationPolicyRegular]
                native.setActivationPolicy_.side_effect = lambda value: policy.__setitem__(0, value)
                tray = mock.Mock()
                observed = []
                tray.run.side_effect = lambda: observed.append(policy[0])
                store = mock.Mock(path=Path(os.environ["HOME"]) / "synthetic-startup.json")
                store.load.return_value.language = "en"
                with mock.patch.object(node_receiver_runtime, "startup_role", return_value={"role": "full"}), \
                        mock.patch.object(app, "acquire_instance_lock", return_value=mock.Mock()), \
                        mock.patch.object(app.AppKit, "NSApplication", mock.Mock()), \
                        mock.patch.object(app.AppKit, "NSApp", native), \
                        mock.patch.object(app.theme, "init_fonts"), \
                        mock.patch.object(app, "configure_logging", return_value=mock.Mock()), \
                        mock.patch.object(app.crash_log, "install"), \
                        mock.patch.object(app, "SettingsStore", return_value=store), \
                        mock.patch.object(app.node_runtime, "dispatch", return_value=False), \
                        mock.patch.object(app, "install"), \
                        mock.patch.object(app.bridge, "links_from_store", return_value=(None, None)), \
                        mock.patch.object(app, "WakingController", return_value=mock.Mock()), \
                        mock.patch.object(app.feature_flags, "BEAM_ENABLED", False), \
                        mock.patch.object(app, "TrayApp", return_value=tray), \
                        mock.patch.object(app, "LaunchIndicator"), \
                        mock.patch.object(app.shell_send_mac, "register_service_in_background"), \
                        mock.patch.object(app, "InstanceSignalServer", return_value=mock.Mock()), \
                        mock.patch.object(app.threading, "Thread", return_value=mock.Mock()), \
                        mock.patch.object(app, "stay_awake"):
                    app.main([*flags, "--config", str(store.path)])
                expected = (app.AppKit.NSApplicationActivationPolicyProhibited if prohibited
                            else app.AppKit.NSApplicationActivationPolicyRegular)
                self.assertEqual(observed, [expected])

    def test_node_and_screen_view_load_together_in_either_order(self):
        root = Path(__file__).resolve().parents[2]
        for modules in (("node_window", "screen_view_feature"),
                        ("screen_view_feature", "node_window")):
            with self.subTest(modules=modules):
                result = subprocess.run(
                    [sys.executable, "-c", "; ".join(f"import {name}" for name in modules)],
                    cwd=root, env={**os.environ, "PYTHONPATH": os.pathsep.join(
                        (str(root / "mac_app"), str(root)))},
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
