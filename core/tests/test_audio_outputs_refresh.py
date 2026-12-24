"""The Mac audio helper's output list: refreshed slowly while audio is dormant and the Audio page
is shut, at the active rate while the page is open, and never on the reading thread."""

import threading
import time
import unittest
from unittest import mock

from core.audio_service import AudioService
from core.tests import made_up_time
from core.tests.test_audio_service import SyntheticCodec, SyntheticMixer


class ActivityAdapter:
    supports_activity_refresh = True

    def __init__(self):
        self.calls = []
        self.playback_available = True

    def snapshot(self, *, active=True):
        self.calls.append((active, threading.current_thread().name))
        return dict(capture_available=True, playback_available=self.playback_available, permission='ready',
                    route='pinned', outputs=[dict(id='phones', name='Headphones',
                                                  available=self.playback_available)])

    def set_sources(self, sources):
        pass

    def set_outputs_changed(self, callback):
        self.outputs_changed = callback


@made_up_time.each_test
class OutputsRefreshTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic-test-codec'))
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))

    def test_device_change_callback_wakes_dormant_service_before_next_tick(self):
        adapter = ActivityAdapter()
        service = AudioService(adapter=adapter, feature_enabled=True, platform='macos')
        self.addCleanup(service.close)
        refreshed = threading.Event()
        original = service._refresh_snapshot

        def refresh(**kwargs):
            original(**kwargs)
            with service.lock:
                if service._state.get('playback_available') is False:
                    refreshed.set()

        with service.lock:
            service._last_snapshot = time.monotonic()
        with mock.patch.object(service, '_refresh_snapshot', side_effect=refresh):
            adapter.playback_available = False
            adapter.outputs_changed()
            self.assertTrue(refreshed.wait(.5), 'device event wakes the dormant control queue')
        with service.lock:
            self.assertFalse(service._state['playback_available'])
        service.close()
        queued = service.events.qsize()
        adapter.outputs_changed()
        self.assertEqual(service.events.qsize(), queued, 'late device events do not wake a closed service')

    def test_dormant_polls_are_slow_and_a_page_read_asks_the_control_thread(self):
        adapter = ActivityAdapter()
        service = AudioService(adapter=adapter, feature_enabled=True, platform='macos')
        self.addCleanup(service.close)
        time.sleep(3.2)
        dormant = [active for active, name in adapter.calls if name == 'audio-control']
        self.assertLessEqual(len(dormant), 2, 'dormant snapshots run at the slow rate')
        self.assertFalse(any(dormant), 'a dormant service polls at the slow rate')
        before = len(adapter.calls)
        state = service.snapshot()
        self.assertEqual(state['outputs'][0]['id'], 'phones')
        self.assertEqual(len(adapter.calls), before, 'the page read never runs the helper itself')
        time.sleep(1.2)
        viewed = [active for active, name in adapter.calls[before:] if name == 'audio-control']
        self.assertGreaterEqual(len(viewed), 2, 'a recent page read restores the active refresh rate')
        self.assertTrue(all(viewed))

    def test_incoming_audio_offer_refreshes_stale_device_state_before_handling(self):
        adapter = ActivityAdapter()
        service = AudioService(adapter=adapter, feature_enabled=True, platform='macos')
        self.addCleanup(service.close)
        with service.lock:
            service._last_snapshot = time.monotonic() - 1.0
        before = len(adapter.calls)
        handled = threading.Event()
        calls_at_control = []
        service._control = lambda _key, _message: (calls_at_control.append(len(adapter.calls)), handled.set())
        service.events.put(('control', 'peer', {'type': 'audio_offer'}))
        self.assertTrue(handled.wait(0.5), 'queued peer controls still wake the service promptly')
        self.assertGreater(calls_at_control[0], before,
                           'refresh cached playback availability before answering a peer offer')

    def test_incoming_offer_admission_uses_refreshed_product_snapshot(self):
        adapter = ActivityAdapter()
        service = AudioService(adapter=adapter, feature_enabled=True, platform='macos')
        self.addCleanup(service.close)
        from core.audio_service import CAPABILITY
        from core import protocol
        peer = protocol.id_text(bytes([1]) * 16)
        service.product.configure(
            dict(enabled=True, capture_consent=True, muted=False, output='phones',
                 destination='', sources=[peer]),
            [dict(id=peer, connected=True, in_use=True, platform='desktop', caps=[CAPABILITY])])
        service.product.resume()
        self.assertTrue(service.product._allowed('receive', peer))

        adapter.playback_available = False
        with service.lock:
            service._last_snapshot = time.monotonic() - 1.0
        observed = []
        handled = threading.Event()

        def inspect_admission(_key, _message):
            observed.append(service.product._allowed('receive', peer))
            handled.set()

        with mock.patch.object(service, '_control', side_effect=inspect_admission):
            service.events.put(('control', 'peer', {'type': 'audio_offer', 'stream': 'offer'}))
            self.assertTrue(handled.wait(0.5), 'the queued offer reaches admission promptly')
        self.assertEqual(observed, [False], 'the refreshed device state denies an unavailable output')


if __name__ == '__main__':
    unittest.main()
