"""Exercise native imports with fake OS objects to avoid app launches and input."""

import threading
import queue
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import beam_native_mac as native
import bridge
from core.beam_native import NativeAdapter
from core.beam_gestures import CaptureContext, CaptureResult, GateEvent
from core.return_edge import Rect
from core.tests import waiting


class MacNativeTests(unittest.TestCase):
    def test_recognition_worker_keeps_the_queued_release_epoch(self):
        controller = bridge.KVMController.__new__(bridge.KVMController)
        controller.stop_event = threading.Event()
        context = CaptureContext('source', 'target', 3, 8, (50, 60))
        captured = CaptureResult(GateEvent.RECOGNISED, 'circle', context)
        controller.beam_capture = SimpleNamespace(context=None, finish=lambda **_: captured)
        controller._beam_results = queue.Queue()
        controller._beam_results.put(('finish', 10.0, 7))
        results = []
        def report(result):
            results.append(result); controller.stop_event.set()
        controller._report_beam_capture_result = report
        worker = threading.Thread(target=controller._beam_results_worker, daemon=True)
        self.addCleanup(controller.stop_event.set)
        self.addCleanup(worker.join, 1.0)
        worker.start()
        waiting.ended(worker)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results[0].intervention_epoch, 7)
        self.assertEqual(results[0].context.anchor, (50, 60))

    def backend(self):
        runtime = SimpleNamespace(hardware_held=lambda: {('key', 'cmd')})
        controller = SimpleNamespace(beam_endpoint=SimpleNamespace(runtime=runtime),
                                     local_actions_backend=SimpleNamespace(suspended=False))
        return native.Backend(controller, lambda _: None)

    def test_session_rejects_lock_secure_input_and_permission_loss(self):
        backend = self.backend()
        session = {'kCGSSessionOnConsoleKey': True, 'kCGSessionLoginDoneKey': True}
        carbon = MagicMock(); carbon.IsSecureEventInputEnabled.return_value = False
        with patch.object(native.Quartz, 'CGSessionCopyCurrentDictionary', return_value=session), \
             patch.object(native.ctypes, 'CDLL', return_value=carbon), \
             patch.object(native.macos_compat, 'post_event_access', return_value=True), \
             patch.object(native.Quartz, 'CGPreflightListenEventAccess', return_value=True):
            self.assertTrue(backend.session_ready())
            session['CGSSessionScreenIsLocked'] = True
            self.assertFalse(backend.session_ready())
            session.pop('CGSSessionScreenIsLocked')
            carbon.IsSecureEventInputEnabled.return_value = True
            self.assertFalse(backend.session_ready())
            carbon.IsSecureEventInputEnabled.return_value = False
            session.pop('kCGSSessionOnConsoleKey')
            self.assertFalse(backend.session_ready())

    def test_exact_bundle_identity_mismatch_is_unavailable(self):
        workspace = MagicMock(); workspace.URLForApplicationWithBundleIdentifier_.return_value = 'application-url'
        bundle = MagicMock(); bundle.bundleIdentifier.return_value = 'com.example.Other'
        appkit = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace),
                                NSBundle=SimpleNamespace(bundleWithURL_=lambda _: bundle))
        with patch.object(native, 'AppKit', appkit):
            self.assertIsNone(self.backend().resolve_app('com.example.Editor'))

    def test_open_pins_validated_handler_and_disables_prompts_and_substitution(self):
        backend = self.backend(); backend.cancel_event = threading.Event(); backend.before_effect = lambda: None
        workspace, bundle, configuration = MagicMock(), MagicMock(), MagicMock()
        workspace.URLForApplicationToOpenURL_.return_value = 'handler-url'
        bundle.bundleIdentifier.return_value = 'com.example.Reader'
        def open_urls(urls, handler, options, complete): complete(object(), None)
        workspace.openURLs_withApplicationAtURL_configuration_completionHandler_.side_effect = open_urls
        appkit = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace),
            NSBundle=SimpleNamespace(bundleWithURL_=lambda _: bundle),
            NSWorkspaceOpenConfiguration=SimpleNamespace(configuration=lambda: configuration))
        with patch.object(native, 'AppKit', appkit), \
             patch.object(backend, 'resolve_app', return_value='com.example.Reader'), \
             patch.object(native.AppHelper, 'callAfter', side_effect=lambda operation: operation()):
            backend._open('document-url')
        arguments = workspace.openURLs_withApplicationAtURL_configuration_completionHandler_.call_args.args
        self.assertEqual(arguments[:3], (['document-url'], 'handler-url', configuration))
        configuration.setPromptsUserIfNeeded_.assert_called_once_with(False)
        configuration.setAllowsRunningApplicationSubstitution_.assert_called_once_with(False)

    def test_physical_takeover_disowns_bookkeeping_without_releasing_the_key(self):
        backend = self.backend()
        with patch.object(native.injector, '_mods_down', {'cmd'}), \
             patch.object(native.injector, '_held_codes', {}), \
             patch.object(native.injector, '_buttons_down', set()), \
             patch.object(native.injector, 'inject_key') as inject, \
             patch.object(backend, 'displays', return_value={'screen': Rect(0, 0, 100, 100)}), \
             patch.object(backend, 'pointer', return_value=(10, 10)):
            adapter = NativeAdapter(backend, {}, 'owner')
            adapter.owned.append(('key', 'cmd'))
            adapter.release_owned_inputs()
            inject.assert_not_called()
            self.assertEqual(native.injector._mods_down, set())

    def test_local_volume_uses_native_resource_value_not_posix_statvfs_flags(self):
        values = {'local-volume': True}
        url = SimpleNamespace(resourceValuesForKeys_error_=lambda keys, error: (values, None))
        appkit = SimpleNamespace(NSURL=SimpleNamespace(fileURLWithPath_=lambda path: url),
                                NSURLVolumeIsLocalKey='local-volume')
        with patch.object(native, 'AppKit', appkit), \
             patch.object(native.os, 'statvfs', return_value=SimpleNamespace(f_flag=0)):
            self.assertTrue(self.backend().local_file('/local/document.txt'))
            values['local-volume'] = False
            self.assertFalse(self.backend().local_file('/local/document.txt'))
            values.clear()
            self.assertFalse(self.backend().local_file('/local/document.txt'))


if __name__ == '__main__': unittest.main()
