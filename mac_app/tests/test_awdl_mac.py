"""Tests for macOS opt-in AWDL mitigation (`mac_app/awdl_mac.py` and `mac_app/hardware_mac.py`).

Covers GitHub #79:
- `hardware_mac` Wi-Fi route and `awdl0` state helpers
- visudo-validated `/etc/sudoers.d/beamer-awdl` rule generation and privilege setup/teardown
- `AwdlController` lower-on-link, keep-down when `airportd`/`sharingd` re-enables `awdl0`,
  restore-on-unlink/toggle-off/sleep/revoke/quit ONLY when Beamer lowered it, no-op when `awdl0`
  was already down, concurrency race handling, and failure fallback without blocking links.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mac_app"))

import awdl_mac
import hardware_mac
from core.tests import waiting


def _quiet_logger(name: str = "beamer.awdl.test") -> logging.Logger:
    logger = logging.getLogger(name)
    logger.handlers = [logging.NullHandler()]
    logger.propagate = False
    return logger


class FakeAwdlEnv:
    """Simulated macOS `awdl0` interface + `sudo`/`ifconfig`/`osascript` runner."""

    def __init__(
        self,
        *,
        awdl_up: bool = True,
        awdl_exists: bool = True,
        authorised: bool = True,
        wifi_addrs: set[str] | None = None,
        euid: int = 501,
    ) -> None:
        self.awdl_up = awdl_up
        self.awdl_exists = awdl_exists
        self.authorised = authorised
        self.wifi_addrs = set(wifi_addrs) if wifi_addrs is not None else {"192.168.1.50"}
        self.euid = euid
        self.commands: list[list[str]] = []
        self.ifconfig_actions: list[str] = []
        self.down_error: tuple[int, str] | Exception | None = None
        self.up_error: tuple[int, str] | Exception | None = None
        self.osascript_error: tuple[int, str] | Exception | None = None
        self.on_down_hook = None
        self._lock = threading.Lock()

    def is_awdl_active(self) -> bool:
        with self._lock:
            return self.awdl_up

    def has_awdl(self) -> bool:
        with self._lock:
            return self.awdl_exists

    def is_wifi(self, local_address: str) -> bool:
        with self._lock:
            return local_address in self.wifi_addrs

    def get_euid(self) -> int:
        return self.euid

    def run(self, argv, **kwargs) -> subprocess.CompletedProcess:
        cmd = list(argv)
        with self._lock:
            self.commands.append(cmd)

        # Non-interactive sudo authorisation check: `sudo -n -l /sbin/ifconfig awdl0 down|up`
        if len(cmd) >= 3 and cmd[0] == awdl_mac.SUDO_PATH and cmd[1] == "-n" and cmd[2] == "-l":
            if self.authorised:
                return subprocess.CompletedProcess(cmd, 0, stdout=" ".join(cmd[3:]) + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="sudo: a password is required\n")

        # macOS administrator prompt via osascript
        if cmd and cmd[0] == awdl_mac.OSASCRIPT_PATH:
            if isinstance(self.osascript_error, Exception):
                raise self.osascript_error
            if self.osascript_error is not None:
                rc, err = self.osascript_error
                return subprocess.CompletedProcess(cmd, rc, stdout="", stderr=err)
            script = cmd[-1]
            if "/usr/sbin/visudo -cf" in script:
                self.authorised = True
            elif f"/bin/rm -f {awdl_mac.SUDOERS_PATH}" in script:
                self.authorised = False
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        # Direct or `sudo -n` ifconfig awdl0 down|up
        if cmd[:2] == [awdl_mac.SUDO_PATH, "-n"]:
            if not self.authorised:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="sudo: a password is required\n")
            inner = cmd[2:]
        else:
            inner = cmd

        if inner == list(awdl_mac.CMD_DOWN):
            with self._lock:
                self.ifconfig_actions.append("down")
            if self.on_down_hook is not None:
                hook = self.on_down_hook
                self.on_down_hook = None
                hook()
            if isinstance(self.down_error, Exception):
                raise self.down_error
            if self.down_error is not None:
                rc, err = self.down_error
                return subprocess.CompletedProcess(cmd, rc, stdout="", stderr=err)
            with self._lock:
                self.awdl_up = False
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        if inner == list(awdl_mac.CMD_UP):
            with self._lock:
                self.ifconfig_actions.append("up")
            if isinstance(self.up_error, Exception):
                raise self.up_error
            if self.up_error is not None:
                rc, err = self.up_error
                return subprocess.CompletedProcess(cmd, rc, stdout="", stderr=err)
            with self._lock:
                self.awdl_up = True
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=f"unexpected command: {cmd!r}")


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class HardwareAwdlHelpersTests(unittest.TestCase):
    def test_is_wifi_at_does_not_depend_on_awdl_state(self):
        with mock.patch.object(hardware_mac.sys, "platform", "darwin"), \
                mock.patch.object(hardware_mac, "_interface_table", return_value=({"192.0.2.5": "en0"}, {})), \
                mock.patch.object(hardware_mac, "_functional_type", return_value=hardware_mac.IFRTYPE_FUNCTIONAL_WIFI_INFRA), \
                mock.patch.object(hardware_mac, "_media_active", side_effect=AssertionError("must not query awdl0")):
            self.assertIs(hardware_mac.is_wifi_at("192.0.2.5"), True)

    def test_is_wifi_at_false_for_ethernet_unknown_empty_or_non_darwin(self):
        with mock.patch.object(hardware_mac.sys, "platform", "darwin"), \
                mock.patch.object(hardware_mac, "_interface_table", return_value=({"192.0.2.5": "en5"}, {})), \
                mock.patch.object(hardware_mac, "_functional_type", return_value=2):
            self.assertIs(hardware_mac.is_wifi_at("192.0.2.5"), False)
            self.assertIs(hardware_mac.is_wifi_at("192.0.2.99"), False)
            self.assertIs(hardware_mac.is_wifi_at(""), False)
        with mock.patch.object(hardware_mac.sys, "platform", "win32"):
            self.assertIs(hardware_mac.is_wifi_at("192.0.2.5"), False)

    def test_awdl_up_and_active_reflect_flags_and_media(self):
        with mock.patch.object(hardware_mac.sys, "platform", "darwin"):
            with mock.patch.object(hardware_mac, "_interface_flags", return_value=hardware_mac.IFF_UP | 0x8842), \
                    mock.patch.object(hardware_mac, "_media_active", return_value=False):
                self.assertIs(hardware_mac.awdl_up(), True)
                self.assertIs(hardware_mac.awdl_active(), True)

            with mock.patch.object(hardware_mac, "_interface_flags", return_value=0x8822), \
                    mock.patch.object(hardware_mac, "_media_active", return_value=False):
                self.assertIs(hardware_mac.awdl_up(), False)
                self.assertIs(hardware_mac.awdl_active(), False)

            with mock.patch.object(hardware_mac, "_interface_flags", return_value=0x8822), \
                    mock.patch.object(hardware_mac, "_media_active", return_value=True):
                self.assertIs(hardware_mac.awdl_up(), False)
                self.assertIs(hardware_mac.awdl_active(), True)

            with mock.patch.object(hardware_mac, "_interface_flags", side_effect=OSError(6, "Device not configured")):
                self.assertIs(hardware_mac.awdl_up(), False)
                self.assertIs(hardware_mac.awdl_active(), False)

        with mock.patch.object(hardware_mac.sys, "platform", "linux"):
            self.assertIs(hardware_mac.awdl_up(), False)
            self.assertIs(hardware_mac.awdl_active(), False)
            self.assertIs(hardware_mac.awdl_exists(), False)

    def test_awdl_exists_handles_present_and_missing(self):
        with mock.patch.object(hardware_mac.sys, "platform", "darwin"):
            with mock.patch.object(hardware_mac.socket, "if_nametoindex", return_value=19):
                self.assertIs(hardware_mac.awdl_exists(), True)
            with mock.patch.object(hardware_mac.socket, "if_nametoindex", side_effect=OSError("no such interface")):
                self.assertIs(hardware_mac.awdl_exists(), False)

    @unittest.skipUnless(sys.platform == "darwin", "macOS ioctl check")
    def test_live_mac_ioctls_read_loopback_and_awdl(self):
        import socket
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(probe.close)
        self.assertTrue(hardware_mac._interface_flags(probe, "lo0") & hardware_mac.IFF_UP)
        self.assertIn(hardware_mac.awdl_up(), (True, False))
        self.assertIn(hardware_mac.awdl_active(), (True, False))
        self.assertIs(hardware_mac.is_wifi_at("127.0.0.1"), False)


class PrivilegeRuleAndSetupTests(unittest.TestCase):
    def test_sudoers_rule_strictly_limits_to_awdl0_down_and_up(self):
        text = awdl_mac.sudoers_rule_text("tester")
        self.assertTrue(text.endswith("\n"))
        rule_lines = [line for line in text.splitlines() if line and not line.startswith("#")]
        self.assertEqual(
            rule_lines,
            ["tester ALL=(root) NOPASSWD: /sbin/ifconfig awdl0 down, /sbin/ifconfig awdl0 up"],
        )
        self.assertNotIn("*", text)

    def test_validate_username_rejects_root_and_injection(self):
        for good in ("tester", "test.user", "_service-1"):
            self.assertEqual(awdl_mac.validate_username(good), good)
        for bad in ("", "root", "tester ALL", "tester\nroot", "tester;id", "%admin", "tester,other", "-bad", "tester'x"):
            with self.assertRaises(ValueError, msg=f"expected rejection for {bad!r}"):
                awdl_mac.validate_username(bad)

    def test_validate_rule_path_rejects_traversal_and_dots(self):
        self.assertEqual(awdl_mac.validate_rule_path("/etc/sudoers.d/beamer-awdl"), "/etc/sudoers.d/beamer-awdl")
        for bad in ("/etc/sudoers", "/etc/sudoers.d/beamer.awdl", "/etc/sudoers.d/../sudoers", "/tmp/beamer-awdl", "/etc/sudoers.d/a b"):
            with self.assertRaises(ValueError, msg=f"expected rejection for {bad!r}"):
                awdl_mac.validate_rule_path(bad)

    @unittest.skipUnless(sys.platform == "darwin" and os.path.exists(awdl_mac.VISUDO_PATH), "requires macOS visudo")
    def test_sudoers_rule_passes_real_visudo_syntax_check(self):
        text = awdl_mac.sudoers_rule_text("tester")
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".sudoers", delete=True) as handle:
            handle.write(text)
            handle.flush()
            result = subprocess.run([awdl_mac.VISUDO_PATH, "-cf", handle.name], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_install_script_validates_with_visudo_before_atomic_move(self):
        script = awdl_mac.install_script("tester")
        self.assertIn("/usr/bin/mktemp /etc/sudoers.d/.beamer-awdl.XXXXXXXXXX", script)
        self.assertIn("trap '/bin/rm -f \"$tmp\"' EXIT", script)
        self.assertIn("/bin/chmod 0440 \"$tmp\"", script)
        self.assertIn("/usr/sbin/chown root:wheel \"$tmp\"", script)
        visudo_pos = script.index('/usr/sbin/visudo -cf "$tmp"')
        mv_pos = script.index('/bin/mv -f "$tmp" /etc/sudoers.d/beamer-awdl')
        self.assertLess(visudo_pos, mv_pos)
        self.assertIn("tester ALL=(root) NOPASSWD: /sbin/ifconfig awdl0 down, /sbin/ifconfig awdl0 up", script)

    def test_applescript_quoting_round_trips_install_script_verbatim(self):
        script = awdl_mac.install_script("tester")
        quoted = awdl_mac._applescript_quote(script)
        self.assertTrue(quoted.startswith('"') and quoted.endswith('"'))
        body = quoted[1:-1]
        out = []
        i = 0
        while i < len(body):
            ch = body[i]
            self.assertNotIn(ch, ("\x00", "\r", "\n"))
            if ch == "\\":
                self.assertLess(i + 1, len(body), "dangling escape in AppleScript string")
                self.assertIn(body[i + 1], ("\\", '"'))
                out.append(body[i + 1])
                i += 2
            else:
                self.assertNotEqual(ch, '"', "unescaped quote in AppleScript string")
                out.append(ch)
                i += 1
        self.assertEqual("".join(out), script)

    def test_install_and_uninstall_privilege_via_osascript(self):
        env = FakeAwdlEnv(authorised=False)
        res = awdl_mac.install_privilege("tester", runner=env.run, platform="darwin")
        self.assertTrue(res.ok)
        self.assertFalse(res.cancelled)
        self.assertEqual(env.commands[-1][0], awdl_mac.OSASCRIPT_PATH)
        self.assertIn("with administrator privileges", env.commands[-1][-1])
        self.assertTrue(env.authorised)

        rev = awdl_mac.uninstall_privilege(runner=env.run, platform="darwin")
        self.assertTrue(rev.ok)
        self.assertIn("/bin/rm -f /etc/sudoers.d/beamer-awdl", env.commands[-1][-1])
        self.assertFalse(env.authorised)

    def test_install_privilege_handles_user_cancel_timeout_and_non_darwin(self):
        env = FakeAwdlEnv(authorised=False)
        env.osascript_error = (1, "execution error: User canceled. (-128)")
        res = awdl_mac.install_privilege("tester", runner=env.run, platform="darwin")
        self.assertFalse(res.ok)
        self.assertTrue(res.cancelled)

        env.osascript_error = subprocess.TimeoutExpired(cmd=[awdl_mac.OSASCRIPT_PATH], timeout=120)
        res_timeout = awdl_mac.install_privilege("tester", runner=env.run, platform="darwin")
        self.assertFalse(res_timeout.ok)
        self.assertFalse(res_timeout.cancelled)

        res_win = awdl_mac.install_privilege("tester", runner=env.run, platform="win32")
        self.assertFalse(res_win.ok)

    def test_is_authorised_checks_both_down_and_up_non_interactively(self):
        seen = []

        def only_down_allowed(argv, **kwargs):
            seen.append(list(argv))
            if argv[-1] == "down":
                return subprocess.CompletedProcess(argv, 0, stdout="/sbin/ifconfig awdl0 down\n", stderr="")
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="sudo: a password is required\n")

        self.assertFalse(awdl_mac.is_authorised(runner=only_down_allowed, platform="darwin", euid=501))
        self.assertEqual(seen, [
            ["/usr/bin/sudo", "-n", "-l", "/sbin/ifconfig", "awdl0", "down"],
            ["/usr/bin/sudo", "-n", "-l", "/sbin/ifconfig", "awdl0", "up"],
        ])

        env = FakeAwdlEnv(authorised=True)
        self.assertTrue(awdl_mac.is_authorised(runner=env.run, platform="darwin", euid=501))
        self.assertFalse(awdl_mac.is_authorised(runner=env.run, platform="linux", euid=501))
        # Root does not invoke sudo
        env.commands.clear()
        self.assertTrue(awdl_mac.is_authorised(runner=env.run, platform="darwin", euid=0))
        self.assertEqual(env.commands, [])


class AwdlControllerLifecycleTests(unittest.TestCase):
    def make_controller(self, env: FakeAwdlEnv, **kwargs) -> awdl_mac.AwdlController:
        clock = kwargs.pop("clock", FakeClock())
        controller = awdl_mac.AwdlController(
            awdl_active_check=env.is_awdl_active,
            awdl_exists_check=env.has_awdl,
            wifi_check=env.is_wifi,
            runner=env.run,
            logger=_quiet_logger(),
            platform="darwin",
            euid=env.get_euid,
            clock=clock,
            watch_interval=kwargs.pop("watch_interval", 60.0),
            **kwargs,
        )
        self.addCleanup(controller.stop)
        return controller

    def test_opt_in_default_off_does_nothing_when_linked(self):
        env = FakeAwdlEnv(awdl_up=True)
        controller = self.make_controller(env)
        self.assertFalse(controller.enabled)
        self.assertEqual(controller.status, awdl_mac.STATUS_OFF)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(env.ifconfig_actions, [])
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertFalse(controller.watching)

    def test_lower_on_wifi_link_and_restore_on_unlink(self):
        env = FakeAwdlEnv(awdl_up=True)
        controller = self.make_controller(env, enabled=True)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(env.ifconfig_actions, ["down"])
        self.assertFalse(env.awdl_up)
        self.assertTrue(controller._lowered_by_beamer)
        self.assertEqual(controller.status, awdl_mac.STATUS_ACTIVE)
        self.assertTrue(controller.watching)

        controller.on_link_down("peer1")
        self.assertEqual(env.ifconfig_actions, ["down", "up"])
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertEqual(controller.status, awdl_mac.STATUS_IDLE)
        self.assertFalse(controller.watching)

    def test_ethernet_links_do_not_lower_awdl_and_multi_peer_tracks_last_wifi_link(self):
        env = FakeAwdlEnv(awdl_up=True, wifi_addrs={"192.168.1.50", "192.168.1.51"})
        controller = self.make_controller(env, enabled=True)

        # Ethernet peer only -> no-op
        controller.on_link_up("eth-peer", "192.0.2.5")
        self.assertEqual(env.ifconfig_actions, [])
        self.assertTrue(env.awdl_up)

        # First Wi-Fi peer -> lowers awdl0
        controller.on_link_up("wifi-1", "192.168.1.50")
        self.assertEqual(env.ifconfig_actions, ["down"])
        self.assertFalse(env.awdl_up)

        # Second Wi-Fi peer joins, first leaves -> still down
        controller.on_link_up("wifi-2", "192.168.1.51")
        controller.on_link_down("wifi-1")
        self.assertEqual(env.ifconfig_actions, ["down"])
        self.assertFalse(env.awdl_up)
        self.assertTrue(controller._lowered_by_beamer)

        # Remaining Wi-Fi peer switches route to Ethernet -> restores awdl0
        controller.set_links({"eth-peer": "192.0.2.5", "wifi-2": "192.0.2.6"})
        self.assertEqual(env.ifconfig_actions, ["down", "up"])
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)

    def test_keep_down_when_airportd_reenables_mid_session_sync_and_watcher(self):
        env = FakeAwdlEnv(awdl_up=True)
        controller = self.make_controller(env, enabled=True, watch_interval=0.02)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(env.ifconfig_actions, ["down"])
        self.assertEqual(controller.relower_count, 0)

        # Simulate airportd / sharingd silently bringing awdl0 back up mid-session
        env.awdl_up = True
        deadline = time.monotonic() + waiting.HANG_SECONDS
        while env.awdl_up and time.monotonic() < deadline:
            time.sleep(0.01)

        self.assertFalse(env.awdl_up, "watcher should bring awdl0 back down after airportd re-up")
        self.assertEqual(env.ifconfig_actions, ["down", "down"])
        self.assertEqual(controller.relower_count, 1)
        self.assertTrue(controller._lowered_by_beamer)

        # Synchronous poll_once also handles a second re-enable immediately
        env.awdl_up = True
        controller.poll_once()
        self.assertFalse(env.awdl_up)
        self.assertEqual(controller.relower_count, 2)

        controller.on_link_down("peer1")
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertEqual(env.ifconfig_actions[-1], "up")

    def test_restore_on_toggle_off(self):
        env = FakeAwdlEnv(awdl_up=True)
        controller = self.make_controller(env, enabled=True)

        controller.set_wifi_linked(True)
        self.assertEqual(env.ifconfig_actions, ["down"])
        self.assertTrue(controller._lowered_by_beamer)

        controller.set_enabled(False)
        self.assertEqual(env.ifconfig_actions, ["down", "up"])
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertEqual(controller.status, awdl_mac.STATUS_OFF)
        self.assertFalse(controller.watching)

        # Turning back on while still linked lowers again
        controller.set_enabled(True)
        self.assertEqual(env.ifconfig_actions, ["down", "up", "down"])
        self.assertFalse(env.awdl_up)
        self.assertTrue(controller._lowered_by_beamer)

    def test_restore_on_sleep_and_relower_on_wake(self):
        env = FakeAwdlEnv(awdl_up=True)
        controller = self.make_controller(env, enabled=True)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(env.ifconfig_actions, ["down"])
        self.assertTrue(controller._lowered_by_beamer)

        controller.on_sleep()
        self.assertEqual(env.ifconfig_actions, ["down", "up"])
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertTrue(controller.suspended)
        self.assertFalse(controller.watching)

        controller.on_wake()
        self.assertEqual(env.ifconfig_actions, ["down", "up", "down"])
        self.assertFalse(env.awdl_up)
        self.assertTrue(controller._lowered_by_beamer)
        self.assertFalse(controller.suspended)

    def test_restore_on_quit_stop_and_idempotent_second_stop(self):
        env = FakeAwdlEnv(awdl_up=True)
        controller = self.make_controller(env, enabled=True)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertFalse(env.awdl_up)

        controller.stop()
        self.assertEqual(env.ifconfig_actions, ["down", "up"])
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertFalse(controller.watching)

        # Second stop and subsequent link events after stop do nothing
        controller.stop()
        controller.on_link_up("peer2", "192.168.1.50")
        self.assertEqual(env.ifconfig_actions, ["down", "up"])

    def _marker(self) -> Path:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Path(folder.name) / "awdl-lowered"

    def test_a_restart_after_a_crash_brings_awdl_back_up(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                env = FakeAwdlEnv()
                marker = self._marker()
                crashed = self.make_controller(env, enabled=True, marker_path=marker)
                crashed.on_link_up("peer1", "192.168.1.50")
                self.assertFalse(env.awdl_up)
                self.assertTrue(marker.exists())

                env.ifconfig_actions.clear()
                restarted = self.make_controller(env, enabled=enabled, marker_path=marker)
                worker = restarted.recover()
                worker.join(waiting.HANG_SECONDS)
                self.assertEqual(env.ifconfig_actions, ["up"])
                self.assertTrue(env.awdl_up)
                self.assertFalse(marker.exists())
                self.assertIsNone(restarted.recover())

    def test_a_restart_that_links_first_keeps_awdl_down_until_the_link_ends(self):
        env = FakeAwdlEnv()
        marker = self._marker()
        self.make_controller(env, enabled=True, marker_path=marker).on_link_up("peer1", "192.168.1.50")
        restarted = self.make_controller(env, enabled=True, marker_path=marker)
        restarted.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(restarted.status, awdl_mac.STATUS_ACTIVE)
        self.assertEqual(env.ifconfig_actions, ["down"])
        restarted.on_link_down("peer1")
        self.assertTrue(env.awdl_up)
        self.assertFalse(marker.exists())

    def test_the_marker_is_only_kept_while_beamer_has_awdl_down(self):
        env = FakeAwdlEnv()
        marker = self._marker()
        marker.touch()
        controller = self.make_controller(env, enabled=True, marker_path=marker)
        self.assertFalse(marker.exists())
        self.assertIsNone(controller.recover())

        env.down_error = (1, "ifconfig: busy")
        controller.on_link_up("peer1", "192.168.1.50")
        self.assertFalse(marker.exists())
        controller.on_link_down("peer1")
        env.down_error = None
        controller.on_link_up("peer1", "192.168.1.50")
        self.assertTrue(marker.exists())

        env.up_error = (1, "ifconfig: busy")
        controller.stop()
        self.assertTrue(marker.exists())
        env.up_error = None
        self.make_controller(env, marker_path=marker).recover().join(waiting.HANG_SECONDS)
        self.assertTrue(env.awdl_up)
        self.assertFalse(marker.exists())

    def test_an_unwritable_marker_never_stops_lowering_or_restoring(self):
        env = FakeAwdlEnv()
        controller = self.make_controller(
            env, enabled=True, marker_path=self._marker().parent / "missing" / "awdl-lowered")
        controller.on_link_up("peer1", "192.168.1.50")
        controller.on_link_down("peer1")
        self.assertEqual(env.ifconfig_actions, ["down", "up"])

    def test_noop_when_awdl_was_already_down(self):
        env = FakeAwdlEnv(awdl_up=False)
        controller = self.make_controller(env, enabled=True)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(env.ifconfig_actions, [])
        self.assertFalse(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertEqual(controller.status, awdl_mac.STATUS_ALREADY_DOWN)

        controller.poll_once()
        self.assertEqual(env.ifconfig_actions, [])

        # Unlink, sleep, toggle-off, and quit must NOT bring awdl0 up
        controller.on_sleep()
        controller.on_wake()
        controller.on_link_down("peer1")
        controller.set_enabled(False)
        controller.stop()
        self.assertEqual(env.ifconfig_actions, [])
        self.assertFalse(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)

    def test_awdl_already_down_then_airportd_raises_mid_session_is_lowered_and_restored(self):
        env = FakeAwdlEnv(awdl_up=False)
        controller = self.make_controller(env, enabled=True)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(env.ifconfig_actions, [])
        self.assertFalse(controller._lowered_by_beamer)

        # airportd turns awdl0 on mid-session -> Beamer lowers it and owns restoration
        env.awdl_up = True
        controller.poll_once()
        self.assertEqual(env.ifconfig_actions, ["down"])
        self.assertFalse(env.awdl_up)
        self.assertTrue(controller._lowered_by_beamer)
        self.assertEqual(controller.relower_count, 0)

        controller.on_link_down("peer1")
        self.assertEqual(env.ifconfig_actions, ["down", "up"])
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)

    def test_revoke_privilege_restores_awdl_before_removing_sudoers_rule(self):
        env = FakeAwdlEnv(awdl_up=True, authorised=True)
        controller = self.make_controller(env, enabled=True)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertFalse(env.awdl_up)
        env.commands.clear()

        with mock.patch.object(awdl_mac, "rule_file_installed", return_value=True):
            result = controller.revoke_privilege()

        self.assertTrue(result.ok)
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertEqual(controller.status, awdl_mac.STATUS_NEEDS_PERMISSION)

        # Verify `ifconfig awdl0 up` ran BEFORE `osascript` removed `/etc/sudoers.d/beamer-awdl`
        up_index = next(i for i, cmd in enumerate(env.commands) if cmd[-3:] == list(awdl_mac.CMD_UP))
        rm_index = next(i for i, cmd in enumerate(env.commands) if cmd[0] == awdl_mac.OSASCRIPT_PATH)
        self.assertLess(up_index, rm_index)

    def test_grant_privilege_immediately_lowers_when_enabled_and_linked(self):
        env = FakeAwdlEnv(awdl_up=True, authorised=False)
        controller = self.make_controller(env, enabled=True)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(controller.status, awdl_mac.STATUS_NEEDS_PERMISSION)
        self.assertTrue(env.awdl_up)

        res = controller.grant_privilege("tester")
        self.assertTrue(res.ok)
        self.assertFalse(env.awdl_up)
        self.assertTrue(controller._lowered_by_beamer)
        self.assertEqual(controller.status, awdl_mac.STATUS_ACTIVE)


class AwdlControllerFailureFallbackTests(unittest.TestCase):
    def make_controller(self, env: FakeAwdlEnv, **kwargs) -> awdl_mac.AwdlController:
        clock = kwargs.pop("clock", FakeClock())
        controller = awdl_mac.AwdlController(
            awdl_active_check=env.is_awdl_active,
            awdl_exists_check=env.has_awdl,
            wifi_check=env.is_wifi,
            runner=env.run,
            logger=_quiet_logger(),
            platform="darwin",
            euid=env.get_euid,
            clock=clock,
            watch_interval=kwargs.pop("watch_interval", 1.0),
            **kwargs,
        )
        self.addCleanup(controller.stop)
        return controller

    def test_permission_failure_does_not_block_links_or_spam_sudo(self):
        env = FakeAwdlEnv(awdl_up=True, authorised=False)
        controller = self.make_controller(env, enabled=True)

        # Must return cleanly without raising so the peer link continues normally
        controller.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(controller.status, awdl_mac.STATUS_NEEDS_PERMISSION)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertFalse(controller.watching)
        self.assertEqual(len(env.commands), 1)

        # Further polls do not hammer sudo while permission is missing
        controller.poll_once()
        controller.poll_once()
        self.assertEqual(len(env.commands), 1)

        # Unlink still works cleanly and does not call `ifconfig awdl0 up`
        controller.on_link_down("peer1")
        self.assertEqual(env.ifconfig_actions, [])

    def test_transient_errors_and_timeouts_back_off_and_recover(self):
        clock = FakeClock(100.0)
        env = FakeAwdlEnv(awdl_up=True, authorised=True)
        env.down_error = subprocess.TimeoutExpired(cmd=list(awdl_mac.CMD_DOWN), timeout=5.0)
        controller = self.make_controller(env, enabled=True, clock=clock, watch_interval=2.0)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(controller.status, awdl_mac.STATUS_ERROR)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertEqual(env.ifconfig_actions, ["down"])

        # Within backoff window (2.0 * 2^1 = 4.0s), poll_once skips retrying
        clock.advance(2.0)
        controller.poll_once()
        self.assertEqual(env.ifconfig_actions, ["down"])

        # After backoff expires, a non-zero exit backs off further
        env.down_error = (1, "ifconfig: interface awdl0 busy")
        clock.advance(2.5)
        controller.poll_once()
        self.assertEqual(env.ifconfig_actions, ["down", "down"])
        self.assertEqual(controller.status, awdl_mac.STATUS_ERROR)

        # After second backoff (2.0 * 2^2 = 8.0s), recovery succeeds
        env.down_error = None
        clock.advance(8.5)
        controller.poll_once()
        self.assertEqual(env.ifconfig_actions, ["down", "down", "down"])
        self.assertFalse(env.awdl_up)
        self.assertTrue(controller._lowered_by_beamer)
        self.assertEqual(controller.status, awdl_mac.STATUS_ACTIVE)
        self.assertEqual(controller.last_error, "")

    def test_restore_failure_does_not_raise_or_hang_shutdown(self):
        env = FakeAwdlEnv(awdl_up=True, authorised=True)
        controller = self.make_controller(env, enabled=True)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertTrue(controller._lowered_by_beamer)

        env.up_error = (1, "ifconfig: ioctl failed")
        controller.stop()
        self.assertFalse(controller._lowered_by_beamer)
        self.assertIn("ioctl failed", controller.last_error)

    def test_race_unlink_during_inflight_down_restores_immediately(self):
        env = FakeAwdlEnv(awdl_up=True, authorised=True)
        controller = self.make_controller(env, enabled=True)

        unlinked = threading.Event()

        def disconnect_mid_down():
            # Simulate link dropping from another thread while `ifconfig awdl0 down` is in flight.
            with controller._lock:
                controller._links.pop("peer1", None)
            unlinked.set()

        env.on_down_hook = disconnect_mid_down
        controller.on_link_up("peer1", "192.168.1.50")
        self.assertTrue(unlinked.is_set())
        self.assertEqual(env.ifconfig_actions, ["down", "up"])
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)

    def test_status_callback_failure_never_breaks_lifecycle(self):
        snapshots = []

        def flaky_callback(snap):
            snapshots.append(snap)
            raise RuntimeError("UI callback failed")

        env = FakeAwdlEnv(awdl_up=True, authorised=True)
        controller = self.make_controller(env, enabled=True, on_status_change=flaky_callback)

        controller.on_link_up("peer1", "192.168.1.50")
        self.assertFalse(env.awdl_up)
        self.assertTrue(controller._lowered_by_beamer)

        controller.on_link_down("peer1")
        self.assertTrue(env.awdl_up)
        self.assertFalse(controller._lowered_by_beamer)
        self.assertGreaterEqual(len(snapshots), 2)

    def test_non_macos_and_missing_awdl_are_safe_noops(self):
        env = FakeAwdlEnv(awdl_up=True, awdl_exists=True)
        non_mac = awdl_mac.AwdlController(
            enabled=True,
            awdl_active_check=env.is_awdl_active,
            awdl_exists_check=env.has_awdl,
            wifi_check=env.is_wifi,
            runner=env.run,
            logger=_quiet_logger(),
            platform="win32",
        )
        self.addCleanup(non_mac.stop)
        self.assertFalse(non_mac.available)
        self.assertEqual(non_mac.status, awdl_mac.STATUS_UNAVAILABLE)
        non_mac.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(env.commands, [])

        no_awdl_env = FakeAwdlEnv(awdl_up=False, awdl_exists=False)
        no_awdl = self.make_controller(no_awdl_env, enabled=True)
        self.assertFalse(no_awdl.available)
        self.assertEqual(no_awdl.status, awdl_mac.STATUS_UNAVAILABLE)
        no_awdl.on_link_up("peer1", "192.168.1.50")
        self.assertEqual(no_awdl_env.commands, [])

    def test_status_text_returns_non_empty_labels_for_every_status(self):
        for code in awdl_mac.STATUS_TEXT:
            self.assertTrue(awdl_mac.status_text(code))
        self.assertTrue(awdl_mac.status_text("unknown_code"))


if __name__ == "__main__":
    unittest.main()
