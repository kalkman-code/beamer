from types import SimpleNamespace

from core import protocol
from core.phone_video_controls import PhoneVideoControls
from core.video_source_service import VideoSourceService
from core.tests.test_audio_security import pair, A, B
from core.tests.test_video_source_service import Capture


class Fixture:
    def __init__(self, indicator=lambda _active: None):
        self.a, self.b = pair()
        self.a.bind_media_peer(A, B)
        self.b.bind_media_peer(B, A)
        self.capture = Capture()
        self.messages, self.approvals = [], []
        self.approved = True
        self.controller = SimpleNamespace(video_service=None,
            beam_endpoint=SimpleNamespace(runtime=SimpleNamespace(physical_serial=lambda: 0,
                local_approval=self.approve)))
        self.controller.install_phone_video_source = self.install
        self.model = PhoneVideoControls(self.controller, self.capture, indicator=indicator,
            peers=lambda: [{'id': B.hex(), 'name': 'Synthetic phone', 'platform': 'ios'}],
            displays=lambda: [('first', 'Screen 1'), ('second', 'Screen 2')])

    def approve(self, serial):
        self.approvals.append(serial)
        return self.approved and serial == 0

    def install(self, source, *, indicator):
        service = VideoSourceService(source, local_approval=self.approve,
            safe=lambda: True, indicator=indicator)
        service.attach('synthetic-link', self.a, B.hex(), '127.0.0.1',
                       ['video-v1', 'screen-view-v1'],
                       lambda value: self.messages.append(value) or True)
        self.controller.video_service = service
        return True

    def accept(self):
        viewer = self.b.video_session(['video-v1'], ['video-v1'])
        video_offer = next(message for message in reversed(self.messages)
                           if message.get('type') == 'video_offer')
        offer = self.b.open(self.a.seal(video_offer)[4:])
        _channel, reply = viewer.accept(offer, peer_host='127.0.0.1', port=24831)
        return self.controller.video_service.handle('synthetic-link', self.a.open(self.b.seal(reply)[4:]))

    def close(self):
        self.model.close()
