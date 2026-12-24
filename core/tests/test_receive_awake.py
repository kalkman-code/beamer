import ast
import ctypes
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

from core import feature_flags
from core.receive_awake import LinuxAssertion, NativeAssertion, ReceiveAwake


class ReceiveAwakeTests(unittest.TestCase):
    def test_mac_sync_replaces_terminal_assertion_after_receiver_stop(self):
        source = Path(__file__).resolve().parents[2] / "mac_app/windows_input.py"
        tree = ast.parse(source.read_text())
        method = next(node for node in ast.walk(tree)
                      if isinstance(node, ast.FunctionDef) and node.name == "sync")
        order = []
        old = Mock()
        old.close.side_effect = lambda: order.append("close")
        fresh = Mock()
        factory = Mock(return_value=fresh, side_effect=lambda: order.append("new") or fresh)
        namespace = {"ReceiveAwake": factory, "receiver": Mock()}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        for previous in (24820, None):
            with self.subTest(previous=previous):
                order.clear()
                host = Mock(_receive_awake=old, _lock=threading.RLock(),
                            _running_for=previous, _session_away=False, _controller=Mock(own_port=24830))
                host.server.stop.side_effect = lambda: order.append("stop")
                host.server.start.side_effect = lambda port: order.append(("start", port))
                namespace["sync"](host, Mock())
                expected = (["stop"] if previous is not None else []) + ["close", "new", ("start", 24830)]
                self.assertEqual(order, expected)
                self.assertIs(host._receive_awake, fresh)

    def test_qt_owner_lifecycle_calls_assertion_without_native_imports(self):
        source = Path(__file__).resolve().parents[2] / "win_app/kvm_bridge_win.py"
        tree = ast.parse(source.read_text())
        method = next(node for node in ast.walk(tree)
                      if isinstance(node, ast.FunctionDef) and node.name == "_on_owner")
        namespace = {"sys": SimpleNamespace(platform="linux"), "feature_flags": feature_flags}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        host = Mock(_closing=False, _idle_pointer=None, _driven=False)
        with patch.object(feature_flags, "KEEP_AWAKE_ENABLED", True, create=True):
            namespace["_on_owner"](host, "paired-peer")
        host._receive_awake.update.assert_called_with(True)
        with patch.object(feature_flags, "KEEP_AWAKE_ENABLED", True, create=True):
            namespace["_on_owner"](host, "")
        host._receive_awake.update.assert_called_with(False)
        host._closing = True
        with patch.object(feature_flags, "KEEP_AWAKE_ENABLED", True, create=True):
            namespace["_on_owner"](host, "late-owner")
        host._receive_awake.update.assert_called_with(False)
        method = next(node for node in ast.walk(tree)
                      if isinstance(node, ast.FunctionDef) and node.name == "quit")
        namespace.update(platform_parts=Mock(), desktop_win=Mock(), LOGGER=Mock(), QApplication=Mock())
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        host._closing = False
        namespace["quit"](host)
        host._receive_awake.close.assert_called_once_with()
        host.server.stop.assert_called_once_with()

    def test_mac_owner_and_stop_lifecycle_call_assertion(self):
        source = Path(__file__).resolve().parents[2] / "mac_app/windows_input.py"
        tree = ast.parse(source.read_text())
        methods = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "WindowsInput")
        namespace = {"protocol": SimpleNamespace(id_text=lambda peer: peer),
                     "input_injector_mac": Mock()}
        for method in methods.body:
            if isinstance(method, ast.FunctionDef) and method.name in {"_on_owner", "stop"}:
                exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        host = SimpleNamespace(_receive_awake=Mock(), _controller=Mock(driver=None),
                               _lock=threading.RLock(), server=Mock(), _logger=Mock())
        with patch.object(feature_flags, "KEEP_AWAKE_ENABLED", True, create=True):
            namespace["_on_owner"](host, "paired-peer")
        host._receive_awake.update.assert_called_with(True)
        with patch.object(feature_flags, "KEEP_AWAKE_ENABLED", True, create=True):
            namespace["_on_owner"](host, None)
        host._receive_awake.update.assert_called_with(False)
        namespace["stop"](host)
        host._receive_awake.close.assert_called_once_with()
        host.server.stop.assert_called_once_with()

    def test_disabled_flag_never_touches_native_power(self):
        native = Mock()
        with patch.object(feature_flags, "KEEP_AWAKE_ENABLED", False, create=True):
            awake = ReceiveAwake(native)
            awake.update(True)
            awake.close()
        native.acquire.assert_not_called()
        native.release.assert_not_called()

    def test_terminal_close_rejects_late_owner_callbacks(self):
        native = Mock()
        native.acquire.return_value = True
        with patch.object(feature_flags, "KEEP_AWAKE_ENABLED", True, create=True):
            awake = ReceiveAwake(native)
            awake.update(True)
            awake.close()
            awake.update(True)
            awake.close()
        native.acquire.assert_called_once_with()
        native.release.assert_called_once_with()
        self.assertFalse(awake.active)

    def test_owner_loss_stop_and_flag_revocation_release(self):
        for end in ("owner", "stop", "flag"):
            with self.subTest(end=end), patch.object(feature_flags, "KEEP_AWAKE_ENABLED", True, create=True):
                native = Mock()
                native.acquire.return_value = True
                awake = ReceiveAwake(native)
                awake.update(True)
                awake.update(True)
                native.acquire.assert_called_once_with()
                if end == "owner":
                    awake.update(False)
                elif end == "stop":
                    awake.close()
                else:
                    with patch.object(feature_flags, "KEEP_AWAKE_ENABLED", False):
                        awake.update(True)
                awake.close()
                native.release.assert_called_once_with()
                self.assertFalse(awake.active)

    def test_linux_exact_cookie_and_connection_cleanup(self):
        import sys
        reply_type = object()
        connection = Mock()
        connection.send_and_get_reply.side_effect = [
            SimpleNamespace(header=SimpleNamespace(message_type=reply_type, fields={"signature": "u"}), body=(0xffffffff,)),
            SimpleNamespace(header=SimpleNamespace(message_type=reply_type), body=())]
        make = Mock()
        modules = {"jeepney": SimpleNamespace(DBusAddress=Mock(), new_method_call=make),
                   "jeepney.low_level": SimpleNamespace(MessageType=SimpleNamespace(method_return=reply_type),
                                                       HeaderFields=SimpleNamespace(signature="signature")),
                   "jeepney.io": SimpleNamespace(),
                   "jeepney.io.blocking": SimpleNamespace(open_dbus_connection=Mock(return_value=connection))}
        with patch.dict(sys.modules, modules):
            native = NativeAssertion("linux")
            self.assertTrue(native.acquire())
            native.release()
        self.assertEqual(make.call_args_list[0].args[1:], ("Inhibit", "ss", ("Beamer", "Receiving control")))
        self.assertEqual(make.call_args_list[1].args[1:], ("UnInhibit", "u", (0xffffffff,)))
        connection.close.assert_called_once_with()
        for signature, cookie in (("i", 1), ("u", True), ("u", -1), ("u", 0x100000000)):
            with self.subTest(signature=signature, cookie=cookie), patch.dict(sys.modules, modules):
                connection.reset_mock()
                connection.send_and_get_reply.side_effect = None
                connection.send_and_get_reply.return_value = SimpleNamespace(
                    header=SimpleNamespace(message_type=reply_type, fields={"signature": signature}),
                    body=(cookie,))
                with self.assertRaises(OSError):
                    LinuxAssertion().acquire()
                connection.close.assert_called_once_with()

    def test_linux_failed_release_closes_connection(self):
        inhibitor = LinuxAssertion()
        connection = inhibitor.connection = Mock()
        inhibitor.cookie, inhibitor.address = 3, object()
        inhibitor._message = Mock()
        connection.send_and_get_reply.side_effect = OSError("service disappeared")
        with self.assertRaises(OSError):
            inhibitor.release()
        connection.close.assert_called_once_with()
        self.assertIsNone(inhibitor.cookie)
        self.assertIsNone(inhibitor.connection)

    def test_windows_native_calls_and_thread_ownership(self):
        call = Mock(return_value=1)
        dll = Mock(SetThreadExecutionState=call)
        with patch("core.receive_awake.ctypes.WinDLL", return_value=dll, create=True):
            native = NativeAssertion("win32")
            self.assertTrue(native.acquire())
            with patch("core.receive_awake.threading.get_ident", return_value=threading.get_ident() + 1):
                with self.assertRaises(RuntimeError):
                    native.release()
            native.release()
        self.assertEqual([item.args[0] for item in call.call_args_list], [0x80000003, 0x80000000])

    def test_mac_native_creates_and_releases_exact_assertion(self):
        cf, io = Mock(), Mock()
        cf.CFStringCreateWithCString.side_effect = [101, 102]
        def create(kind, level, name, output):
            self.assertEqual((kind, level, name), (101, 255, 102))
            ctypes.cast(output, ctypes.POINTER(ctypes.c_uint32))[0] = 47
            return 0
        io.IOPMAssertionCreateWithName.side_effect = create
        io.IOPMAssertionRelease.return_value = 0
        with patch("core.receive_awake.ctypes.CDLL", side_effect=[cf, io]):
            native = NativeAssertion("darwin")
            self.assertTrue(native.acquire())
            native.release()
            native.release()
        io.IOPMAssertionRelease.assert_called_once_with(47)
        self.assertEqual(cf.CFRelease.call_count, 2)


if __name__ == "__main__":
    unittest.main()
