"""One app played quietly here and forwarded in full, through a real PipeWire session."""
from array import array
import json
import math
import os
from pathlib import Path
import signal
import statistics
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

from core import audio_linux as audio
from core import feature_flags

AMPLITUDE = 8000
ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(sys.platform == 'linux' and os.environ.get('BEAMER_TEST_PIPEWIRE'),
                     'requires a PipeWire session with a test sink as its default output')
class LinuxLocalLevelLiveTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=True,
                                              AUDIO_LOCAL_LEVEL_ENABLED=True))
        tone = self.enterContext(tempfile.TemporaryFile())
        second = array('h', (round(AMPLITUDE * math.sin(2 * math.pi * 997 * i / 48000))
                             for i in range(48000) for _ in range(2)))
        tone.write(second.tobytes() * 60)
        tone.seek(0)
        self.app = subprocess.Popen(
            ['pw-play', '--properties', json.dumps({'node.name': 'beamer-test-tone', 'application.name': 'Tone'}),
             *audio._raw_options(), '--rate=48000', '--channels=2', '--format=s16', '-'], stdin=tone)
        self.addCleanup(self.app.wait)
        self.addCleanup(self.app.kill)
        self.adapter = audio.PipeWireAdapter()
        self.addCleanup(self.adapter.close)
        self.source = self.wait(lambda: next((row['id'] for row in self.adapter.enumerate_sources()
                                              if row['id'].endswith(':beamer-test-tone')), None))

    def wait(self, ready, seconds=3):
        deadline = time.monotonic() + seconds
        while True:
            if value := ready():
                return value
            if time.monotonic() > deadline:
                self.fail('PipeWire did not settle')
            time.sleep(.05)

    @staticmethod
    def level(read):
        for _ in range(30):
            read(2)
        # Peak, not average: a busy machine can drop samples, which is not a change of level.
        return statistics.median(max(array('h', read(2)[1])) for _ in range(51))

    @staticmethod
    def graph():
        # A change during the dump adds a second document. Callers poll, so the first one will do.
        return json.JSONDecoder().raw_decode(subprocess.check_output(['pw-dump', '--no-colors'], text=True, timeout=5))[0]

    def heard_here(self):
        """Record the output itself. Beamer's own check refuses a monitor, so use a plain recorder."""
        _, sink = audio._default_sink(self.graph())
        recorder = subprocess.Popen(
            ['pw-record', '--target', str(sink['object.serial']),
             '--properties', json.dumps({'stream.capture.sink': True, 'node.name': 'beamer-test-ear'}),
             *audio._raw_options(), '--rate=48000', '--channels=2', '--format=s16', '-'], stdout=subprocess.PIPE)
        try:
            return self.level(lambda _timeout: (0, recorder.stdout.read(1920)))
        finally:
            recorder.kill()
            recorder.wait()
            recorder.stdout.close()

    def routes(self):
        return [props['node.name'] for props in audio._nodes(self.graph()).values()
                if str(props.get('node.name', '')).startswith(audio.LOCAL_ROUTE_PREFIX)]

    def test_local_level_never_changes_the_forwarded_copy_and_is_put_back(self):
        self.assertTrue(self.adapter.snapshot()['supports_local_level'])
        self.assertAlmostEqual(self.heard_here(), AMPLITUDE, delta=150)
        capture = self.adapter.capture_program((self.source,), mute_local=True, local_level=0)
        try:
            for share in (0, 50, 10, 0, 75):
                with self.subTest(share=share):
                    capture.set_local_level(share)
                    time.sleep(.2)
                    self.assertEqual(capture.local_playback_problem(), '')
                    self.assertAlmostEqual(self.heard_here(), AMPLITUDE * share / 100, delta=60)
                    self.assertAlmostEqual(self.level(capture.read_frame), AMPLITUDE, delta=150)
            # Something else turns the route up, as WirePlumber 0.4 can when it restores an old volume.
            sink = next(number for number, props in audio._nodes(self.graph()).items()
                        if str(props.get('node.name', '')).endswith('.sink'))
            subprocess.run(['pw-cli', 'set-param', str(sink), 'Props', '{ channelVolumes: [ 1.0, 1.0 ] }'],
                           check=True, capture_output=True)
            time.sleep(.3)
            capture.set_local_level(75)
            time.sleep(.2)
            self.assertAlmostEqual(self.heard_here(), AMPLITUDE * .75, delta=60)
            # The route is not an output to choose, an app to share, or a reason to refuse other capture.
            self.assertFalse([row for row in self.adapter.enumerate_outputs() if 'Beamer' in row['name']])
            self.assertEqual([row['id'] for row in self.adapter.enumerate_sources()], [self.source])
            document = self.graph()
            self.assertFalse(audio._monitor_has_feedback(document, audio._default_sink(document)[0]))
        finally:
            capture.close()
        self.wait(lambda: not self.routes())
        self.assertAlmostEqual(self.heard_here(), AMPLITUDE, delta=150)

    def test_app_returns_to_its_output_when_beamer_is_killed(self):
        script = textwrap.dedent('''
            import sys, time
            from core import audio_linux, feature_flags
            feature_flags.AUDIO_LOCAL_LEVEL_ENABLED = True
            adapter = audio_linux.PipeWireAdapter()
            capture = adapter.capture_program((sys.argv[1],), mute_local=True, local_level=0)
            capture.read_frame(2)
            time.sleep(.2)
            print(capture.local_playback_problem() or 'ready', flush=True)
            time.sleep(60)
        ''')
        owner = subprocess.Popen([sys.executable, '-c', script, self.source], cwd=ROOT,
                                 stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(owner.stdout.readline().strip(), 'ready')
            self.assertLess(self.heard_here(), 5)
        finally:
            owner.send_signal(signal.SIGKILL)
            owner.wait()
            owner.stdout.close()
        self.wait(lambda: not self.routes())
        time.sleep(.3)
        self.assertAlmostEqual(self.heard_here(), AMPLITUDE, delta=150)


if __name__ == '__main__':
    unittest.main()
