import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.server_ssh import (SSHError, host_key_status, known_host, launch_argv, normalise_target,
                             parse_entry, ssh_arguments)


class ServerSSHTests(unittest.TestCase):
    def test_builds_a_plain_ssh_command_from_authenticated_server_info(self):
        info = {"host": "lab.example", "user": "sam", "port": 2222}

        self.assertEqual(ssh_arguments(info), ["ssh", "-p", "2222", "sam@lab.example"])

    def test_rejects_shell_metacharacters_in_the_target_fields(self):
        with self.assertRaises(SSHError):
            ssh_arguments({"host": "lab.example;touch bad", "user": "sam", "port": 22})

    def test_reports_unknown_when_the_user_has_no_known_host_entry(self):
        info = {"host": "lab.example", "user": "sam", "port": 22, "host_key_fingerprints": []}
        with tempfile.TemporaryDirectory(prefix="beamer-known-hosts-") as directory:
            path = Path(directory) / "known_hosts"
            path.write_text("", encoding="utf-8")
            path.chmod(0o600)
            result = host_key_status(info, path)

        self.assertEqual(result, "unknown")

    def test_looks_up_non_default_ports_in_known_hosts_syntax(self):
        info = {"host": "lab.example", "user": "sam", "port": 2222, "host_key_fingerprints": []}
        with patch("core.server_ssh.subprocess.run", return_value=type("Completed", (), {"returncode": 1, "stdout": ""})()) as run:
            self.assertEqual(host_key_status(info, "/tmp/known_hosts"), "unknown")
        self.assertEqual(run.call_args.args[0][:3], ["ssh-keygen", "-F", "[lab.example]:2222"])

    def test_recognises_a_matching_fingerprint_from_ssh_keygen_output(self):
        key_blob = base64.b64encode(b"synthetic-key").decode("ascii")
        digest = base64.b64encode(hashlib.sha256(b"synthetic-key").digest()).decode("ascii").rstrip("=")
        info = {"host": "lab.example", "user": "sam", "port": 22, "host_key_fingerprints": [f"SHA256:{digest}"]}
        output = f"# Host lab.example found: line 1\nlab.example ssh-ed25519 {key_blob}\n"
        with patch("core.server_ssh.subprocess.run", return_value=type("Completed", (), {"returncode": 0, "stdout": output})()):
            self.assertEqual(host_key_status(info, "/tmp/known_hosts"), "verified")

    def test_blocks_a_known_key_that_differs_from_the_paired_fingerprint(self):
        key_blob = base64.b64encode(b"other-key").decode("ascii")
        info = {"host": "lab.example", "user": "sam", "port": 22, "host_key_fingerprints": ["SHA256:paired"]}
        output = f"lab.example ssh-ed25519 {key_blob}\n"
        with patch("core.server_ssh.subprocess.run", return_value=type("Completed", (), {"returncode": 0, "stdout": output})()):
            self.assertEqual(host_key_status(info, "/tmp/known_hosts"), "mismatch")

    def test_normalises_an_alias_or_address_and_retains_only_a_valid_peer_id(self):
        self.assertEqual(normalise_target({"alias": "lab-1", "peer": "AQEBAQEBAQEBAQEBAQEBAQ"}),
                         {"alias": "lab-1", "peer": "AQEBAQEBAQEBAQEBAQEBAQ"})
        self.assertEqual(normalise_target({"host": "lab.example", "user": "sam", "port": 22}),
                         {"host": "lab.example", "user": "sam", "port": 22})
        for target in ({"alias": "-bad"}, {"alias": "has space"},
                       {"host": "lab.example", "user": "sam", "port": 22, "peer": "bad"}):
            with self.subTest(target=target), self.assertRaises(SSHError):
                normalise_target(target)

    def test_builds_platform_argv_without_a_shell(self):
        target = {"host": "lab.example", "user": "sam", "port": 2222}
        self.assertEqual(launch_argv(target, platform="mac"),
                         (["/usr/bin/open", "ssh://sam@lab.example:2222"], 0))
        apps = "C:\\Users\\user\\AppData\\Local\\Microsoft\\WindowsApps\\"
        system = "C:\\Windows\\System32\\OpenSSH\\"
        self.assertEqual(launch_argv(target, platform="windows",
                                     which=lambda name: apps + name if name == "wt.exe" else None),
                         ([apps + "wt.exe", "new-tab", "--title", "sam@lab.example",
                           "ssh", "-p", "2222", "sam@lab.example"], 0))
        self.assertEqual(launch_argv(target, platform="windows",
                                     which=lambda name: system + name if name == "ssh.exe" else None),
                         ([system + "ssh.exe", "-p", "2222", "sam@lab.example"], 0x10))
        self.assertEqual(launch_argv(target, platform="windows", which=lambda _name: None), (None, 0))
        self.assertEqual(launch_argv(target, platform="linux", which=lambda name: name == "konsole"),
                         (["konsole", "-e", "ssh", "-p", "2222", "sam@lab.example"], 0))

    def test_alias_and_flatpak_launch_routes(self):
        self.assertEqual(launch_argv({"alias": "lab"}, platform="mac"),
                         (["/usr/bin/open", "ssh://lab"], 0))
        self.assertEqual(launch_argv({"alias": "lab"}, platform="windows", which=lambda name: "C:\\wt\\" + name)[0],
                         ["C:\\wt\\wt.exe", "new-tab", "--title", "lab", "ssh", "lab"])
        self.assertEqual(launch_argv({"host": "lab.example", "user": "sam", "port": 22},
                                     platform="linux", flatpak=True, which=lambda name: name == "xdg-open"),
                         (["xdg-open", "ssh://sam@lab.example:22"], 0))
        self.assertEqual(launch_argv({"alias": "lab"}, platform="linux", flatpak=True,
                                     which=lambda _: False), (None, 0))

    def test_editor_entry_parses_an_alias_or_user_address(self):
        self.assertEqual(parse_entry("  lab  ", "sam"), {"alias": "lab"})
        self.assertEqual(parse_entry("alice@lab.example:2200", "sam"),
                         {"host": "lab.example", "user": "alice", "port": 2200})
        with self.assertRaises(SSHError):
            parse_entry("lab.example:2200", "sam")

    def test_missing_known_hosts_never_starts_a_lookup_process(self):
        with tempfile.TemporaryDirectory(prefix="beamer-known-hosts-") as directory:
            path = Path(directory) / "known_hosts"
            self.assertFalse(path.exists())
            with patch("core.server_ssh.subprocess.run") as run:
                for port in (22, 2222):
                    with self.subTest(port=port):
                        self.assertEqual(known_host({"host": "lab.example", "user": "sam", "port": port}, path), "new")
            run.assert_not_called()

    def test_known_host_uses_a_generated_key_and_aliases_defer_to_ssh_config(self):
        with tempfile.TemporaryDirectory(prefix="beamer-known-hosts-") as directory:
            key = Path(directory) / "host_key"
            known = Path(directory) / "known_hosts"
            subprocess = __import__("subprocess")
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                           check=True, capture_output=True, timeout=5)
            public = Path(f"{key}.pub").read_text(encoding="utf-8").split(maxsplit=2)
            known.write_text(f"[lab.example]:2222 {public[0]} {public[1]}\n", encoding="utf-8")
            known.chmod(0o600)
            self.assertEqual(known_host({"host": "lab.example", "user": "sam", "port": 2222}, known), "known")
            self.assertEqual(known_host({"host": "other.example", "user": "sam", "port": 2222}, known), "new")
        self.assertEqual(known_host({"alias": "lab"}), "alias")


    def test_ipv6_scope_ids_and_brackets_are_refused_as_hosts(self):
        for host in ("fe80::1%$(id)", "fe80::1%eth0", "[2001:db8::1]"):
            with self.subTest(host=host), self.assertRaises(SSHError):
                normalise_target({"host": host, "user": "alice", "port": 22})

    def test_ipv6_targets_use_bracketed_uris_and_round_trip_in_the_editor(self):
        from core.server_ssh import format_entry, parse_entry
        target = {"host": "2001:db8::1", "user": "alice", "port": 2222}
        self.assertEqual(launch_argv(target, platform="mac"), (["/usr/bin/open", "ssh://alice@[2001:db8::1]:2222"], 0))
        self.assertEqual(format_entry(target), "alice@[2001:db8::1]:2222")
        self.assertEqual(parse_entry(format_entry(target), "nobody"), target)
        self.assertEqual(parse_entry("alice@lab.example", "nobody"), {"host": "lab.example", "user": "alice", "port": 22})

if __name__ == "__main__":
    unittest.main()
