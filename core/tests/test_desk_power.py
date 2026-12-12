import copy
import threading
import types
import unittest
from unittest import mock

from core import desk_power, feature_flags, protocol
from core import desk_power_native


PEER = b"p" * 16
OTHER = b"o" * 16


class Native:
    def __init__(self):
        self.calls = []

    def lock(self):
        self.calls.append("lock")
        return True

    def awake(self, value):
        self.calls.append(("awake", value))
        return True


class DeskPowerTests(unittest.TestCase):
    def setUp(self):
        self.flags = mock.patch.multiple(feature_flags, LOCK_ALL_ENABLED=True,
                                         PEER_AWAKE_ENABLED=True, create=True)
        self.flags.start()
        self.addCleanup(self.flags.stop)
        self.now = 100.0
        self.rows = [{"id": protocol.id_text(PEER), "platform": "mac", "port": 24820,
                      "desk_power": {"allow_lock": True, "allow_awake": True,
                                     "lock_with_desk": True, "keep_awake": True}}]
        self.online = {PEER, OTHER}
        self.capable = {PEER, OTHER}
        self.group = True
        self.sent = []
        self.native = Native()
        self.runtime = desk_power.Runtime(
            lambda: copy.deepcopy(self.rows), self.send,
            current=lambda peer: peer in self.online,
            capable=lambda peer: peer in self.capable,
            group_allowed=lambda peer, message, outgoing=False: self.group,
            native=self.native, clock=lambda: self.now)

    def send(self, peer, message):
        self.sent.append((peer, message))
        return True

    def receive(self, action, **data):
        return self.runtime.receive(PEER, {"type": "desk_power", "data": {"action": action, **data}})

    def test_wire_rejects_extra_fields_bool_and_unbounded_lease(self):
        self.assertEqual(desk_power.read(desk_power.message("awake", 15)), ("awake", 15))
        for data in ({"action": "awake", "lease_seconds": True},
                     {"action": "awake", "lease_seconds": 31},
                     {"action": "awake", "lease_seconds": 0},
                     {"action": "awake", "lease_seconds": 2.5},
                     {"action": "lock", "lease_seconds": 1},
                     {"action": "lock", "command": "x"},
                     {"action": "unlock"}):
            self.assertIsNone(desk_power.read({"type": "desk_power", "data": data}))
        self.assertIsNone(desk_power.read({"type": "desk_power", "data": {"action": "lock"}, "x": 1}))

    def test_flags_default_off_and_independent(self):
        with mock.patch.object(feature_flags, "LOCK_ALL_ENABLED", False):
            self.assertFalse(self.receive("lock"))
            self.assertTrue(self.receive("awake", lease_seconds=15))
        with mock.patch.object(feature_flags, "PEER_AWAKE_ENABLED", False):
            self.runtime.tick()
            self.assertFalse(self.receive("awake", lease_seconds=15))
            self.assertTrue(self.receive("lock"))

    def test_allow_drive_is_not_a_power_grant(self):
        self.rows[0]["desk_power"] = {}
        self.rows[0]["allow_drive"] = True
        self.assertFalse(self.receive("lock"))
        self.assertFalse(self.receive("awake", lease_seconds=15))
        self.runtime.activity()
        self.runtime.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.native.calls, [])

    def test_rejects_phone_stale_missing_capability_and_group_denial(self):
        for field, value in (("platform", "ios"), ("port", 0), ("in_use", False),
                             ("dormant", True)):
            original = copy.deepcopy(self.rows[0])
            self.rows[0][field] = value
            self.assertFalse(self.receive("lock"), field)
            self.rows[0] = original
        for bucket in (self.online, self.capable):
            bucket.remove(PEER)
            self.assertFalse(self.receive("lock"))
            bucket.add(PEER)
        self.group = False
        self.assertFalse(self.receive("lock"))
        self.assertFalse(self.runtime.receive(OTHER, desk_power.message("lock")))

    def test_receive_lease_expires_without_sender(self):
        self.assertTrue(self.receive("awake", lease_seconds=15))
        self.assertEqual(self.native.calls, [("awake", True)])
        self.now += 15
        self.runtime.tick()
        self.assertEqual(self.native.calls[-1], ("awake", False))

    def test_revoke_disconnect_and_disabled_feature_release_lease(self):
        for reason in ("grant", "disconnect", "flag", "group", "unavailable"):
            self.rows[0]["desk_power"]["allow_awake"] = True
            self.online.add(PEER)
            self.group = True
            with mock.patch.object(feature_flags, "PEER_AWAKE_ENABLED", True):
                self.assertTrue(self.receive("awake", lease_seconds=15))
                if reason == "grant":
                    self.rows[0]["desk_power"]["allow_awake"] = False
                elif reason == "disconnect":
                    self.online.remove(PEER)
                elif reason == "group":
                    self.group = False
                elif reason == "flag":
                    feature_flags.PEER_AWAKE_ENABLED = False
                self.runtime.tick(available=reason != "unavailable")
                self.assertEqual(self.native.calls[-1], ("awake", False), reason)

    def test_multiple_senders_lease_until_last_expiry(self):
        self.rows.append({**copy.deepcopy(self.rows[0]), "id": protocol.id_text(OTHER)})
        self.assertTrue(self.receive("awake", lease_seconds=10))
        self.assertTrue(self.runtime.receive(OTHER, desk_power.message("awake", 20)))
        self.now += 10
        self.runtime.tick()
        self.assertEqual(self.native.calls, [("awake", True)])
        self.runtime.disconnect(OTHER)
        self.assertEqual(self.native.calls[-1], ("awake", False))

    def test_keep_awake_requires_recent_physical_activity_and_renewals_are_bounded(self):
        self.runtime.tick()
        self.assertEqual(self.sent, [])
        self.runtime.activity()
        self.runtime.tick()
        self.assertEqual(self.sent, [(PEER, desk_power.message("awake", 15))])
        self.runtime.tick()
        self.assertEqual(len(self.sent), 1)
        self.now += 5
        self.runtime.tick()
        self.assertEqual(len(self.sent), 2)
        self.now += 31
        self.runtime.tick()
        self.assertEqual(self.sent[-1], (PEER, desk_power.message("release")))
        self.assertEqual(len(self.sent), 3)

    def test_sending_rechecks_grants_and_session_availability(self):
        self.runtime.activity()
        self.runtime.tick()
        self.rows[0]["desk_power"]["keep_awake"] = False
        self.runtime.tick()
        self.assertEqual(self.sent[-1], (PEER, desk_power.message("release")))
        self.rows[0]["desk_power"]["keep_awake"] = True
        self.runtime.tick(available=False)
        self.assertEqual(len(self.sent), 2)

    def test_lock_all_sends_only_selected_peers_before_local_lock(self):
        events = []
        self.runtime._send = lambda peer, message: events.append((peer, message)) or True
        self.native.lock = lambda: events.append("local") or True
        self.rows.append({**copy.deepcopy(self.rows[0]), "id": protocol.id_text(OTHER),
                          "desk_power": {"allow_lock": True}})
        result = self.runtime.lock_all()
        self.assertEqual(events, [(PEER, desk_power.message("lock")), "local"])
        self.assertEqual(result, {"local": True, "peers": {protocol.id_text(PEER): True}})

    def test_received_lock_releases_awake_and_rate_limits_repeat(self):
        self.receive("awake", lease_seconds=15)
        self.assertTrue(self.receive("lock"))
        self.assertEqual(self.native.calls, [("awake", True), ("awake", False), "lock"])
        self.assertFalse(self.receive("lock"))
        self.now += 5
        self.assertTrue(self.receive("lock"))

    def test_close_is_terminal_and_releases_both_directions(self):
        self.receive("awake", lease_seconds=15)
        self.runtime.activity()
        self.runtime.tick()
        self.runtime.close()
        self.assertEqual(self.sent[-1], (PEER, desk_power.message("release")))
        self.assertEqual(self.native.calls[-1], ("awake", False))
        count = len(self.sent), len(self.native.calls)
        self.runtime.activity()
        self.runtime.tick()
        self.assertFalse(self.receive("awake", lease_seconds=15))
        self.assertEqual(self.runtime.lock_all(), {"local": False, "peers": {}})
        self.assertEqual((len(self.sent), len(self.native.calls)), count)

    def test_backend_errors_do_not_escape_or_claim_success(self):
        awake_error, lock_error = OSError("unavailable"), OSError("unavailable")
        self.native.awake = mock.Mock(side_effect=awake_error)
        with self.assertLogs(desk_power.LOGGER, level="WARNING") as logged:
            self.assertFalse(self.receive("awake", lease_seconds=15))
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [("Beamer", "WARNING", "Could not change desk display assertion", (), OSError, awake_error)])
        self.native.lock = mock.Mock(side_effect=lock_error)
        with self.assertLogs(desk_power.LOGGER, level="WARNING") as logged:
            self.assertFalse(self.receive("lock"))
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [("Beamer", "WARNING", "Could not lock this desktop", (), OSError, lock_error)])

    def test_unavailable_receiver_rejects_late_awake_and_lock(self):
        self.runtime.tick(available=False)
        self.assertFalse(self.receive("awake", lease_seconds=15))
        self.assertFalse(self.receive("lock"))
        self.assertEqual(self.native.calls, [])

    def test_close_can_retry_failed_release_without_reopening_service(self):
        self.receive("awake", lease_seconds=15)
        original = self.native.awake
        error = OSError("temporary")
        self.native.awake = mock.Mock(side_effect=error)
        with self.assertLogs(desk_power.LOGGER, level="WARNING") as logged:
            self.runtime.close()
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [("Beamer", "WARNING", "Could not change desk display assertion", (), OSError, error)])
        self.native.awake = original
        self.runtime.close()
        self.assertEqual(self.native.calls[-1], ("awake", False))
        self.assertFalse(self.receive("awake", lease_seconds=15))

    def test_settings_read_failure_releases_existing_leases(self):
        self.receive("awake", lease_seconds=15)
        error = OSError("settings unavailable")
        self.runtime._peers = mock.Mock(side_effect=error)
        with self.assertLogs(desk_power.LOGGER, level="WARNING") as logged:
            self.runtime.activity()
            self.runtime.tick()
        self.assertEqual([(r.name, r.levelname, r.msg, r.args, r.exc_info[0], r.exc_info[1]) for r in logged.records],
                         [("Beamer", "WARNING", "Desk power settings are unavailable", (), OSError, error)] * 2)
        self.assertEqual(self.native.calls[-1], ("awake", False))

    def test_grant_update_is_strict_local_and_preserves_other_peer_fields(self):
        settings = {"peers": [{**self.rows[0], "token": "synthetic", "label": "Studio"}],
                    "same_groups": ["crossing", "design"], "sentinel": [1, 2]}
        grant = desk_power.write_permissions(settings, "synthetic", "allow_lock", False)
        self.assertFalse(grant["allow_lock"])
        self.assertTrue(grant["allow_awake"])
        self.assertEqual(settings["sentinel"], [1, 2])
        self.assertEqual(settings["peers"][0]["label"], "Studio")
        self.assertEqual(settings["same_groups"], ["crossing", "design"])
        original = copy.deepcopy(settings)
        for key, value in (("allow_lock", 1), ("allow_lock", "false"), ("bad", True)):
            with self.assertRaises(ValueError):
                desk_power.write_permissions(settings, "synthetic", key, value)
            self.assertEqual(settings, original)
        with mock.patch.object(feature_flags, "LOCK_ALL_ENABLED", False), self.assertRaises(ValueError):
            desk_power.write_permissions(settings, "synthetic", "allow_lock", True)

    def test_grant_update_rejects_phone_and_removed_peer(self):
        settings = {"peers": [{**self.rows[0], "token": "synthetic", "platform": "android", "port": 0}]}
        with self.assertRaises(ValueError):
            desk_power.write_permissions(settings, "synthetic", "allow_lock", True)
        with self.assertRaises(ValueError):
            desk_power.write_permissions(settings, "gone", "allow_awake", True)

    def test_permission_controls_follow_independent_flags(self):
        with mock.patch.object(feature_flags, "LOCK_ALL_ENABLED", False):
            self.assertEqual([row[0] for row in desk_power.permission_choices()], ["allow_awake", "keep_awake"])
        with mock.patch.object(feature_flags, "PEER_AWAKE_ENABLED", False):
            self.assertEqual([row[0] for row in desk_power.permission_choices()], ["allow_lock", "lock_with_desk"])


class NativePowerTests(unittest.TestCase):
    def test_mac_uses_only_supplied_preflighted_lock_callback(self):
        callback = mock.Mock(return_value=True)
        native = desk_power_native.NativePower(platform="darwin", lock_callback=callback)
        self.assertTrue(native.lock())
        callback.assert_called_once_with()
        self.assertFalse(desk_power_native.NativePower(platform="darwin").lock())

    def test_linux_locks_only_callers_session_without_shell(self):
        run = mock.Mock(return_value=mock.Mock(returncode=0))
        native = desk_power_native.NativePower(platform="linux", runner=run)
        self.assertTrue(native.lock())
        run.assert_called_once_with(["/usr/bin/loginctl", "lock-session"], check=False,
                                    timeout=2.0, stdin=desk_power_native.subprocess.DEVNULL,
                                    stdout=desk_power_native.subprocess.DEVNULL,
                                    stderr=desk_power_native.subprocess.DEVNULL)
        run.return_value.returncode = 1
        self.assertFalse(native.lock())

    def test_windows_lock_reports_api_acceptance(self):
        call = mock.Mock(return_value=1)
        with mock.patch.object(desk_power_native.ctypes, "WinDLL", create=True) as dll:
            dll.return_value.LockWorkStation = call
            native = desk_power_native.NativePower(platform="win32")
            self.assertTrue(native.lock())
            call.return_value = 0
            self.assertFalse(native.lock())
            self.assertEqual(call.call_count, 2)

    def test_assertion_is_lazy_idempotent_and_released(self):
        assertion = mock.Mock()
        assertion.acquire.return_value = True
        assertion.release.return_value = None
        native = desk_power_native.NativePower(assertion=assertion)
        assertion.acquire.assert_not_called()
        self.assertTrue(native.awake(True))
        self.assertTrue(native.awake(True))
        assertion.acquire.assert_called_once_with()
        self.assertTrue(native.awake(False))
        assertion.release.assert_called_once_with()
        self.assertTrue(native.awake(False))
        self.assertEqual(assertion.release.call_count, 1)

    def test_failed_release_stays_active_for_retry(self):
        assertion = mock.Mock()
        assertion.acquire.return_value = True
        assertion.release.side_effect = [OSError("temporary"), None]
        native = desk_power_native.NativePower(assertion=assertion)
        native.awake(True)
        with self.assertRaises(OSError):
            native.awake(False)
        self.assertTrue(native.awake(False))
        self.assertEqual(assertion.release.call_count, 2)

    def test_windows_execution_state_is_same_thread_and_cleared(self):
        call = mock.Mock(return_value=0x80000000)
        with mock.patch.object(desk_power_native.ctypes, "WinDLL", create=True) as dll:
            dll.return_value.SetThreadExecutionState = call
            assertion = desk_power_native.NativeAssertion(platform="win32")
            self.assertTrue(assertion.acquire())
            call.assert_called_with(0x80000003)
            with mock.patch.object(desk_power_native.threading, "get_ident", return_value=threading.get_ident() + 1):
                with self.assertRaises(RuntimeError):
                    assertion.release()
            assertion.release()
            call.assert_called_with(0x80000000)

    def test_mac_assertion_uses_display_idle_type_and_releases_cf_strings(self):
        cf, io = mock.Mock(), mock.Mock()
        cf.CFStringCreateWithCString.side_effect = [101, 102]
        def create(kind, level, name, token):
            token._obj.value = 73
            return 0
        io.IOPMAssertionCreateWithName.side_effect = create
        io.IOPMAssertionRelease.return_value = 0
        with mock.patch.object(desk_power_native.ctypes, "CDLL", side_effect=[cf, io]):
            assertion = desk_power_native.NativeAssertion(platform="darwin")
            self.assertTrue(assertion.acquire())
            self.assertEqual(cf.CFStringCreateWithCString.call_args_list[0].args,
                             (None, b"PreventUserIdleDisplaySleep", 0x08000100))
            self.assertEqual(cf.CFRelease.call_args_list, [mock.call(101), mock.call(102)])
            assertion.release()
            io.IOPMAssertionRelease.assert_called_once_with(73)

    def test_linux_inhibitor_uses_cookie_and_closes_private_connection(self):
        calls = []
        connection = mock.Mock()
        def reply(signature, body):
            return types.SimpleNamespace(header=types.SimpleNamespace(message_type="return", fields={"signature": signature}), body=body)
        connection.send_and_get_reply.side_effect = [reply("u", (42,)), reply("", ())]
        def method(address, name, signature, body):
            calls.append((address, name, signature, body))
            return calls[-1]
        modules = {
            "jeepney": types.SimpleNamespace(DBusAddress=lambda *args, **kwargs: (args, kwargs), new_method_call=method),
            "jeepney.low_level": types.SimpleNamespace(MessageType=types.SimpleNamespace(method_return="return"), HeaderFields=types.SimpleNamespace(signature="signature")),
            "jeepney.io.blocking": types.SimpleNamespace(open_dbus_connection=lambda bus: connection),
        }
        with mock.patch.dict("sys.modules", modules):
            assertion = desk_power_native.LinuxAssertion()
            self.assertTrue(assertion.acquire())
            self.assertEqual(calls[0][1:], ("Inhibit", "ss", ("Beamer", "Keeping reference screens awake")))
            self.assertEqual(calls[0][0], (("/org/freedesktop/ScreenSaver",),
                             {"bus_name": "org.freedesktop.ScreenSaver", "interface": "org.freedesktop.ScreenSaver"}))
            assertion.release()
            self.assertEqual(calls[1][1:], ("UnInhibit", "u", (42,)))
            connection.close.assert_called_once_with()

    def test_linux_invalid_cookie_closes_connection_without_an_inhibitor(self):
        connection = mock.Mock()
        connection.send_and_get_reply.return_value = types.SimpleNamespace(
            header=types.SimpleNamespace(message_type="return", fields={"signature": "u"}), body=(True,))
        modules = {
            "jeepney": types.SimpleNamespace(DBusAddress=lambda *args, **kwargs: None, new_method_call=lambda *args: None),
            "jeepney.low_level": types.SimpleNamespace(MessageType=types.SimpleNamespace(method_return="return"), HeaderFields=types.SimpleNamespace(signature="signature")),
            "jeepney.io.blocking": types.SimpleNamespace(open_dbus_connection=lambda bus: connection),
        }
        with mock.patch.dict("sys.modules", modules):
            assertion = desk_power_native.LinuxAssertion()
            with self.assertRaises(OSError):
                assertion.acquire()
            self.assertIsNone(assertion.connection)
            connection.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
