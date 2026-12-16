import contextlib
import io
import json
import unittest

from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from probes import ssh_corner_probe


class SSHEdgeProbe(unittest.TestCase):
    def test_main_launches_once_with_linux_terminal_argv(self):
        calls = []

        def fake_which(name):
            return "/usr/bin/x-terminal-emulator" if name == "x-terminal-emulator" else None

        def fake_popen(argv, **kwargs):
            calls.append((argv, kwargs))

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = ssh_corner_probe.main(
                ["--host", "lab.example", "--user", "sam", "--port", "2222"],
                popen=fake_popen,
                which=fake_which,
            )

        self.assertEqual(status, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], [
            "x-terminal-emulator", "-e", "ssh", "-p", "2222", "sam@lab.example"
        ])
        self.assertEqual(calls[0][1], {
            "shell": False,
            "stdin": ssh_corner_probe.subprocess.DEVNULL,
            "stdout": ssh_corner_probe.subprocess.DEVNULL,
            "stderr": ssh_corner_probe.subprocess.DEVNULL,
            "start_new_session": True,
            "creationflags": 0,
        })
        self.assertEqual(json.loads(output.getvalue()), {
            "launches": 1,
            "argv": calls[0][0],
            "statuses": ["accepted", "accepted"],
        })


if __name__ == "__main__":
    unittest.main()
