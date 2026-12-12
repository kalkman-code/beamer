"""Owned WASAPI tones prove system capture includes siblings and excludes children."""

from array import array
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

from core.audio_windows import WindowsAudioAdapter


def tone(helper, frequency):
    process = subprocess.Popen([helper, 'tone', str(frequency), '48000', '10'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW)
    if process.stdout.readline().strip() != b'ready':
        raise RuntimeError('Synthetic tone did not become ready')
    process.stdin.write(b's')
    process.stdin.flush()
    return process


def capture_child(helper):
    # This tone is a descendant of the Beamer stand-in. The 997 Hz source is its sibling.
    own = tone(helper, 1973)
    adapter = WindowsAudioAdapter(helper=helper)
    worker = None
    try:
        adapter.set_sources(('all',))
        if adapter.request_permission() != 'ready':
            raise RuntimeError('Synthetic capture was not authorised')
        worker = adapter.capture(('all',))
        for _ in range(10):
            worker.read_frame(2)
        samples = array('h')
        for _ in range(100):
            _, pcm = worker.read_frame(2)
            samples.frombytes(pcm)
        def amplitude(frequency):
            values = samples[::2]
            real = sum(v * math.cos(2 * math.pi * frequency * i / 48000) for i, v in enumerate(values))
            imag = sum(v * math.sin(2 * math.pi * frequency * i / 48000) for i, v in enumerate(values))
            return 2 * math.hypot(real, imag) / len(values)
        print(json.dumps(dict(external=amplitude(997), own=amplitude(1973))))
    finally:
        adapter.close()
        own.communicate(timeout=12)
        if own.returncode:
            raise RuntimeError('Synthetic self tone failed')


@unittest.skipUnless(sys.platform == 'win32' and os.environ.get('BEAMER_TEST_AUDIO_HELPER'),
                     'requires a source-built Windows audio helper and the PC gate')
class WindowsAllAppsLiveTests(unittest.TestCase):
    def test_external_audio_is_full_level_and_beamer_child_audio_is_excluded(self):
        helper = os.environ['BEAMER_TEST_AUDIO_HELPER']
        self.assertTrue(Path(helper).is_file())
        external = tone(helper, 997)
        try:
            result = subprocess.run([sys.executable, '-m', __name__, '--capture', helper],
                capture_output=True, text=True, timeout=20,
                creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(result.returncode, 0, result.stderr)
            levels = json.loads(result.stdout)
            print('All apps WASAPI levels:', json.dumps(levels, sort_keys=True))
            self.assertGreater(levels['external'], 3800)
            self.assertLess(levels['external'], 4200)
            self.assertLess(levels['own'], 40, 'Beamer child playback fed back into capture')
        finally:
            external.communicate(timeout=12)
        self.assertEqual(external.returncode, 0)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--capture':
        capture_child(sys.argv[2])
    else:
        unittest.main()
