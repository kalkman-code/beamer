import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import AppKit
import local_actions_ui
import shell_windows_mac
from core import return_edge, shell_targets, virtual_desktops


TARGET = dict(platform='mac', app='com.apple.Terminal', pid=42, started='123',
              window='opaque-window', session='synthetic-session', title='Work shell')


class ShellWindowTests(unittest.TestCase):
    def test_existing_menu_selects_saves_and_reopens_exact_window_without_focus(self):
        AppKit.NSApplication.sharedApplication()
        displays = {'screen': return_edge.Rect(0, 0, 1000, 1000)}
        backend = SimpleNamespace(state=lambda **_options: {'permission': True}, displays=lambda: displays,
                                  machine_zones=lambda _: [])
        controller = SimpleNamespace(cfg=SimpleNamespace(virtual_desktops=virtual_desktops.normalise(None)),
                                     local_actions=mock.Mock(), book=SimpleNamespace(peers=lambda: []),
                                     local_actions_backend=backend)
        window = SimpleNamespace(controller=controller, _changed=mock.Mock())
        with mock.patch.object(local_actions_ui.desktop_mac, 'stable_display_map', return_value=displays), \
                mock.patch.object(shell_windows_mac, 'windows', return_value=[TARGET]), \
                mock.patch.object(shell_windows_mac, 'activate') as activation:
            editor = local_actions_ui.Editor(window)
            editor.action.value = shell_targets.option(TARGET)
            editor.enabled.value = True
            editor.preview()
            editor.apply.view.accessibilityPerformPress()
            row = controller.cfg.virtual_desktops['actions'][0]
            self.assertEqual(row['action'], 'shell')
            self.assertEqual(row['shell'], TARGET)
            editor.load(controller.cfg.virtual_desktops)
            self.assertEqual(editor.action.value, shell_targets.option(TARGET))
            self.assertIn('No command runs', editor.preview_note.text)
            activation.assert_not_called()
            # Status refresh skips hidden controls, so show the ones holding the status first.
            for note in (editor.status.view, editor.action_status.view):
                view = note
                while view is not None:
                    view.setHidden_(False)
                    view = view.superview()
            with mock.patch.object(shell_windows_mac, 'windows', return_value=[]):
                editor.load(controller.cfg.virtual_desktops)
                self.assertIn('unavailable', editor.action.popup.titleOfSelectedItem())
                self.assertIn('unavailable', editor.status.text)

    def test_activation_requires_current_selected_identity_and_observed_exact_window(self):
        with mock.patch.object(shell_windows_mac, 'windows', return_value=[TARGET]), \
                mock.patch.object(shell_windows_mac, '_request', return_value=True) as request, \
                mock.patch.object(shell_windows_mac, 'observed', return_value=False):
            self.assertEqual(shell_windows_mac.activate(TARGET), 'queued')
            self.assertEqual(shell_windows_mac.activate({**TARGET, 'window': 'closed'}), 'failed_unknown')
            request.assert_called_once_with(TARGET)

    def test_native_adapter_keeps_exact_accessibility_window_and_rejects_closed_window(self):
        selected, other = object(), object()
        app = SimpleNamespace(bundleIdentifier=lambda: 'com.apple.Terminal', isTerminated=lambda: False,
                              launchDate=lambda: SimpleNamespace(timeIntervalSince1970=lambda: 123),
                              processIdentifier=lambda: 42, localizedName=lambda: 'Terminal',
                              activateWithOptions_=mock.Mock(return_value=True))
        workspace = SimpleNamespace(runningApplications=lambda: [app], frontmostApplication=lambda: app)
        current = [selected, other]
        def attribute(element, key):
            if key == 'AXWindows':
                return current
            if key == 'AXRole':
                return 'AXWindow'
            if key == 'AXTitle':
                return 'Same title'
            if key == 'AXFocusedWindow':
                return selected
            return False
        appkit = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace),
                                 NSApplicationActivateIgnoringOtherApps=0)
        with mock.patch.object(shell_windows_mac, 'AppKit', appkit), \
                mock.patch.object(shell_windows_mac.AX, 'AXIsProcessTrustedWithOptions', return_value=True), \
                mock.patch.object(shell_windows_mac.AX, 'AXUIElementCreateApplication', return_value=object()), \
                mock.patch.object(shell_windows_mac.AX, 'AXUIElementSetMessagingTimeout', return_value=0), \
                mock.patch.object(shell_windows_mac.AX, 'AXUIElementPerformAction', return_value=0) as raise_window, \
                mock.patch.object(shell_windows_mac, '_attribute', side_effect=attribute), \
                mock.patch.object(shell_windows_mac, 'CFEqual', side_effect=lambda a, b: a is b), \
                mock.patch.dict(shell_windows_mac._references, {}, clear=True):
            rows = shell_windows_mac.windows()
            self.assertNotEqual(rows[0]['window'], rows[1]['window'])
            self.assertEqual(shell_windows_mac.activate(rows[0]), 'observed')
            raise_window.assert_called_once_with(selected, 'AXRaise')
            current.remove(selected)
            self.assertEqual(shell_windows_mac.activate(rows[0]), 'failed_unknown')
            self.assertEqual(raise_window.call_count, 1)


if __name__ == '__main__':
    unittest.main()
