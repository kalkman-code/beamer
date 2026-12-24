import gc
import threading
import unittest
import weakref
from unittest import mock

from core import audio_product, feature_flags, protocol
from core.audio_runtime import SendStream
from core.audio_service import AudioService
from core.tests.test_audio_service import SyntheticCodec, SyntheticMixer
from core.tests.test_audio_switch_service import _approve_pair, _link_services, _SwitchAdapter, _wait_until
from core.tests import made_up_time, waiting

CAPS = (audio_product.CAPABILITY, audio_product.REFUSAL_CAPABILITY,
        protocol.AUDIO_APPROVAL_CAPABILITY, protocol.AUDIO_SWITCH_CAPABILITY)


@made_up_time.each_test
class FinishedSessionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.multiple(
            feature_flags, AUDIO_SWITCH_ENABLED=True, AUDIO_MIXER_ENABLED=False))
        self.enterContext(mock.patch('core.audio_service.library_path', return_value='synthetic'))
        self.enterContext(mock.patch('core.audio_runtime.Opus', SyntheticCodec))
        self.enterContext(mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer))
        gc.collect()
        gc.disable()
        self.addCleanup(gc.enable)

    def test_restarted_playback_is_freed_without_a_garbage_collection(self):
        sender = AudioService(platform='windows', adapter=_SwitchAdapter(), feature_enabled=True)
        listener = AudioService(platform='macos', adapter=_SwitchAdapter(), feature_enabled=True)
        self.addCleanup(sender.close)
        self.addCleanup(listener.close)
        a, b = _link_services(sender, listener, caps=CAPS)
        _approve_pair(sender, listener, a, b)
        local = audio_product.desktop_preferences(None)
        listener.configure(audio_product.set_peer_route(local, a, play_on=audio_product.ROUTE_LOCAL))
        sender.configure(audio_product.set_local_route(local, b))

        def playing():
            hub = listener.backend.switch_hub
            return hub is not None and hub.submitted > 2

        finished = []
        for _ in range(3):
            self.assertTrue(_wait_until(playing))
            hub = listener.backend.switch_hub
            finished.append(weakref.ref(hub))
            hub.failed(None)
            del hub
            self.assertTrue(_wait_until(lambda: listener.backend.switch_hub is None))
            listener.resume()
            sender.resume()
        self.assertTrue(_wait_until(playing))
        self.assertTrue(_wait_until(lambda: sum(ref() is not None for ref in finished) <= 1, 3),
                        'finished playback sessions stay in memory')

    def test_failed_sender_is_freed_without_a_garbage_collection(self):
        class Lost:
            def read_frame(self, _timeout):
                raise PermissionError('capture lost')

            def close(self):
                pass

        failed = threading.Event()
        stream = SendStream(mock.Mock(kind='playback'), mock.Mock(), Lost(), failed.set, live_gain=True)
        self.assertTrue(waiting.happened(failed))
        stream.close()
        self.assertIsInstance(stream.error_cause, PermissionError)
        self.assertEqual(stream.error, 'capture lost')
        gone = weakref.ref(stream)
        del stream
        self.assertIsNone(gone())


if __name__ == '__main__':
    unittest.main()
