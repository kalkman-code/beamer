"""Exercise the Mac test guard with an inert library, even if the guard is missing."""

import ctypes
from contextlib import nullcontext
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

if __package__:
    # The package must already have installed the guard, before test imports.
    automation_guard = sys.modules[__package__].automation_guard
else:
    import automation_guard

import desktop_context_mac as context
from core.tests import waiting


class FakeServices(ctypes.CDLL):
    def __init__(self):
        # No dlopen. CDLL attribute and indexed lookups both end at this fake.
        self.permission = Mock(return_value=0)
        self._FuncPtr = Mock(return_value=self.permission)
        self.AECreateDesc = Mock(return_value=0)
        self.AEDisposeDesc = Mock()


class AutomationGuardTests(unittest.TestCase):
    def setUp(self):
        automation_guard.assert_no_requests()
        self.services = FakeServices()
        self.enterContext(patch.object(context.ctypes, "CDLL", return_value=self.services))

    def assert_blocked(self, caller, count=1):
        self.services._FuncPtr.assert_not_called()
        self.services.permission.assert_not_called()
        with self.assertRaises(AssertionError) as caught:
            automation_guard.assert_no_requests()
        message = str(caught.exception)
        self.assertIn(f"Blocked {count} AEDeterminePermissionToAutomateTarget(ask=True)", message)
        self.assertIn(caller, message)
        self.assertNotIn("/", message)
        # Consume only the expected injections in this fake-library process.
        self.assertEqual(len(automation_guard._attempts), count)
        automation_guard._attempts.clear()

    def test_direct_native_check_cannot_ask(self):
        self.assertFalse(context._MacNative()._allowed(17, ask=True))
        self.assert_blocked(self._testMethodName)
        self.services.AEDisposeDesc.assert_called_once()

    def test_other_symbols_still_use_the_original_resolver(self):
        self.assertIs(self.services["UnrelatedFunction"], self.services._FuncPtr.return_value)
        self.services._FuncPtr.assert_called_once_with(("UnrelatedFunction", self.services))

    def test_native_request_identifies_the_caller_even_if_the_adapter_handles_denial(self):
        native = context._MacNative()
        native.pool = nullcontext
        music = SimpleNamespace(processIdentifier=lambda: 17)
        native._running = lambda app: music if app == "com.apple.Music" else None
        adapter = context.DesktopContextAdapter(native=native)
        result = adapter.request_access(include_media=True)
        self.assert_blocked(self._testMethodName)
        self.assertEqual(result, {"com.apple.Music": "denied"})
        self.services.AEDisposeDesc.assert_called_once()

    def test_direct_symbol_saved_for_a_later_worker_cannot_ask(self):
        def delayed_request(request):
            request(None, 0, 0, True)

        for name in ("AEDeterminePermissionToAutomateTarget", b"AEDeterminePermissionToAutomateTarget"):
            worker = threading.Thread(target=delayed_request, args=(self.services[name],))
            worker.start()
            waiting.ended(worker)
            self.assertFalse(worker.is_alive())
        self.assert_blocked("delayed_request", count=2)

    def test_preflight_preserves_the_native_signature_and_forces_a_silent_check(self):
        self.assertTrue(context._MacNative()._allowed(17))
        automation_guard.assert_no_requests()
        self.services.permission.assert_called_once()
        self.assertIs(self.services.permission.call_args.args[-1], False)
        self.assertIs(self.services.permission.argtypes[-1], ctypes.c_bool)
        self.assertIs(self.services.permission.restype, ctypes.c_int32)
        self.services.AEDisposeDesc.assert_called_once()
