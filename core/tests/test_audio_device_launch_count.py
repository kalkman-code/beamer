"""The same 60 s discovery workload runs against the base and fixed source snapshots."""

import os
import subprocess
import unittest
from unittest.mock import Mock, patch

from core.audio_linux import PipeWireAdapter
from core.audio_macos import MacAudioAdapter
from core.audio_windows import WindowsAudioAdapter


class AudioDeviceLaunchCountTests(unittest.TestCase):
    def test_sixty_seconds_has_zero_steady_state_helper_launches(self):
        counts = {}
        platforms = ('windows', 'macos') if os.name == 'nt' else ('windows', 'macos', 'linux')
        for platform in platforms:
            owned = []
            launches = []

            def start(command, **_kwargs):
                launches.append(list(command))
                read_fd, write_fd = os.pipe()
                os.write(write_fd, b'[]\n')
                process = Mock()
                process.stdout = os.fdopen(read_fd, 'rb', buffering=0)
                process.stdin = Mock()
                process.returncode = 0
                watching = '--monitor' in command or 'outputs-watch' in command
                writer = [write_fd]
                def finish(*_args, **_options):
                    if writer[0] is not None:
                        os.close(writer[0])
                        writer[0] = None
                    process.poll.return_value = 0
                    return 0
                process.poll.return_value = None if watching else 0
                process.wait.side_effect = finish
                process.terminate.side_effect = finish
                if not watching:
                    finish()
                owned.append((process, finish))
                return process

            def run(command, **_kwargs):
                launches.append(list(command))
                return subprocess.CompletedProcess(command, 0, b'[]', b'')

            adapter = (WindowsAudioAdapter(helper='synthetic-audio') if platform == 'windows' else
                       MacAudioAdapter(helper='synthetic-audio', supported=True) if platform == 'macos'
                       else PipeWireAdapter())
            if platform == 'windows':
                adapter._available = lambda: True
            try:
                with patch('subprocess.Popen', side_effect=start), patch('subprocess.run', side_effect=run), \
                        patch('shutil.which', return_value='/synthetic/tool'), patch('time.monotonic') as clock:
                    clock.return_value = 1000
                    adapter.snapshot()
                    initial = len(launches)
                    for tick in range(1, 121):
                        clock.return_value = 1000 + tick * .5
                        adapter.snapshot()
                    counts[platform] = dict(startup=initial, steady_state=len(launches) - initial,
                                            total=len(launches))
            finally:
                close = getattr(adapter, 'close', None)
                if close:
                    close()
                for process, finish in owned:
                    finish()
                    process.stdout.close()
        print('AUDENUM simulated 60 s helper launch counts:', counts, flush=True)
        self.assertEqual({name: count['steady_state'] for name, count in counts.items()},
                         {name: 0 for name in platforms})
        self.assertEqual({name: count['startup'] for name, count in counts.items()},
                         {name: 1 for name in platforms})


if __name__ == '__main__':
    unittest.main()
