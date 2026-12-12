import base64
import hashlib
import subprocess
import unittest
from unittest import mock

from core import server_ssh


class ReviewTests(unittest.TestCase):
    def test_revoked_known_host_key_is_not_verified(self):
        blob = b"revoked-key-blob"
        fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
        line = "@revoked example.com ssh-ed25519 " + base64.b64encode(blob).decode() + "\n"
        info = {"host": "example.com", "user": "bob", "port": 22, "host_key_fingerprints": [fingerprint]}
        done = subprocess.CompletedProcess([], 0, stdout="# Host example.com found: line 1\n" + line)
        with mock.patch.object(server_ssh.subprocess, "run", return_value=done):
            self.assertNotEqual(server_ssh.host_key_status(info, "/nonexistent"), "verified")


if __name__ == "__main__":
    unittest.main()
