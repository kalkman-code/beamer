"""Real selected-process capture level, with an owned source and the built helper."""
from array import array
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

from core.audio_windows import WindowsCaptureWorker


@unittest.skipUnless(sys.platform == 'win32' and os.environ.get('BEAMER_TEST_AUDIO_HELPER'),
                     'requires the source-built Windows audio helper')
class WindowsCaptureGainTests(unittest.TestCase):
    def test_selected_process_stereo_capture_preserves_source_level(self):
        helper = os.environ['BEAMER_TEST_AUDIO_HELPER']
        self.assertTrue(Path(helper).is_file())
        source = subprocess.Popen([helper, 'tone', '997', '48000', '4'],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        worker = None
        try:
            self.assertEqual(source.stdout.readline().strip(), b'ready')
            source.stdin.write(b's'); source.stdin.flush()
            time.sleep(.25)
            worker = WindowsCaptureWorker(helper, source.pid)
            for _ in range(10):
                worker.read_frame(2)
            samples = array('h')
            for _ in range(100):
                _, pcm = worker.read_frame(2)
                samples.frombytes(pcm)
            for channel in range(2):
                values = samples[channel::2]
                real = sum(v * math.cos(2 * math.pi * 997 * i / 48000) for i, v in enumerate(values))
                imag = sum(v * math.sin(2 * math.pi * 997 * i / 48000) for i, v in enumerate(values))
                amplitude = 2 * math.hypot(real, imag) / len(values)
                self.assertGreater(amplitude, 3800, f'channel {channel}: source amplitude 4000 became {amplitude:.2f}')
                self.assertLess(amplitude, 4200)
        finally:
            if worker is not None:
                worker.close()
            source.communicate(timeout=6)
        self.assertEqual(source.returncode, 0)

    def test_muting_one_render_session_preserves_capture_and_restores_on_close(self):
        from pycaw.pycaw import AudioUtilities

        helper = os.environ['BEAMER_TEST_AUDIO_HELPER']
        source = subprocess.Popen([helper, 'tone', '997', '48000', '6'],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        worker = None
        try:
            self.assertEqual(source.stdout.readline().strip(), b'ready')
            source.stdin.write(b's')
            source.stdin.flush()
            time.sleep(.25)
            session = next(s for s in AudioUtilities.GetAllSessions() if s.ProcessId == source.pid)
            volume = session.SimpleAudioVolume
            self.assertFalse(volume.GetMute(), 'Test tone was already muted')
            original = volume.GetMasterVolume()
            worker = WindowsCaptureWorker(helper, source.pid)
            worker.mute_programme(helper, source.pid)
            for _ in range(100):
                worker.read_frame(2)
                if volume.GetMute():
                    break
            self.assertTrue(volume.GetMute())
            for _ in range(40):
                worker.read_frame(2)
            samples = array('h')
            for _ in range(50):
                samples.frombytes(worker.read_frame(2)[1])
            rms = math.sqrt(sum(v * v for v in samples) / len(samples))
            self.assertAlmostEqual(rms, 4000 / math.sqrt(2), delta=150)
            worker.close()
            self.assertFalse(volume.GetMute())
            self.assertAlmostEqual(volume.GetMasterVolume(), original, places=4)
        finally:
            if worker is not None:
                worker.close()
            source.communicate(timeout=8)
        self.assertEqual(source.returncode, 0)

    def test_lowering_one_render_session_preserves_capture_and_restores_on_close(self):
        from pycaw.pycaw import AudioUtilities

        helper = os.environ['BEAMER_TEST_AUDIO_HELPER']
        source = subprocess.Popen([helper, 'tone', '997', '48000', '8'],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        worker = None
        try:
            self.assertEqual(source.stdout.readline().strip(), b'ready')
            source.stdin.write(b's')
            source.stdin.flush()
            time.sleep(.25)
            session = next(s for s in AudioUtilities.GetAllSessions() if s.ProcessId == source.pid)
            volume = session.SimpleAudioVolume
            original = volume.GetMasterVolume()
            worker = WindowsCaptureWorker(helper, source.pid)
            worker.mute_programme(helper, source.pid, level=50)
            for level in (50, 20):
                worker.set_local_level(level)
                for _ in range(100):
                    worker.read_frame(2)
                    if abs(volume.GetMasterVolume() - original * level / 100) < .001:
                        break
                self.assertAlmostEqual(volume.GetMasterVolume(), original * level / 100, places=3)
                self.assertFalse(volume.GetMute())
                for _ in range(40):
                    worker.read_frame(2)
                samples = array('h')
                for _ in range(50):
                    samples.frombytes(worker.read_frame(2)[1])
                rms = math.sqrt(sum(v * v for v in samples) / len(samples))
                self.assertAlmostEqual(rms, 4000 / math.sqrt(2), delta=150)
            worker.close()
            self.assertAlmostEqual(volume.GetMasterVolume(), original, places=4)
        finally:
            if worker is not None:
                worker.close()
            source.communicate(timeout=10)
        self.assertEqual(source.returncode, 0)

    @unittest.skipUnless(os.environ.get('BEAMER_TEST_AUDIO_DOWNMIX'), 'requires built native downmix test')
    def test_native_multichannel_format_and_downmix(self):
        result = subprocess.run([os.environ['BEAMER_TEST_AUDIO_DOWNMIX']], capture_output=True,
                                text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
