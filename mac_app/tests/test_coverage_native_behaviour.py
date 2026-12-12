import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import beam_native_mac as native
import presentation_laser_overlay as presentation_laser
from core.beam_runner import RunAbort, StepFailure
from tests import test_beam_native_mac as fixtures


class NativeBackendBehaviourTests(unittest.TestCase):
    backend = fixtures.MacNativeTests.backend

    def test_owned_input_tracking_forgets_only_the_released_input(self):
        backend = self.backend()
        with patch.object(native.injector, '_mods_down', {'cmd', 'shift'}), \
             patch.object(native.injector, '_held_codes', {'z': 6}), \
             patch.object(native.injector, '_buttons_down', {'left', 'right'}):
            self.assertEqual(backend.injected_inputs(), {
                ('key', 'cmd'), ('key', 'shift'), ('key', 'z'),
                ('button', 'left'), ('button', 'right')})
            backend.forget_owned('key', 'cmd')
            backend.forget_owned('key', 'z')
            backend.forget_owned('button', 'left')
            self.assertEqual(backend.injected_inputs(), {('key', 'shift'), ('button', 'right')})
            self.assertTrue(backend.physically_held('key', 'cmd'))
            self.assertFalse(backend.physically_held('key', 'shift'))
            backend.controller.beam_endpoint = None
            self.assertFalse(backend.physically_held('key', 'cmd'))

    def test_physical_snapshot_preserves_layout_keys_and_extra_mouse_buttons(self):
        backend = self.backend()
        with patch.object(native.injector, '_held_codes', {'layout-letter': 6}), \
             patch.object(native.Quartz, 'CGEventSourceKeyState', side_effect=lambda _state, code: code in (6, 127)), \
             patch.object(native.Quartz, 'CGEventSourceButtonState', side_effect=lambda _state, button: button in (0, 4)):
            self.assertEqual(backend.physical_inputs(), {
                ('key', 'layout-letter'), ('key', 'code_127'), ('button', 'left'), ('button', 'forward')})

    def test_key_support_uses_the_current_layout_for_printable_characters(self):
        with patch.object(native.keyboard_layout, 'code_for', side_effect=lambda key: 6 if key == 'ø' else None):
            backend = self.backend()
            self.assertTrue(backend.supports_key('cmd'))
            self.assertTrue(backend.supports_key('Ø'))
            self.assertFalse(backend.supports_key('∑'))
            self.assertFalse(backend.supports_key('invented_key'))

    def test_pointer_creation_failure_never_posts_and_success_posts_the_created_event(self):
        backend = self.backend()
        with patch.object(native.Quartz, 'CGEventCreateMouseEvent', return_value=None), \
             patch.object(native.injector, '_post') as post:
            with self.assertRaises(StepFailure):
                backend.move(20, 30)
            post.assert_not_called()
        event = object()
        with patch.object(native.Quartz, 'CGEventCreateMouseEvent', return_value=event), \
             patch.object(native.injector, '_post') as post:
            backend.move(20, 30)
            post.assert_called_once_with(event)

    def test_open_requires_a_handler_and_a_validated_handler_identity(self):
        backend = self.backend()
        workspace, bundle = MagicMock(), MagicMock()
        appkit = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace),
                                 NSBundle=SimpleNamespace(bundleWithURL_=lambda _: bundle))
        with patch.object(native, 'AppKit', appkit):
            workspace.URLForApplicationToOpenURL_.return_value = None
            with self.assertRaises(StepFailure):
                backend._open('document-url')
            workspace.URLForApplicationToOpenURL_.return_value = 'handler-url'
            bundle.bundleIdentifier.return_value = None
            with self.assertRaises(RunAbort):
                backend._open('document-url')
            bundle.bundleIdentifier.return_value = 'com.example.Reader'
            with patch.object(backend, 'resolve_app', return_value=None):
                with self.assertRaises(RunAbort):
                    backend._open('document-url')
            workspace.openURLs_withApplicationAtURL_configuration_completionHandler_.assert_not_called()

    def test_open_app_completes_only_after_the_main_thread_effect_check(self):
        backend = self.backend()
        backend.cancel_event = threading.Event()
        backend.before_effect = MagicMock()
        workspace, configuration = MagicMock(), MagicMock()
        workspace.URLForApplicationWithBundleIdentifier_.return_value = 'application-url'
        workspace.openApplicationAtURL_configuration_completionHandler_.side_effect = (
            lambda url, options, complete: complete(object(), None))
        appkit = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace),
            NSWorkspaceOpenConfiguration=SimpleNamespace(configuration=lambda: configuration))
        with patch.object(native, 'AppKit', appkit), \
             patch.object(native.AppHelper, 'callAfter', side_effect=lambda operation: operation()):
            backend.open_app('com.example.Editor')
            backend.before_effect.assert_called_once_with()
            configuration.setPromptsUserIfNeeded_.assert_called_once_with(False)
            configuration.setAllowsRunningApplicationSubstitution_.assert_called_once_with(False)
            workspace.URLForApplicationWithBundleIdentifier_.return_value = None
            with self.assertRaises(StepFailure):
                backend.open_app('com.example.Missing')
            self.assertEqual(workspace.openApplicationAtURL_configuration_completionHandler_.call_count, 1)

    def test_beamer_action_is_cancelled_before_it_can_change_state(self):
        backend = self.backend()
        backend.cancel_event = threading.Event()
        backend.before_effect = MagicMock(side_effect=RunAbort('cancelled'))
        backend.beamer_action = MagicMock()
        with patch.object(native.AppHelper, 'callAfter', side_effect=lambda operation: operation()):
            with self.assertRaises(RunAbort):
                backend.beamer('home')
        backend.beamer_action.assert_not_called()

    def test_workspace_subscriptions_forward_changes_and_remove_their_exact_observers(self):
        backend = self.backend()
        centre = MagicMock()
        callbacks = []
        def observe(name, _object, _queue, callback):
            callbacks.append(callback)
            return name
        centre.addObserverForName_object_queue_usingBlock_.side_effect = observe
        workspace = SimpleNamespace(notificationCenter=lambda: centre)
        changed = MagicMock()
        appkit = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace),
            NSWorkspaceDidActivateApplicationNotification='activated',
            NSWorkspaceSessionDidResignActiveNotification='resigned',
            NSWorkspaceSessionDidBecomeActiveNotification='active')
        with patch.object(native, 'AppKit', appkit):
            remove = backend.subscribe(changed)
        for callback in callbacks:
            callback(None)
        self.assertEqual(changed.call_count, 3)
        remove()
        self.assertEqual([call.args[0] for call in centre.removeObserver_.call_args_list],
                         ['activated', 'resigned', 'active'])


class LaserOverlayLifecycleTests(unittest.TestCase):
    def test_laser_reuses_nonactivating_panel_and_tracks_the_pointer_centre(self):
        panel = MagicMock()
        panel.isVisible.return_value = False
        with patch.object(presentation_laser, 'LaserPanel') as panel_class:
            panel_class.alloc.return_value.initWithContentRect_styleMask_backing_defer_.return_value = panel
            laser = presentation_laser.LaserOverlay()
            laser.show_at((100, 200))
            panel.setFrameOrigin_.assert_called_with((90, 190))
            panel.setIgnoresMouseEvents_.assert_called_once_with(True)
            panel.orderFrontRegardless.assert_called_once_with()
            panel.isVisible.return_value = True
            laser.show_at((120, 250))
            panel.setFrameOrigin_.assert_called_with((110, 240))
            panel_class.alloc.assert_called_once_with()
            panel.orderFrontRegardless.assert_called_once_with()
            laser.hide()
            panel.orderOut_.assert_called_once_with(None)
            panel.close.assert_not_called()
            laser.close()
            panel.close.assert_called_once_with()
            self.assertIsNone(laser.panel)
            laser.close()
            laser.hide()
            panel.close.assert_called_once_with()
