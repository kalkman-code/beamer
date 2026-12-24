"""How shared apps play on the computer that sends them: one setting, three platforms."""
import os
import shutil
import subprocess
import sys
import threading
import unittest
from unittest import mock

from core import audio_linux, audio_macos, audio_product, audio_windows, feature_flags
from core.audio_codec import FRAME_BYTES
from core.audio_page_model import LOCAL_PROBLEM, audio_switch_model
from core.audio_product import LOCAL_FULL, LOCAL_SILENT
from core.audio_programmes import ProgrammeCapture
from core.audio_service import AudioService
from core.tests import waiting
from core.tests.audio_page_fixture import PEER, AudioFixture

MUSIC, CHAT = ((101,), True), ((202,), True)


def setUpModule():
    unittest.enterModuleContext(mock.patch.multiple(
        feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=True, AUDIO_LOCAL_LEVEL_ENABLED=True))


class Capture:
    def __init__(self, level):
        self.levels, self.closed, self.problem = [level], threading.Event(), ''

    def read_frame(self, timeout):
        if self.closed.wait(timeout):
            raise EOFError('closed')
        raise TimeoutError

    def set_local_level(self, level):
        self.levels.append(level)

    def local_playback_problem(self):
        return self.problem

    def close(self):
        self.closed.set()


class Apps:
    def __init__(self):
        self.opened = []

    def enumerate_sources(self):
        return [dict(id='101', app_id='music', name='Music', available=True, audio=True),
                dict(id='202', app_id='chat', name='Chat', available=True, audio=True)]

    def capture_program(self, ids, *, mute_local, local_level=None):
        capture = Capture(local_level)
        self.opened.append((ids, mute_local, capture))
        return capture


class PreferenceTests(unittest.TestCase):
    def test_level_is_separate_from_mute_and_survives_a_round_trip(self):
        prefs = audio_product.desktop_preferences(None)
        self.assertNotIn('shared_here_volume', prefs)
        self.assertEqual(audio_product.shared_here_volume(prefs), 100)
        self.assertFalse(audio_product.shared_here_edited(prefs))
        prefs = audio_product.set_local_mix(prefs, shared_here_volume=35)
        prefs = audio_product.set_local_mix(prefs, mute_shared_here=True)
        prefs = audio_product.set_local_mix(prefs, mute_shared_here=False)
        prefs = audio_product.desktop_preferences(audio_product.runtime_preferences(prefs))
        self.assertEqual(audio_product.shared_here_volume(prefs), 35)
        self.assertEqual(prefs['local_volume'], 100)  # The send fader is a different control.
        for bad, value in ((-4, 0), (400, 100), (float('nan'), 100), ('loud', 100), (True, 100)):
            with self.subTest(value=bad):
                self.assertEqual(audio_product.normalise(dict(shared_here_volume=bad))['shared_here_volume'], value)

    def test_flag_off_keeps_the_saved_level_but_nothing_acts_on_it(self):
        saved = audio_product.set_local_mix({}, shared_here_volume=20)
        with mock.patch.object(feature_flags, 'AUDIO_LOCAL_LEVEL_ENABLED', False):
            self.assertEqual(audio_product.desktop_preferences(saved)['shared_here_volume'], 20)
            self.assertNotIn('shared_here_volume', audio_product.runtime_preferences(saved))
            self.assertEqual(audio_product.shared_here_volume(saved), 100)
            self.assertFalse(audio_product.shared_here_edited(saved))
            apps = Apps()
            mix = ProgrammeCapture(apps, 'windows', PEER, dict(saved, local_route=PEER))
            self.addCleanup(mix.close)
            mix.refresh()
            mix.apply_local_levels()
            self.assertEqual([(mute, capture.levels) for _, mute, capture in apps.opened], [(False, [None])] * 2)

    def test_the_level_never_travels_to_the_other_computer(self):
        from core import audio_service
        from pathlib import Path
        source = Path(audio_service.__file__).read_text(encoding='utf-8')
        self.assertNotIn("'shared_here_volume'", source)


class ProgrammeLevelTests(unittest.TestCase):
    def mix(self, platform='windows', **changes):
        apps = Apps()
        self.prefs = audio_product.set_local_mix(dict(local_route=PEER), **changes)
        mix = ProgrammeCapture(apps, platform, PEER, self.prefs)
        self.addCleanup(mix.close)
        mix.refresh()
        return mix, apps

    def test_moving_the_level_neither_reopens_nor_flushes_the_forwarded_stream(self):
        mix, apps = self.mix(shared_here_volume=40)
        self.assertEqual(mix.inputs, {'music': MUSIC, 'chat': CHAT})
        with mock.patch.object(mix.bus, 'flush') as flush:
            for level in (60, 0, 99):
                mix.configure(audio_product.set_local_mix(self.prefs, shared_here_volume=level))
                mix.release_withdrawn()
                mix.refresh()
                mix.apply_local_levels()
            flush.assert_not_called()
        self.assertEqual(len(apps.opened), 2)
        # The app opens at the chosen level, so it never plays at full volume first.
        self.assertEqual([capture.levels for *_, capture in apps.opened], [[40, 60, 0, 99]] * 2)

    def test_full_volume_leaves_the_app_alone(self):
        mix, apps = self.mix(shared_here_volume=40)
        mix.configure(audio_product.set_local_mix(self.prefs, shared_here_volume=100))
        mix.release_withdrawn()
        self.assertTrue(all(capture.closed.is_set() for *_, capture in apps.opened))
        mix.refresh()
        self.assertEqual([(mute, capture.levels) for _, mute, capture in apps.opened[2:]], [(False, [None])] * 2)

    def test_a_level_that_reaches_full_while_an_app_opens_is_still_one_the_helper_accepts(self):
        mix, apps = self.mix(mute_shared_here=False)
        mix.configure(audio_product.set_local_mix(self.prefs, shared_here_volume=40))
        mix.release_withdrawn()
        capture = apps.capture_program

        def moved_meanwhile(ids, **options):
            mix.configure(audio_product.set_local_mix(self.prefs, shared_here_volume=100))
            return capture(ids, **options)

        apps.capture_program = moved_meanwhile
        mix.refresh()
        self.assertEqual([c.levels[0] for *_, c in apps.opened[2:]], [40, 99])
        mix.release_withdrawn()
        mix.refresh()
        self.assertEqual([mute for _, mute, _ in apps.opened[4:]], [False, False])

    def test_mute_here_and_one_muted_app_win_over_the_level(self):
        mix, apps = self.mix(shared_here_volume=40, mute_shared_here=True)
        self.assertEqual([capture.levels for *_, capture in apps.opened], [[0], [0]])
        prefs = audio_product.set_local_mix(self.prefs, mute_shared_here=False)
        mix.configure(audio_product.set_app_route(prefs, 'chat', name='Chat', local_muted=True))
        mix.refresh()
        mix.apply_local_levels()
        self.assertEqual({ids: capture.levels[-1] for ids, _, capture in apps.opened}, {(101,): 40, (202,): 0})

    def test_linux_honours_mute_here(self):
        _, apps = self.mix('linux', mute_shared_here=True)
        self.assertEqual([(mute, capture.levels) for _, mute, capture in apps.opened], [(True, [0])] * 2)
        with mock.patch.object(feature_flags, 'AUDIO_LOCAL_LEVEL_ENABLED', False):
            _, apps = self.mix('linux', mute_shared_here=True)
            self.assertEqual([mute for _, mute, _ in apps.opened], [False, False])

    def test_problem_is_reported_and_clears(self):
        mix, apps = self.mix(shared_here_volume=40)
        apps.opened[1][2].problem = LOCAL_SILENT
        mix.apply_local_levels()
        self.assertEqual(mix.local_playback_problem(), LOCAL_SILENT)
        service = mock.Mock()
        service.product.streams = {('send', PEER): mock.Mock(worker=mock.Mock(capture=mix))}
        self.assertEqual(AudioService._local_playback_problem(service), LOCAL_SILENT)
        apps.opened[1][2].problem = ''
        mix.apply_local_levels()
        self.assertEqual(mix.local_playback_problem(), '')

    def test_choosing_a_level_moves_a_plain_follow_visit_to_app_captures(self):
        service = mock.Mock(platform='linux', _state=dict(supports_per_app_remote_only=True))
        service._can_mix.return_value = True
        prefs = audio_product.desktop_preferences(None)
        self.assertFalse(AudioService._needs_programmes(service, prefs, False))
        edited = audio_product.set_local_mix(prefs, shared_here_volume=50)
        self.assertTrue(AudioService._needs_programmes(service, edited, False))
        service._state = dict(supports_per_app_remote_only=False)
        self.assertFalse(AudioService._needs_programmes(service, edited, False))


class WindowsLevelTests(unittest.TestCase):
    def test_helper_starts_at_the_level_and_takes_one_byte_per_change(self):
        with mock.patch.object(audio_windows.subprocess, 'Popen') as start:
            local = audio_windows._LocalPlayback('helper', 12, 34, level=40)
            self.assertEqual(start.call_args.args[0], ['helper', 'local-playback', '12', '34', '40'])
            for level in (40, 55, 55, 0):
                local.set_level(level)
            write = start.return_value.stdin.write
            self.assertEqual([call.args[0] for call in write.call_args_list], [bytes([55]), bytes([0])])
            write.side_effect = OSError()
            local.set_level(70)
            self.assertEqual(local.level, 0)  # Not delivered, so the next pass tries again.


class MacStartCaptureLevelTests(unittest.TestCase):
    def test_level_changed_before_start_capture_is_sent_after_start_byte(self):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        worker = audio_macos.NativeAudioWorker.__new__(audio_macos.NativeAudioWorker)
        worker._process_lock = threading.RLock()
        worker.capture_gated = True
        worker.capture_started = False
        worker.closed = False
        worker._local_level = 30
        worker._sent_local_level = 30
        worker.process = mock.Mock(stdin=mock.Mock(fileno=lambda: write_fd))

        worker.set_local_level(70)
        self.assertEqual(worker._sent_local_level, 30)
        worker.start_capture()
        self.assertEqual(worker._sent_local_level, 70)
        self.assertEqual(os.read(read_fd, 2), b'S' + bytes([70]))


@unittest.skipUnless(sys.platform == 'darwin', 'the helper is owned through macOS process identity')
class MacLevelTests(unittest.TestCase):
    HELPER = '''
import json, os, sys
assert sys.argv[1:] == ['tap-live', '9', '--mute-behavior', 'muted', '--local-level', '30', 'await-sender'], sys.argv
os.write(1, b'ready\\n')
assert os.read(0, 1) == b'S'
while True:
    level = os.read(0, 1)
    if not level: break
    state = dict(local_playback='silent', reason='no output') if level[0] == 70 else dict(local_playback='ok')
    os.write(2, json.dumps(state).encode() + b'\\n')
    os.write(1, bytes([1]) * 8 + bytes([level[0]]) * 1920)
'''

    def worker(self):
        spawn = audio_macos.subprocess.Popen
        with mock.patch.object(audio_macos.subprocess, 'Popen', side_effect=lambda command, **options: spawn(
                [sys.executable, '-c', self.HELPER, *command[1:]], **options)):
            worker = audio_macos.NativeAudioWorker(
                ['helper', 'tap-live', '9', '--mute-behavior', 'muted', '--local-level', '30'])
        self.addCleanup(worker.close)
        return worker

    def test_level_waits_for_the_start_byte_then_follows_and_reports_trouble(self):
        worker = self.worker()
        worker.set_local_level(30)
        worker.set_local_level(70)  # Before capture starts: a level byte here would be read as the start.
        worker.start_capture()
        worker.set_local_level(70)
        self.assertEqual(worker.read_frame(2)[1], bytes([70]) * FRAME_BYTES)
        with self.assertLogs(audio_macos.LOGGER, 'WARNING'):
            self.assertEqual(worker.local_playback_problem(), LOCAL_SILENT)
        worker.set_local_level(20)
        self.assertEqual(worker.read_frame(2)[1], bytes([20]) * FRAME_BYTES)
        self.assertEqual(worker.local_playback_problem(), '')
        worker.close()
        worker.set_local_level(50)  # Closing races the control thread. It must not raise.

    def test_only_a_quietened_app_opens_the_local_player(self):
        adapter = audio_macos.MacAudioAdapter(helper='helper', supported=True, mac_version=(15, 0), app_build='1')
        with mock.patch.object(adapter, 'system_audio_permission', return_value='ready'), \
                mock.patch.object(adapter, '_worker') as worker:
            adapter.capture_program((9,), mute_local=False)
            self.assertNotIn('--local-level', worker.call_args.args[0])
            adapter.capture_program((9,), mute_local=True)
            self.assertNotIn('--local-level', worker.call_args.args[0])
            adapter.capture_program((9,), mute_local=True, local_level=0)
            self.assertEqual(worker.call_args.args[0][-2:], ['--local-level', '0'])


def node(number, name, media_class, **props):
    return {'id': number, 'type': 'PipeWire:Interface:Node', 'info': {'props': {
        'node.name': name, 'object.serial': str(number + 100), 'media.class': media_class, **props}}}


def link(source, target):
    return {'type': 'PipeWire:Interface:Link', 'info': {
        'state': 'active', 'output-node-id': source, 'input-node-id': target}}


class LinuxRouteTests(unittest.TestCase):
    APP = 'pipewire:101:music'

    def setUp(self):
        self.graph = [node(1, 'music', 'Stream/Output/Audio'), node(2, 'speakers', 'Audio/Sink'), link(1, 2)]
        self.commands = []
        self.fail = None
        self.process = mock.Mock(**{'poll.return_value': None})

    def popen(self, command, **_options):
        self.assertEqual(command[:2], ['/bin/sh', '-c'])
        self.sink = next(part for part in command if 'Audio/Sink' in part).split('"node.name": "')[1].split('"')[0]
        self.assertEqual(sum('"state.restore-props": false' in part for part in command), 2)
        self.graph.append(node(7, self.sink, 'Audio/Sink'))
        return self.process

    def run_tool(self, command, **_options):
        self.commands.append(command)
        if command[0] == 'pw-metadata' and '-d' not in command:
            self.graph[2] = link(1, 7 if command[3] == '107' else 2)
        return mock.Mock(returncode=int(command[0] == self.fail))

    def route(self, level=40):
        with self.assertNoLogs(audio_linux.LOGGER) if not self.fail else self.assertLogs(audio_linux.LOGGER):
            return audio_linux._LinuxLocalRoute(lambda: list(self.graph), (self.APP,), level,
                                                runner=self.run_tool, popen=self.popen)

    def test_level_is_set_before_the_app_moves_and_the_app_is_put_back(self):
        route = self.route()
        self.assertEqual([command[0] for command in self.commands], ['pw-cli', 'pw-metadata'])
        self.assertIn('0.40, 0.40', self.commands[0][-1])
        self.assertEqual(self.commands[1], ['pw-metadata', '1', 'target.object', '107', 'Spa:Id'])
        self.assertEqual(route.problem(), '')
        route.set_level(40)
        self.assertEqual(len(self.commands), 2)
        route.set_level(0)
        self.assertIn('mute: true', self.commands[-1][-1])
        route.close()
        route.close()
        self.assertEqual(self.commands[3:], [['pw-metadata', '-d', '1', 'target.object']])
        self.process.stdin.close.assert_called_once()
        self.process.terminate.assert_not_called()

    def test_a_level_changed_by_the_session_manager_is_put_right(self):
        route = self.route(40)
        props = dict(mute=False, channelVolumes=[.4, .4])
        self.graph[3]['info']['params'] = {'Props': [props]}
        route.set_level(40)
        self.assertEqual(len(self.commands), 2)
        for wrong in (dict(channelVolumes=[.75, .75]), dict(mute=True)):
            with self.subTest(wrong=wrong):
                self.commands.clear()
                self.graph[3]['info']['params'] = {'Props': [{**props, **wrong}]}
                route.set_level(40)
                self.assertEqual([command[0] for command in self.commands], ['pw-cli'])

    def test_an_output_the_user_chose_for_the_app_is_restored(self):
        self.graph.append({'type': 'PipeWire:Interface:Metadata', 'metadata': [
            dict(subject=1, key='target.object', type='Spa:Id', value=555)]})
        route = self.route()
        route.close()
        self.assertEqual(self.commands[-1], ['pw-metadata', '1', 'target.object', '555', 'Spa:Id'])

    def test_failure_is_reported_and_never_raised(self):
        self.fail = 'pw-metadata'
        route = self.route()
        self.assertEqual(route.problem(), LOCAL_FULL)
        self.process.stdin.close.assert_called_once()
        started = len(self.commands)
        route.set_level(10)  # Retries are spaced out, not made on every pass.
        self.assertEqual(len(self.commands), started)

    def test_a_refused_level_is_not_retried_on_every_pass(self):
        route = self.route()
        self.fail = 'pw-cli'
        self.commands.clear()
        clock = [100.]
        with mock.patch.object(audio_linux.time, 'monotonic') as now, \
                self.assertLogs(audio_linux.LOGGER):
            now.side_effect = lambda: clock[0]
            for _ in range(1200):
                clock[0] += .05
                route.set_level(10)
            self.assertLessEqual(len(self.commands), 2)
            self.fail = ''
            route.set_level(20)
        self.assertIn('0.20, 0.20', self.commands[-1][-1])

    def test_app_moved_back_by_the_user_is_reported(self):
        route = self.route()
        self.graph[2] = link(1, 2)
        self.assertEqual(route.problem(), LOCAL_FULL)

    def test_owned_child_exits_when_loopback_process_dies(self):
        shell = '/bin/sh' if os.path.exists('/bin/sh') else shutil.which('sh')
        if not shell:
            self.skipTest('POSIX sh is unavailable')
        process = subprocess.Popen(
            [shell, '-c', audio_linux.OWNED_CHILD, 'beamer-local-audio', shell, '-c', 'exit 7'],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            self.assertEqual(waiting.ended(process), 7)
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            if process.poll() is None:
                process.kill()
                process.wait(timeout=2)
        sleeping = subprocess.Popen(
            [shell, '-c', audio_linux.OWNED_CHILD, 'beamer-local-audio', 'sleep', str(10 * waiting.HANG_SECONDS)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            sleeping.stdin.close()
            self.assertEqual(waiting.ended(sleeping), 0)
        finally:
            if sleeping.poll() is None:
                sleeping.kill()
                sleeping.wait(timeout=2)

    def test_route_is_invisible_to_the_rest_of_audio_but_not_to_the_echo_guard(self):
        name = audio_linux.LOCAL_ROUTE_PREFIX + 'x'
        graph = [node(1, 'music', 'Stream/Output/Audio'), node(2, 'speakers', 'Audio/Sink'),
                 node(7, name + '.sink', 'Audio/Sink'), node(8, name + '.out', 'Stream/Output/Audio'),
                 link(1, 7), link(8, 2)]
        adapter = audio_linux.PipeWireAdapter(graph_provider=lambda: graph)
        self.assertEqual([row['id'] for row in adapter.enumerate_outputs()], ['pipewire:102:speakers'])
        self.assertEqual([row['id'] for row in adapter.enumerate_sources()], [self.APP])
        self.assertFalse(audio_linux._monitor_has_feedback(graph, 2))
        graph += [node(9, 'beamer.audio.player', 'Stream/Output/Audio'), link(9, 7)]
        self.assertTrue(audio_linux._monitor_has_feedback(graph, 2))

    def test_capture_owns_the_route_even_when_it_cannot_start(self):
        route = mock.Mock()
        adapter = audio_linux.PipeWireAdapter(graph_provider=lambda: self.graph,
                                              local_route_factory=mock.Mock(return_value=route))
        with mock.patch.object(adapter, 'request_permission', return_value='ready'):
            self.assertTrue(adapter.snapshot()['supports_local_level'])
        worker = mock.Mock()
        with mock.patch.object(adapter, '_start', side_effect=[worker, OSError()]):
            capture = adapter.capture_program((self.APP,), mute_local=True, local_level=25)
            capture.set_local_level(60)
            route.set_level.assert_called_once_with(60)
            capture.close()
            worker.close.assert_called_once()
            route.close.assert_called_once()
            with self.assertRaises(OSError):
                adapter.capture_program((self.APP,), mute_local=True)
            self.assertEqual(route.close.call_count, 2)

    def test_missing_tools_hide_the_control_but_keep_forwarding(self):
        adapter = audio_linux.PipeWireAdapter(graph_provider=lambda: self.graph)
        with mock.patch.object(adapter, 'request_permission', return_value='ready'):
            state = adapter.snapshot()
        self.assertFalse(state['supports_local_level'])
        self.assertFalse(state['supports_per_app_remote_only'])
        self.assertTrue(state['supports_per_app_routing'])
        with mock.patch.object(adapter, '_start') as start:
            self.assertIs(adapter.capture_program((self.APP,), mute_local=True), start.return_value)

    def test_a_slow_update_is_tolerated_for_discovery_but_not_for_a_live_stream(self):
        adapter = audio_linux.PipeWireAdapter(defer_setup=True)
        with mock.patch.object(audio_linux, 'flatpak_pipewire_available', return_value=True), \
                mock.patch.object(audio_linux.subprocess, 'Popen'), \
                mock.patch.object(audio_linux, 'GraphMonitor') as monitor:
            monitor.return_value._lock, monitor.return_value._objects = threading.Lock(), {}
            adapter._document()
            self.assertEqual(monitor.call_args.kwargs, dict(update_seconds=.5))
        process = mock.Mock()
        with mock.patch.object(audio_linux.os, 'set_blocking', create=True):
            self.assertEqual(audio_linux.GraphMonitor(process, None)._update_seconds, .05)

    def test_raw_pcm_option_matches_the_installed_pipewire(self):
        self.addCleanup(audio_linux._recorder_help.cache_clear)
        for text, expected in (('  --target  Set node target', ()), ('  -a, --raw  RAW mode', ('--raw',))):
            audio_linux._recorder_help.cache_clear()
            with mock.patch.object(audio_linux.subprocess, 'run', return_value=mock.Mock(stdout=text)):
                self.assertEqual(audio_linux._raw_options(), expected)


class PageModelTests(unittest.TestCase):
    def model(self, platform='linux', **status):
        fixture = AudioFixture(platform=platform)
        fixture.settings['audio_follow'] = audio_product.set_local_mix(
            dict(local_route=PEER), shared_here_volume=30)
        fixture.switch_model.update(status)
        return audio_switch_model(fixture.settings, fixture, platform), fixture

    def test_every_platform_offers_the_same_control(self):
        for platform in ('macos', 'windows', 'linux'):
            with self.subTest(platform=platform):
                fixture = AudioFixture(platform=platform)
                fixture.switch_model['capabilities']['supports_per_app_remote_only'] = True
                fixture.settings['audio_follow'] = audio_product.set_local_mix(
                    dict(local_route=PEER), shared_here_volume=30)
                row = audio_switch_model(fixture.settings, fixture, platform).local_row
                self.assertTrue(row.can_mute_here and row.can_set_level_here)
                self.assertEqual((row.volume_here, row.here_note), (30, ''))
        with mock.patch.object(feature_flags, 'AUDIO_LOCAL_LEVEL_ENABLED', False):
            row = self.model()[0].local_row
            self.assertFalse(row.can_mute_here or row.can_set_level_here)
            self.assertEqual(row.volume_here, 100)

    def test_a_level_that_cannot_be_applied_is_explained_on_the_page(self):
        for problem in (LOCAL_SILENT, LOCAL_FULL):
            self.assertEqual(self.model(local_playback_problem=problem)[0].local_row.here_note, LOCAL_PROBLEM[problem])

    def test_hidden_addresses_stay_hidden_in_every_spoken_and_visible_label(self):
        _, fixture = self.model(local_playback_problem=LOCAL_FULL)
        fixture.settings.update(hide_addresses=True, name='192.0.2.41')
        fixture.settings['peers'][0].update(name='studio.example.net', host='192.0.2.42')
        fixture.switch_model['peer_links'][PEER]['connected'] = False
        model = audio_switch_model(fixture.settings, fixture, 'linux')
        for row in (model.local_row, *model.peer_rows, *model.programme_rows):
            seen = [getattr(row, field) for field in dir(row) if not field.startswith('_')]
            for secret in ('192.0.2.4', 'studio.example'):
                with self.subTest(row=row.id, secret=secret):
                    self.assertNotIn(secret, repr(seen))


if __name__ == '__main__':
    unittest.main()
