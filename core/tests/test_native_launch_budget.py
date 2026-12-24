import types
import unittest
from unittest.mock import Mock, patch

from core import audio_product
from core.audio_macos import MacAudioAdapter
from core.audio_programmes import ProgrammeCapture
from core.audio_service import AudioService
from core.tests.audio_page_fixture import PEER

OUTPUT = dict(id='phones', name='Headphones', available=True, default=True, input_streams=0)
SOURCE = dict(id='4242', app_id='macos:com.example.Player', name='Player', audio=True,
              window=True, capture=True, available=True)


class PreflightLaunchBudgetTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.launches = []
        self.state = b'ready\n'
        for active in (
                patch('core.audio_macos.time.monotonic', side_effect=lambda: self.now),
                patch('core.audio_macos.subprocess.run', side_effect=self._run)):
            active.start()
            self.addCleanup(active.stop)
        self.adapter = MacAudioAdapter('/synthetic/beamer-audio', supported=True, mac_version=(15, 0))
        self.adapter.enumerate_outputs = lambda: [dict(OUTPUT)]

    def _run(self, command, **_options):
        self.launches.append(command[1])
        return Mock(stdout=self.state, returncode=0)

    def poll(self, seconds, step, *roles):
        end = self.now + seconds
        while self.now < end:
            for role in roles:
                state = self.adapter.snapshot_automatic(role)
            self.now += step
        return state

    def test_ten_idle_minutes_with_standalone_audio_back_off(self):
        for state in (b'ready\n', b'denied\n'):
            with self.subTest(state=state):
                self.adapter.invalidate_permission_cache()
                self.launches.clear()
                self.state = state
                self.poll(600, 2.0, 'standalone')
                self.assertLessEqual(len(self.launches), 25)

    def test_ten_minutes_of_active_audio_back_off_each_permission(self):
        self.poll(600, .5, 'controller', 'controlled')
        for command in ('mic-preflight', 'system-audio-preflight'):
            self.assertLessEqual(self.launches.count(command), 25)

    def test_background_polls_notice_a_change_within_thirty_seconds_then_check_quickly_again(self):
        self.poll(600, 2.0, 'standalone')
        self.state = b'denied\n'
        self.assertEqual(self.poll(32, 2.0, 'standalone')['automatic_permission'], 'denied')
        self.launches.clear()
        self.state = b'ready\n'
        self.assertEqual(self.poll(34, 2.0, 'standalone')['automatic_permission'], 'ready')

    def test_a_viewed_permission_stays_two_seconds_fresh_and_feeds_the_background(self):
        self.poll(600, 2.0, 'standalone')
        self.state = b'denied\n'
        self.now += 2.0
        self.assertEqual(self.adapter.system_audio_permission(), 'denied')
        self.assertEqual(self.adapter.snapshot_automatic('standalone')['automatic_permission'], 'denied')

    def test_a_request_is_followed_by_a_fresh_background_check(self):
        self.state = b'not_determined\n'
        self.poll(600, 2.0, 'standalone')
        self.state = b'ready\n'
        with patch.object(self.adapter, '_worker'):
            self.adapter.request_automatic_permission('send', '')
        self.assertEqual(self.adapter.snapshot_automatic('standalone')['automatic_permission'], 'ready')

    def test_a_recheck_notices_a_change_at_once_and_costs_one_launch(self):
        self.poll(600, 2.0, 'standalone', 'controller')
        self.state = b'denied\n'
        self.launches.clear()
        self.adapter.recheck_permissions()
        for role, key in (('standalone', 'automatic_permission'), ('controller', 'mic_permission')):
            self.assertEqual(self.adapter.snapshot_automatic(role)[key], 'denied')
        self.assertEqual(sorted(self.launches), ['mic-preflight', 'system-audio-preflight'])

    def test_rechecks_every_minute_with_nothing_changed_add_one_launch_each(self):
        self.poll(600, 2.0, 'standalone')
        self.launches.clear()
        for _minute in range(10):
            self.adapter.recheck_permissions()
            self.poll(60, 2.0, 'standalone')
        self.assertLessEqual(len(self.launches), 30)

    def test_rechecks_in_a_burst_keep_the_two_second_limit(self):
        self.poll(600, 2.0, 'standalone')
        self.launches.clear()
        for _call in range(100):
            self.adapter.recheck_permissions()
            self.poll(.1, .1, 'standalone')
        self.assertLessEqual(len(self.launches), 6)


class StartingSoundTests(unittest.TestCase):
    def setUp(self):
        self.adapter = Mock(spec=['snapshot', 'recheck_permissions'])
        self.adapter.snapshot.return_value = dict(outputs=[])
        self.service = AudioService(platform='macos', adapter=self.adapter, feature_enabled=True)
        self.addCleanup(self.service.close)
        self.service.stop.set()
        self.service.enabled = True
        self.service._refresh_snapshot(active=False)
        self.adapter.recheck_permissions.reset_mock()

    def checks(self, times=20):
        self.adapter.recheck_permissions.reset_mock()
        for _pass in range(times):
            self.service._refresh_snapshot(active=True)
        return self.adapter.recheck_permissions.call_count

    def test_idle_passes_ask_for_no_recheck(self):
        self.assertEqual(self.checks(), 0)

    def test_each_start_of_the_microphone_or_shared_sound_asks_once(self):
        self.service.raw = dict(self.service.raw, mic_enabled=True)
        self.assertEqual(self.checks(), 1)
        self.service.product.standalone_send_peers = {PEER}
        self.assertEqual(self.checks(), 1)
        self.service.product._paused = True
        self.assertEqual(self.checks(), 0)
        self.service.product._paused = False
        self.assertEqual(self.checks(), 1)

    def test_each_visit_asks_once(self):
        for route in (1, 2):
            visit = (('link', object(), route, 'controller'), None)
            with patch.object(self.service, '_automatic', visit), \
                    patch.object(self.service, '_refresh_automatic_endpoints'):
                self.assertEqual(self.checks(), 1)
        self.assertEqual(self.checks(), 0)


class ProgrammeReopenBudgetTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.opens = []
        self.source = dict(SOURCE)
        active = patch('core.audio_programmes.time.monotonic', side_effect=lambda: self.now)
        active.start()
        self.addCleanup(active.stop)
        adapter = types.SimpleNamespace(enumerate_sources=lambda: [dict(self.source)], capture_program=self._open)
        self.mix = ProgrammeCapture(adapter, 'macos', PEER,
                                    audio_product.set_local_mix(dict(local_route=PEER)))
        self.addCleanup(self.mix.close)
        self.mix.pump = Mock()

    def _open(self, ids, **_options):
        self.opens.append(self.now)
        return Mock()

    def drop(self):
        for name in tuple(self.mix.inputs):
            self.mix._failed(name, EOFError('gone'))

    def test_an_app_that_never_opens_is_still_retried_after_a_day(self):
        def refuse(ids, **_options):
            self.opens.append(self.now)
            raise OSError('synthetic refusal')
        self.mix.adapter.capture_program = refuse
        for _attempt in range(24 * 60 * 2):
            self.mix.refresh()
            self.now += 30
        self.assertEqual(len(self.opens), 24 * 60 * 2)

    def poll(self, seconds, *, dying):
        end = self.now + seconds
        while self.now < end:
            self.mix.refresh()
            if dying:
                self.drop()
            self.now += .5

    def test_a_tap_that_dies_after_opening_backs_off(self):
        self.poll(60, dying=True)
        self.assertLessEqual(len(self.opens), 8)
        self.assertGreaterEqual(len(self.opens), 4)
        self.opens.clear()
        self.poll(300, dying=True)
        self.assertLessEqual(len(self.opens), 11)

    def test_one_drop_reopens_on_the_next_pass(self):
        self.mix.refresh()
        self.drop()
        self.now += .5
        self.mix.refresh()
        self.assertEqual(self.opens, [1000.0, 1000.5])

    def test_a_steady_minute_or_a_new_process_clears_the_back_off(self):
        self.poll(60, dying=True)
        self.poll(60, dying=False)
        self.opens.clear()
        self.drop()
        self.poll(1, dying=False)
        self.assertEqual(len(self.opens), 1)
        self.poll(20, dying=True)
        self.opens.clear()
        self.source['id'] = '4343'
        self.mix.refresh()
        self.assertEqual(len(self.opens), 1)


if __name__ == '__main__':
    unittest.main()
