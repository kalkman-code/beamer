"""The reported endpoint is successful native submission, including worker cost."""

import time
import sys
import threading
from collections import deque
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core.audio_engine import AudioMixer, OutputLead
from core.audio_runtime import PlaybackHub, SendStream, _output_lead
from core.tests import test_audio_security, waiting
from core import audio_runtime


class SyntheticCodec:
    def encode(self, pcm):
        return bytes(60)

    def decode(self, payload):
        return bytes(1920)

    def close(self):
        pass


class SyntheticMixer(AudioMixer):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault('decoder_factory', SyntheticCodec)
        super().__init__(*args, **kwargs)


class MacRealtimePolicyTests(unittest.TestCase):
    def test_scoped_activity_matches_the_app_and_preserves_idle_sleep(self):
        info, token = Mock(), object()
        info.beginActivityWithOptions_reason_.return_value = token
        foundation = SimpleNamespace(NSProcessInfo=Mock(processInfo=Mock(return_value=info)),
            NSActivityLatencyCritical=0xFF00000000, NSActivityUserInitiatedAllowingIdleSystemSleep=0xEFFFFF)
        with patch.dict(sys.modules, Foundation=foundation):
            close = audio_runtime._mac_audio_activity()
        options, reason = info.beginActivityWithOptions_reason_.call_args.args
        self.assertEqual(options, 0xFF00EFFFFF)
        self.assertFalse(options & (1 << 20))
        self.assertTrue(reason)
        info.endActivity_.assert_not_called()
        close()
        info.endActivity_.assert_called_once_with(token)

    def library(self, *, result=0, timebase_result=0):
        library = Mock()
        def timebase(pointer):
            pointer._obj.numer, pointer._obj.denom = 125, 3
            return timebase_result
        library.mach_timebase_info.side_effect = timebase
        library.pthread_self.return_value = 42
        library.pthread_mach_thread_np.return_value = 77
        library.thread_policy_set.return_value = result
        return library

    def test_deadline_policy_uses_absolute_ticks_and_the_calling_pthread(self):
        library = self.library()
        with patch('core.audio_runtime.ctypes.CDLL', return_value=library):
            self.assertEqual(audio_runtime._request_mac_audio_realtime(), (True, ''))
        library.pthread_mach_thread_np.assert_called_once_with(42)
        thread, flavor, policy, count = library.thread_policy_set.call_args.args
        self.assertEqual((thread, flavor, tuple(policy), count),
                         (77, 2, (240000, 48000, 120000, 1), 4))
        library.mach_port_deallocate.assert_not_called()

    def test_refused_deadline_policy_preserves_the_kernel_error(self):
        with patch('core.audio_runtime.ctypes.CDLL', return_value=self.library(result=5)):
            self.assertEqual(audio_runtime._request_mac_audio_realtime(),
                             (False, 'thread_policy_set returned 5'))

    def test_unavailable_api_and_bad_timebase_do_not_apply_a_policy(self):
        with patch('core.audio_runtime.ctypes.CDLL', side_effect=OSError('unavailable')):
            self.assertEqual(audio_runtime._request_mac_audio_realtime(), (False, 'unavailable'))
        library = self.library(timebase_result=5)
        with patch('core.audio_runtime.ctypes.CDLL', return_value=library):
            active, error = audio_runtime._request_mac_audio_realtime()
        self.assertFalse(active)
        self.assertIn('mach_timebase_info returned 5', error)
        library.thread_policy_set.assert_not_called()


class MacAbsoluteWaitTests(unittest.TestCase):
    def timer(self):
        library = Mock()
        def timebase(pointer):
            pointer._obj.numer, pointer._obj.denom = 125, 3
            return 0
        library.mach_timebase_info.side_effect = timebase
        library.mach_absolute_time.return_value = 100
        library.mach_wait_until.return_value = 0
        stop = threading.Event()
        with patch('core.audio_runtime.ctypes.CDLL', return_value=library):
            wait = audio_runtime._mac_audio_wait(stop)
        return library, stop, wait

    def test_absolute_wake_uses_mach_ticks_without_a_condition_wait(self):
        library, stop, wait = self.timer()
        with patch.object(stop, 'wait', side_effect=AssertionError('condition wait used')):
            self.assertFalse(wait(.002))
        library.mach_wait_until.assert_called_once_with(48100)

    def test_stop_and_catchup_never_block_and_stop_is_rechecked_after_wake(self):
        library, stop, wait = self.timer()
        self.assertFalse(wait(0))
        library.mach_wait_until.assert_not_called()
        library.mach_wait_until.side_effect = lambda deadline: (stop.set() or 0)
        self.assertTrue(wait(.002))
        library.mach_wait_until.reset_mock()
        self.assertTrue(wait(.002))
        library.mach_wait_until.assert_not_called()

    def test_interrupted_wake_continues_and_other_kernel_errors_are_reported(self):
        library, stop, wait = self.timer()
        library.mach_wait_until.return_value = 14
        self.assertFalse(wait(.002))
        library.mach_wait_until.return_value = 4
        with self.assertRaisesRegex(OSError, 'mach_wait_until returned 4'):
            wait(.002)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(patch('core.audio_runtime.AudioMixer', SyntheticMixer))
        self.mac_realtime = self.enterContext(patch('core.audio_runtime._request_mac_audio_realtime',
                                                    return_value=(True, ''), create=True))
        self.mac_wait = self.enterContext(patch('core.audio_runtime._mac_audio_wait',
                                                side_effect=lambda stop: stop.wait, create=True))
        self.activity_end = Mock()
        self.mac_activity = self.enterContext(patch('core.audio_runtime._mac_audio_activity',
                                                   return_value=self.activity_end))

    def test_mac_switch_can_change_unity_gain_while_follow_keeps_the_native_sender(self):
        from core.audio_macos import NativeAudioWorker
        from core.audio_wire import AudioChannel
        capture = Mock(spec=NativeAudioWorker, capture_gated=True)
        channel = Mock(spec=AudioChannel, kind='playback')
        with patch('core.audio_runtime.sys.platform', 'darwin'), \
                patch('core.audio_native_sender.NativeMacSender') as native:
            switch = SendStream(channel, Mock(), capture, self.fail, start=False, live_gain=True)
            self.assertIsNone(switch.native_sender)
            self.assertIsInstance(switch.codec, SyntheticCodec)
            follow = SendStream(channel, Mock(), capture, self.fail, start=False)
            self.assertIs(follow.native_sender, native.return_value)
            native.assert_called_once()

    def test_mac_playback_requests_deadline_scheduling_before_wait(self):
        hub = PlaybackHub(None, self.fail, start=False)
        def stopped(timeout):
            self.mac_realtime.assert_called_once_with()
            self.mac_wait.assert_called_once_with(hub.stop)
            self.mac_activity.assert_called_once_with()
            return True
        with patch('core.audio_runtime.sys.platform', 'darwin'), \
                patch('core.audio_runtime._request_mac_audio_qos', return_value=(True, '')), \
                patch.object(hub.stop, 'wait', side_effect=stopped):
            hub._run()
        self.assertTrue(hub.audio_scheduling)
        self.activity_end.assert_called_once_with()

    def test_refused_mac_deadline_scheduling_is_reported_without_stopping_playback(self):
        hub = PlaybackHub(None, self.fail, start=False)
        self.mac_realtime.return_value = False, 'thread_policy_set returned 5'
        with patch('core.audio_runtime.sys.platform', 'darwin'), \
                patch('core.audio_runtime._request_mac_audio_qos', return_value=(True, '')), \
                patch.object(hub.stop, 'wait', return_value=True) as wait:
            hub._run()
        wait.assert_called_once()
        self.assertFalse(hub.audio_scheduling)
        self.assertIn('thread_policy_set returned 5', hub.audio_scheduling_error)

    def test_non_mac_playback_does_not_request_mach_scheduling(self):
        hub = PlaybackHub(None, self.fail, start=False)
        with patch('core.audio_runtime.sys.platform', 'linux'), \
                patch.object(hub.stop, 'wait', return_value=True):
            hub._run()
        self.mac_realtime.assert_not_called()
        self.mac_wait.assert_not_called()
        self.mac_activity.assert_not_called()

    def test_unavailable_mac_timer_reports_fallback_and_keeps_stop_responsive(self):
        hub = PlaybackHub(None, self.fail, start=False)
        self.mac_wait.side_effect = OSError('synthetic timer unavailable')
        with patch('core.audio_runtime.sys.platform', 'darwin'), \
                patch('core.audio_runtime._request_mac_audio_qos', return_value=(True, '')), \
                patch.object(hub.stop, 'wait', return_value=True) as wait:
            hub._run()
        wait.assert_called_once()
        self.assertFalse(hub.audio_scheduling)
        self.assertIn('synthetic timer unavailable', hub.audio_scheduling_error)

    def test_mac_activity_is_released_after_render_failure(self):
        failures = []
        hub = PlaybackHub(None, failures.append, start=False)
        with patch('core.audio_runtime.sys.platform', 'darwin'), \
                patch('core.audio_runtime._request_mac_audio_qos', return_value=(True, '')), \
                patch.object(hub.stop, 'wait', return_value=False), \
                patch.object(hub.mixer, 'render', side_effect=OSError('synthetic render failure')), \
                self.assertLogs('core.audio_runtime', level='ERROR'):
            hub._run()
        self.activity_end.assert_called_once_with()
        self.assertEqual(failures, [None])

    def test_mac_activity_failure_is_reported_without_importing_a_gui(self):
        hub = PlaybackHub(None, self.fail, start=False)
        self.mac_activity.side_effect = ImportError('synthetic Foundation unavailable')
        with patch('core.audio_runtime.sys.platform', 'darwin'), \
                patch('core.audio_runtime._request_mac_audio_qos', return_value=(True, '')), \
                patch.object(hub.stop, 'wait', return_value=True):
            hub._run()
        self.assertFalse(hub.audio_scheduling)
        self.assertIn('synthetic Foundation unavailable', hub.audio_scheduling_error)
        self.activity_end.assert_not_called()

    def test_mac_activity_release_failure_reaches_playback_failure_callback(self):
        failures = []
        hub = PlaybackHub(None, failures.append, start=False)
        self.activity_end.side_effect = RuntimeError('synthetic activity release failure')
        with patch('core.audio_runtime.sys.platform', 'darwin'), \
                patch('core.audio_runtime._request_mac_audio_qos', return_value=(True, '')), \
                patch.object(hub.stop, 'wait', return_value=True), \
                self.assertLogs('core.audio_runtime', level='ERROR'):
            hub._run()
        self.assertEqual(failures, [None])

    def test_coarse_wakes_drain_due_audio_before_waiting_again(self):
        now = [1.0]
        waits, deadlines, failures = [], [], []
        total = 100

        class Channel:
            epoch = 1
            seq = 0

            def receive(self, sock):
                if self.seq == total or 1.0 + self.seq * .01 > now[0] + 1e-9:
                    raise BlockingIOError()
                seq = self.seq
                self.seq += 1
                return seq, seq * 480, (seq + 1) * 10_000_000, b'x'

            def revoke(self):
                pass

        class Player:
            def write_frame(self, pcm, deadline):
                deadlines.append((now[0], deadline / 1e9))
                now[0] += .0005
                return True

            def close(self):
                pass

        channel = Channel()
        hub = PlaybackHub(Player(), failures.append, start=False)
        self.addCleanup(hub.close)
        hub.add('source', channel, Mock())

        def wait(timeout):
            waits.append(timeout)
            if now[0] >= 2.1:
                return True
            # A positive 2 ms wait can be coalesced past a 10 ms audio period.
            if timeout > 0:
                now[0] += .016
            if len(waits) > 1000:
                self.fail('catch-up did not return to a timed wait')
            return False

        with patch.object(hub.stop, 'wait', side_effect=wait), \
                patch('core.audio_runtime._output_lead', side_effect=lambda: OutputLead(.020, .050)), \
                patch('core.audio_runtime.time.monotonic', side_effect=lambda: now[0]), \
                patch('core.audio_runtime.time.monotonic_ns', side_effect=lambda: round(now[0] * 1e9)), \
                patch('core.audio_runtime._request_mac_audio_qos', return_value=(True, '')):
            hub._run()
        state = hub.mixer.stats('source')
        self.assertEqual(failures, [])
        self.assertEqual(channel.seq, total)
        self.assertEqual(state['shed'], 0, 'overdue playable frames must drain before another wait')
        self.assertEqual(state['played'], total)
        self.assertIn(0, waits)
        self.assertTrue(all(0 < deadline - at <= .060 for at, deadline in deadlines))
        self.assertTrue(all(0 <= timeout <= .002 for timeout in waits))

    def test_receive_pause_cannot_supply_an_expired_render_clock(self):
        now = [1.0]
        hub = PlaybackHub(Mock(), self.fail, start=False)
        class Channel:
            def receive(self, sock):
                now[0] += .040
                raise BlockingIOError()
            def revoke(self):
                pass
        hub.add('source', Channel(), Mock())
        supplied = []
        with patch.object(hub.stop, 'wait', side_effect=(False, True)), \
                patch('core.audio_runtime.time.monotonic', side_effect=lambda: now[0]), \
                patch.object(hub.mixer, 'render', side_effect=lambda at, **kw: supplied.append(at)):
            hub._run()
        self.assertEqual(supplied, [1.040])
        hub.close()

    def test_mac_native_deadline_keeps_50ms_reserve_across_measured_late_wakes(self):
        for lateness, shed in ((.014, 0), (.030, 0), (.044, 0), (.046, 0),
                               (.0575, 0), (.060, 0), (.061, 1)):
            with self.subTest(lateness=lateness):
                player = Mock()
                hub = PlaybackHub(player, self.fail, start=False)
                self.addCleanup(hub.close)
                channel = Mock()
                channel.receive.side_effect = BlockingIOError()
                hub.add('source', channel, Mock())
                for seq in range(5):
                    hub.mixer.push('source', (seq, seq * 480, seq * 10_000_000, b'x'), seq * .01)
                due = hub.mixer._next_tick
                # The settled Chrome trace woke 57.5 ms late with seven frames queued.
                now = due + lateness
                with patch('core.audio_runtime.sys.platform', 'darwin'), \
                        patch.object(hub.stop, 'wait', side_effect=(False, True)), \
                        patch('core.audio_runtime.time.monotonic', return_value=now), \
                        patch('core.audio_runtime._request_mac_audio_qos', return_value=(True, '')):
                    hub._run()
                player.write_frame.assert_called_once()
                deadline = player.write_frame.call_args.args[1] / 1e9
                self.assertGreaterEqual(deadline - now, .050 - 1e-9)
                self.assertLessEqual(deadline - now, .120)
                self.assertEqual(hub.mixer.stats('source')['shed'], shed)

    def test_mac_native_reserve_preserves_the_other_platform_policies(self):
        for platform, expected in (('darwin', (.080, .110)),
                                   ('linux', (.020, .050)), ('win32', (.040, .040))):
            with self.subTest(platform=platform), patch('core.audio_runtime.sys.platform', platform):
                lead = _output_lead()
                self.assertEqual((lead.base, lead.cap), expected)
                hub = PlaybackHub(Mock(), self.fail, start=False)
                self.addCleanup(hub.close)
                self.assertEqual(hub.mixer.spare_frames, 4 if platform == 'darwin' else 3)
                hub.add('source', Mock(), Mock())
                self.assertEqual(hub.mixer.stats('source')['delay_ms'], 40)
                hub.add('wifi', Mock(), Mock(), wifi_with_awdl=True)
                self.assertEqual(hub.mixer.stats('wifi')['delay_ms'], 140 if platform == 'darwin' else 40)

    def test_mac_receiver_keeps_enough_jitter_reserve_for_recurring_delivery_bursts(self):
        with patch('core.audio_runtime.sys.platform', 'darwin'):
            hub = PlaybackHub(Mock(), self.fail, start=False)
            hub.add('source', Mock(), Mock(), wifi_with_awdl=True)
        self.addCleanup(hub.close)
        # Windows sent every 10 ms. Mac arrivals stopped for up to 142 ms
        # before the waiting datagrams arrived together.
        arrivals = list(range(2000))
        for first, delivered_at in ((65, 79), (1558, 1572)):
            arrivals[first:delivered_at] = [delivered_at] * (delivered_at - first)
        seq = 0
        for tick in range(10000):
            for _ in range(4):
                if seq == len(arrivals) or arrivals[seq] * 5 > tick:
                    break
                hub.mixer.push('source', (seq, seq * 480, seq * 10_000_000, b'x'), tick * .002)
                seq += 1
            hub.mixer.render(tick * .002, max_lateness=.030)
        state = hub.mixer.stats('source')
        self.assertGreaterEqual(state['played'], 1960)
        self.assertLess((state['buffer_holds'] + state['missing'] + state['shed']) / state['received'], .003)
        hub.mixer.render(21.)
        hub.mixer.push('source', (2000, 2000 * 480, 20_000_000_000, b'x'), 21.)
        self.assertEqual(hub.mixer.stats('source')['resets'], 1)
        self.assertAlmostEqual(hub.mixer.sources['source'].ready_at, 21.140)

    def test_mac_receiver_starts_when_a_burst_fills_its_contiguous_reserve(self):
        with patch('core.audio_runtime.sys.platform', 'darwin'):
            hub = PlaybackHub(Mock(), self.fail, start=False)
            hub.add('source', Mock(), Mock(), wifi_with_awdl=True)
        self.addCleanup(hub.close)
        # The PC sent at 10 ms cadence, but the first eight packets arrived
        # within 4.5 ms. The Mac had 15 contiguous frames by about 74 ms.
        arrivals_ms = [0, 0, 0, 0, 2, 2, 2, 4]
        arrivals_ms.extend(seq * 10 - 66 for seq in range(8, 2021))
        seq = 0
        residence_ms = []
        first_queue = None
        for now_ms in range(0, 20_000, 2):
            now = now_ms / 1000
            for _ in range(4):
                if seq == len(arrivals_ms) or arrivals_ms[seq] > now_ms:
                    break
                hub.mixer.push('source', (seq, seq * 480, seq * 10_000_000, b'x'), now)
                seq += 1
            if hub.mixer.render(now, max_lateness=.030) is not None:
                frame, = hub.mixer.last_render
                self.assertTrue(frame.valid)
                if not residence_ms:
                    self.assertEqual(frame.seq, 0)
                    first_queue = hub.mixer.stats('source')['queued']
                residence_ms.append(now_ms - arrivals_ms[frame.seq])
        self.assertGreaterEqual(len(residence_ms), 1960)
        self.assertLess(sorted(residence_ms)[int(len(residence_ms) * .95)], 200)
        self.assertEqual((residence_ms[0], first_queue), (74, 14))
        state = hub.mixer.stats('source')
        self.assertEqual((state['buffer_holds'], state['shed'], state['plc']), (0, 0, 0))
        self.assertEqual(state['delay_ms'], 140)

    def test_mac_startup_prefill_leaves_playing_mixers_next_slot_intact(self):
        mixer = SyntheticMixer()
        self.addCleanup(mixer.close)
        mixer.add_source('playing', delay=.040)
        for seq in range(4):
            mixer.push('playing', (seq, seq * 480, seq * 10_000_000, b'x'), seq * .010)
        self.assertIsNotNone(mixer.render(.040))
        self.assertTrue(mixer.skip_slot())

        mixer.add_source('starting', reserve_frames=14)
        for seq in range(17):
            mixer.push('starting', (seq, seq * 480, seq * 10_000_000, b'x'), .051)
        self.assertIsNone(mixer.render(.051), 'a new source moved the pending output slot')
        self.assertIsNotNone(mixer.render(.060))
        self.assertEqual(mixer.last_deadline, .060)
        self.assertEqual({frame.source_id for frame in mixer.last_render}, {'playing', 'starting'})

    def test_mac_startup_prefill_waits_for_reordered_frame(self):
        mixer = SyntheticMixer()
        self.addCleanup(mixer.close)
        mixer.add_source('source', reserve_frames=14)
        for seq in (0, *range(2, 18)):
            mixer.push('source', (seq, seq * 480, seq * 10_000_000, b'x'), .002)
        self.assertIsNone(mixer.render(.020))
        mixer.push('source', (1, 480, 10_000_000, b'x'), .020)
        self.assertIsNotNone(mixer.render(.020))
        self.assertEqual(mixer.last_render[0].seq, 0)
        self.assertEqual(mixer.stats('source')['queued'], 17)

    def test_observation_does_not_acquire_playback_lock_or_expose_mutable_status(self):
        hub = PlaybackHub(Mock(), self.fail, start=False)
        channel = Mock()
        channel.receive.side_effect = BlockingIOError()
        hub.add('source', channel, Mock())
        with patch.object(hub.stop, 'wait', side_effect=(False, True)):
            hub._run()
        class ForbiddenLock:
            def __enter__(self):
                raise AssertionError('observer acquired playback lock')
        lock, hub.lock = hub.lock, ForbiddenLock()
        try:
            first = hub.observation()
            first['sources']['source']['received'] = -1
            self.assertEqual(hub.observation()['sources']['source']['received'], 0)
        finally:
            hub.lock = lock
            hub.close()

    def test_render_pause_records_fresh_admission_clock_without_extending_deadline(self):
        now = [1.0]
        player = Mock()
        hub = PlaybackHub(player, self.fail, start=False)
        hub.mixer._next_tick = 1.0
        hub.mixer.last_deadline = 1.0
        def rendered(at, **kwargs):
            now[0] += .100
            return bytes(1920)
        player.write_frame.side_effect = lambda pcm, deadline: deadline > round(now[0] * 1e9)
        with patch.object(hub.stop, 'wait', side_effect=(False, True)), \
                patch('core.audio_runtime.time.monotonic', side_effect=lambda: now[0]), \
                patch.object(hub.mixer, 'render', side_effect=rendered):
            hub._run()
        self.assertEqual(hub.pre_admission_clock, 1.100)
        lead = .040 if sys.platform == 'win32' else (.080 if sys.platform == 'darwin' else .020)
        deadline = round((1.0 + lead) * 1e9)
        player.write_frame.assert_called_once_with(bytes(1920), deadline)
        self.assertEqual((hub.rendered, hub.submitted, hub.dropped), (1, 0, 1))
        hub.close()

    def test_observer_retries_when_playback_advances_between_history_copies(self):
        copied, resume = threading.Event(), threading.Event()
        case = self
        class PausedHistory(deque):
            paused = False
            def copy(self):
                result = super().copy()
                if not self.paused:
                    self.paused = True
                    copied.set()
                    case.assertTrue(resume.wait(1))
                return result
        player = Mock()
        hub = PlaybackHub(player, self.fail, start=False)
        self.addCleanup(hub.close)
        channel = Mock()
        channel.receive.side_effect = BlockingIOError()
        hub.add('source', channel, Mock())
        hub.mixer.push('source', (0, 0, 1_000_000_000, b'opus'), 1.0)
        hub.received_at[('source', 0)] = 1.0
        hub.latencies = PausedHistory(maxlen=6000)
        observed, errors = [], []
        def collect():
            try:
                observed.append(hub.observation(measurements=True))
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=collect, name='synthetic-audio-observer')
        thread.start()
        try:
            self.assertTrue(waiting.happened(copied))
            with patch.object(hub.stop, 'wait', side_effect=(False, True)), \
                    patch('core.audio_runtime.time.monotonic', return_value=1.04), \
                    patch('core.audio_runtime.time.monotonic_ns', return_value=1_040_000_000):
                hub._run()
        finally:
            resume.set()
            waiting.ended(thread)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(observed[0]['latency_count'], 1)
        self.assertEqual(len(observed[0]['latencies']), 1)
        self.assertAlmostEqual(observed[0]['latencies'][0], 40.0)
        self.assertEqual(observed[0]['submission_count'], len(observed[0]['submissions']))
        self.assertEqual(observed[0]['rendered'], observed[0]['submitted'] + observed[0]['dropped'])

    def sender_scheduling(self, library, platform='darwin'):
        observed = []
        worker = SendStream(Mock(), Mock(), Mock(), self.fail, start=False)
        def read(timeout):
            observed.append((threading.get_ident(), worker.audio_scheduling,
                             worker.audio_scheduling_error))
            worker.stop.set()
            return 0, bytes(1920)
        worker.capture.read_frame.side_effect = read
        with patch('core.audio_runtime.sys.platform', platform), \
                patch('core.audio_runtime.ctypes.CDLL', **library) as load:
            worker.start()
            waiting.ended(worker.thread)
        self.assertFalse(worker.thread.is_alive())
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0][0], worker.thread.ident)
        self.assertFalse(worker.error)
        worker.close()
        return observed[0], load

    def test_sender_requests_interactive_qos_on_its_own_thread_before_capture(self):
        library = Mock()
        library.pthread_set_qos_class_self_np.return_value = 0
        observed, load = self.sender_scheduling(dict(return_value=library))
        library.pthread_set_qos_class_self_np.assert_called_once_with(0x21, 0)
        load.assert_called_once_with('/usr/lib/libSystem.B.dylib')
        self.assertEqual(observed[1:], (True, ''))

    def test_sender_continues_capture_when_qos_request_is_refused(self):
        library = Mock()
        library.pthread_set_qos_class_self_np.return_value = 1
        observed, _ = self.sender_scheduling(dict(return_value=library))
        self.assertFalse(observed[1])
        self.assertIn('1', observed[2])

    def test_sender_continues_capture_when_qos_api_is_unavailable(self):
        observed, _ = self.sender_scheduling(dict(side_effect=OSError('unavailable')))
        self.assertEqual(observed[1:], (False, 'unavailable'))

    def test_non_mac_sender_does_not_load_mac_qos_api(self):
        observed, load = self.sender_scheduling({}, platform='linux')
        load.assert_not_called()
        self.assertEqual(observed[1:], (False, ''))

    def test_mixer_registers_audio_scheduling_before_poll_and_releases_on_stop(self):
        hub = PlaybackHub(None, self.fail, start=False)
        with patch('core.audio_runtime.WindowsAudioTask', create=True) as scheduling:
            def stopped(timeout):
                scheduling.assert_called_once_with()
                scheduling.return_value.close.assert_not_called()
                return True
            with patch.object(hub.stop, 'wait', side_effect=stopped):
                hub._run()
            scheduling.return_value.close.assert_called_once_with()

    def test_mixer_releases_audio_scheduling_after_render_failure(self):
        hub = PlaybackHub(None, lambda peer: None, start=False)
        with patch('core.audio_runtime.WindowsAudioTask', create=True) as scheduling, \
                patch.object(hub.stop, 'wait', return_value=False), \
                patch.object(hub.mixer, 'render', side_effect=OSError('synthetic failure')), \
                self.assertLogs('core.audio_runtime', level='ERROR'):
            hub._run()
        scheduling.return_value.close.assert_called_once_with()

    def test_scheduling_release_failure_reaches_playback_failure_callback(self):
        failures = []
        hub = PlaybackHub(None, failures.append, start=False)
        with patch('core.audio_runtime.WindowsAudioTask') as scheduling, \
                patch.object(hub.stop, 'wait', return_value=True), \
                self.assertLogs('core.audio_runtime', level='ERROR'):
            scheduling.return_value.close.side_effect = OSError('synthetic release failure')
            hub._run()
        self.assertEqual(failures, [None])
        self.assertFalse(hub.audio_scheduling_released)

    def test_windows_timer_request_precedes_wait_and_is_balanced_on_stop(self):
        timer = Mock()
        timer.timeBeginPeriod.return_value = 0
        hub = PlaybackHub(None, self.fail, start=False)
        def stopped(timeout):
            timer.timeBeginPeriod.assert_called_once_with(1)
            timer.timeEndPeriod.assert_not_called()
            return True
        with patch('sys.platform', 'win32'), patch('ctypes.WinDLL', return_value=timer, create=True), \
                patch.object(hub.stop, 'wait', side_effect=stopped):
            hub._run()
        timer.timeEndPeriod.assert_called_once_with(1)

    def test_windows_timer_request_is_released_when_playback_loop_fails(self):
        timer = Mock()
        timer.timeBeginPeriod.return_value = 0
        failures = []
        hub = PlaybackHub(None, failures.append, start=False)
        with patch('sys.platform', 'win32'), patch('ctypes.WinDLL', return_value=timer, create=True), \
                patch.object(hub.stop, 'wait', return_value=False), \
                patch.object(hub.mixer, 'render', side_effect=OSError('synthetic output loss')), \
                self.assertLogs('core.audio_runtime', level='ERROR'):
            hub._run()
        self.assertEqual(failures, [None])
        timer.timeBeginPeriod.assert_called_once_with(1)
        timer.timeEndPeriod.assert_called_once_with(1)

    def test_failed_windows_timer_request_stops_before_polling(self):
        timer = Mock()
        timer.timeBeginPeriod.return_value = 1
        failures = []
        hub = PlaybackHub(None, failures.append, start=False)
        with patch('sys.platform', 'win32'), patch('ctypes.WinDLL', return_value=timer, create=True), \
                patch.object(hub.stop, 'wait', return_value=True) as wait, \
                self.assertLogs('core.audio_runtime', level='ERROR'):
            hub._run()
        self.assertEqual(failures, [None])
        wait.assert_not_called()
        timer.timeEndPeriod.assert_not_called()

    def test_non_windows_playback_does_not_request_a_windows_timer(self):
        hub = PlaybackHub(None, self.fail, start=False)
        with patch('sys.platform', 'darwin'), patch('ctypes.WinDLL', create=True) as load, \
                patch.object(hub.stop, 'wait', return_value=True):
            hub._run()
        load.assert_not_called()

    def test_capture_burst_sheds_rate_limited_frames_then_continues(self):
        now = [1.0]
        _a, _b, channel, _rx = test_audio_security.AudioSecurityTests().channels(clock=lambda: now[0])
        failures, packets = [], []

        class Capture:
            reads = 0
            def read_frame(self, timeout):
                self.reads += 1
                if self.reads == 77:
                    now[0] += .01
                if self.reads == 78:
                    worker.stop.set()
                return 1, bytes(1920)
            def close(self):
                pass

        class Socket:
            def gettimeout(self):
                return 0
            def sendto(self, packet, endpoint):
                packets.append(packet)
                return len(packet)
            def close(self):
                pass

        worker = SendStream(channel, Socket(), Capture(), lambda: failures.append(worker.error), start=False)
        self.addCleanup(worker.close)
        worker._run(lambda: failures.append(worker.error))
        self.assertEqual(failures, [])
        self.assertEqual(worker.sent, 77)
        self.assertEqual(worker.dropped, 12)
        self.assertEqual(len(packets), 65)
        self.assertEqual(channel._sent, 76)

    def test_temporary_packet_gap_recovers_but_invalid_traffic_cannot_keep_stream_alive(self):
        now = [1.0]
        failures, submissions = [], []
        payload = SyntheticCodec().encode(bytes(1920))

        class Channel:
            epoch = 1
            pending = [(0, 0, 1_000_000_000, payload)]
            invalid = False
            def receive(self, sock):
                if self.pending:
                    return self.pending.pop(0)
                if self.invalid:
                    raise ValueError('audio authentication failed')
                raise BlockingIOError()
            def revoke(self):
                pass

        class Player:
            def write_frame(self, pcm, deadline):
                submissions.append(now[0])
                return True
            def close(self):
                pass

        class Socket:
            def close(self):
                pass

        channel = Channel()
        hub = PlaybackHub(Player(), failures.append, start=False)
        self.addCleanup(hub.close)
        with patch('core.audio_runtime.time.monotonic', side_effect=lambda: now[0]):
            stream = hub.add('source', channel, Socket())
            def tick(at):
                now[0] = at
                with patch.object(hub.stop, 'wait', side_effect=(False, True)):
                    hub._run()
            tick(1.0)
            tick(1.04)
            for step in range(105, 200):
                tick(step / 100)
            self.assertEqual(failures, [], 'a temporary media gap must not revoke the stream')
            channel.pending = [(100, 48_000, 2_000_000_000, payload)]
            tick(2.0)
            tick(2.01)
            tick(2.02)
            tick(2.03)
            tick(2.04)
            self.assertEqual(stream.received, 2)
            self.assertEqual(stream.last_sequence, 100)
            self.assertEqual(hub.submission_count, 2)
            self.assertEqual(failures, [])
            channel.invalid = True
            tick(7.99)
            self.assertEqual(failures, [])
            with self.assertLogs('core.audio_runtime', level='ERROR'):
                tick(8.01)
            self.assertEqual(failures, ['source'])
            self.assertEqual(stream.last_packet, 2.0)
            self.assertEqual(stream.rejected, 8)
            self.assertEqual(stream.last_rejection, 'audio authentication failed')

    def test_iteration_cost_uses_a_precise_clock_when_monotonic_does_not_tick(self):
        hub = PlaybackHub(None, lambda peer: self.fail('unexpected worker failure'), start=False)
        with patch.object(hub.stop, 'wait', side_effect=(False, True)), \
                patch('core.audio_runtime.time.monotonic', return_value=1.0), \
                patch('core.audio_runtime.time.perf_counter', side_effect=(2.0, 2.000125)):
            hub._run()
        self.assertAlmostEqual(hub.max_iteration_ms, .125)

    def test_late_wake_keeps_frames_that_still_meet_native_deadline(self):
        class Player:
            def write_frame(self, pcm, deadline):
                self.assert_deadline(deadline)
                return True
            def close(self):
                pass
        class Channel:
            def receive(self, sock):
                raise BlockingIOError()
            def revoke(self):
                pass
        class Socket:
            def close(self):
                pass
        player = Player()
        hub = PlaybackHub(player, lambda peer: self.fail('unexpected stream failure'), start=False)
        self.addCleanup(hub.close)
        hub.add('source', Channel(), Socket())
        payload = SyntheticCodec().encode(bytes(1920))
        for seq in range(4):
            hub.mixer.push('source', (seq, seq * 480, (seq + 1) * 10_000_000, payload), seq * .01)
        due = hub.mixer._next_tick
        now = [due]
        wakes = iter((due, due + .025, due + .027))
        def wait(_):
            try:
                now[0] = next(wakes)
                return False
            except StopIteration:
                return True
        player.assert_deadline = lambda deadline: self.assertGreater(deadline / 1e9, now[0])
        with patch.object(hub.stop, 'wait', side_effect=wait), \
                patch('core.audio_runtime.time.monotonic', side_effect=lambda: now[0]), \
                patch('core.audio_runtime.time.monotonic_ns', side_effect=lambda: round(now[0] * 1e9)):
            hub._run()
        self.assertEqual([stamp for _, stamp in hub.submissions], [10_000_000, 20_000_000, 30_000_000])
        self.assertEqual(hub.submission_count, 3)
        self.assertEqual(hub.mixer.stats('source')['shed'], 0)

    def test_windows_native_reserve_covers_the_measured_receiver_pause(self):
        now = [0.0]
        class Player:
            end = None
            underruns = 0
            def write_frame(self, pcm, deadline):
                if self.end is not None and now[0] > self.end:
                    self.underruns += 1
                self.end = deadline / 1e9 + .010
                return True
            def close(self):
                pass
        class Channel:
            def receive(self, sock):
                raise BlockingIOError()
            def revoke(self):
                pass
        player = Player()
        hub = PlaybackHub(player, self.fail, start=False)
        self.addCleanup(hub.close)
        hub.add('source', Channel(), Mock())
        for seq in range(12):
            hub.mixer.push('source', (seq, seq * 480, seq * 10_000_000, b'x'), seq * .01)
        due = hub.mixer._next_tick
        wakes = iter((due, due + .010, due + .041))
        def wait(_):
            try:
                now[0] = next(wakes)
                return False
            except StopIteration:
                return True
        timer = Mock()
        timer.timeBeginPeriod.return_value = 0
        with patch('sys.platform', 'win32'), patch('ctypes.WinDLL', return_value=timer, create=True), \
                patch('core.audio_runtime.WindowsAudioTask'), patch.object(hub.stop, 'wait', side_effect=wait), \
                patch('core.audio_runtime.time.monotonic', side_effect=lambda: now[0]), \
                patch('core.audio_runtime.time.monotonic_ns', side_effect=lambda: round(now[0] * 1e9)):
            hub._run()
        self.assertEqual(player.underruns, 0)
        self.assertGreaterEqual(player.end - now[0], .030)

    def test_submit_latency_includes_a_slow_output_write(self):
        payload = SyntheticCodec().encode(bytes(1920))
        now = [1.0]
        arrivals, writes, failures = [], [], []
        class Channel:
            used = False
            def receive(self, sock):
                if self.used:
                    raise BlockingIOError()
                self.used = True
                arrivals.append(now[0])
                return 0, 0, time.monotonic_ns(), payload
            def revoke(self):
                pass
        class Player:
            def write_frame(self, pcm, deadline):
                began = now[0]
                now[0] += .04
                writes.append((began, now[0]))
                return True
            def close(self):
                pass
        class Socket:
            def close(self):
                pass
        hub = PlaybackHub(Player(), failures.append, start=False)
        self.addCleanup(hub.close)
        hub.add('source', Channel(), Socket())
        wakes = iter((1.0, 1.04))
        def wait(_):
            try:
                now[0] = next(wakes)
                return False
            except StopIteration:
                return True
        with patch.object(hub.stop, 'wait', side_effect=wait), \
                patch('core.audio_runtime.time.monotonic', side_effect=lambda: now[0]), \
                patch('core.audio_runtime.time.monotonic_ns', side_effect=lambda: round(now[0] * 1e9)):
            hub._run()
        self.assertEqual(failures, [])
        self.assertTrue(hub.latencies)
        self.assertGreater(hub.latency_count, 0)
        self.assertGreaterEqual(hub.latencies[0], 40)
        self.assertEqual(arrivals, [1.0])
        self.assertEqual(writes, [(1.04, 1.08)])
        self.assertEqual(hub.latency_count, 1)
        self.assertEqual(hub.submission_count, 1)
        self.assertEqual(hub.submitted, 1)
        self.assertEqual(hub.rendered, 1)
        self.assertEqual(list(hub.submissions), [(1_080_000_000, 1_000_000_000)])
        self.assertAlmostEqual(hub.latencies[0], (writes[0][1] - arrivals[0]) * 1000)
        self.assertAlmostEqual(hub.latencies[0], 80)
        self.assertEqual(hub.mixer.stats('source')['played'], 1)
        self.assertEqual(hub.mixer.stats('source')['shed'], 0)

    def test_source_bus_pump_add_programme_closes_replaced_capture_and_joins_reader(self):
        from core import feature_flags
        from core.audio_runtime import SourceBusPump

        class BlockingCapture:
            def __init__(self):
                self.closed = threading.Event()
                self.reading = threading.Event()

            def read_frame(self, timeout=0.1):
                self.reading.set()
                self.closed.wait(timeout)
                if self.closed.is_set():
                    raise EOFError('closed')
                raise TimeoutError()

            def close(self):
                self.closed.set()

        with patch.multiple(feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=True):
            pump = SourceBusPump()
            self.addCleanup(pump.close)
            first = BlockingCapture()
            second = BlockingCapture()
            pump.add_programme('music', first, 'peer-a', gain=1.0)
            self.assertTrue(waiting.happened(first.reading))
            with pump.lock:
                first_reader = pump._workers['music'][2]
            pump.add_programme('music', second, 'peer-a', gain=0.5)
            self.assertTrue(first.closed.is_set())
            self.assertFalse(first_reader.is_alive())
            self.assertFalse(second.closed.is_set())
