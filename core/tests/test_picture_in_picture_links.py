"""Actual encrypted loopback links, using only synthetic pairing and capture adapters."""
import unittest
from core import picture_in_picture as pip, protocol
from core.tests import made_up_time
from core.tests.test_link import Side
from core.tests.responder_harness import B, HERE, Machine, entry, wait_for


class Capture:
    def request(self, name, callback):
        self.name, self.approve = name, callback
    def stop(self):
        pass


@made_up_time.each_test
class PictureLinksTests(unittest.TestCase):
    def test_both_link_directions_name_local_pairing_and_identity_in_source_consent(self):
        local, remote = Capture(), Capture()
        initiator, responder = pip.Service(local), pip.Service(remote)
        machine = Machine([entry(B, 'Stored client', label='My client')],
                          name='Spoofed server name')
        machine.responder._screen_view_service = responder
        responder.set_consent_callback(machine.responder._screen_consent)
        machine.start()
        self.addCleanup(machine.stop)
        self.addCleanup(responder.close)
        self.addCleanup(initiator.close)
        side = Side(machine)
        side.peer().update(name='Stored server', label='My server')
        side.identity = lambda: dict(id=B, name='Spoofed client name', platform='macos',
                                    app='1.6.0', caps=[pip.CAPABILITY], port=24820)
        link = side.link(screen_view_service=initiator)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: initiator.available(protocol.id_text(HERE))))
        self.assertIsNotNone(initiator.request(protocol.id_text(HERE)))
        self.assertTrue(wait_for(lambda: hasattr(remote, 'name')))
        self.assertEqual(remote.name, 'My client (' + protocol.id_text(B) + ')')
        self.assertNotIn('Spoofed', remote.name)
        remote.approve(False)
        self.assertTrue(wait_for(lambda: not initiator.viewing(protocol.id_text(HERE))))
        self.assertIsNotNone(responder.request(protocol.id_text(B)))
        self.assertTrue(wait_for(lambda: hasattr(local, 'name')))
        self.assertEqual(local.name, 'My server (' + protocol.id_text(HERE) + ')')
        self.assertNotIn('Spoofed', local.name)

    def test_negotiated_sharp_frame_and_ack_on_admitted_link(self):
        from core.portal_peek import Frame
        from core.tests.test_picture_in_picture import synthetic_jpeg

        remote = Capture()
        remote.safe = lambda: True
        remote.capture = lambda viewport, _quality: Frame(synthetic_jpeg(*viewport, 300_000), *viewport, 'jpeg')
        received = []
        initiator = pip.Service(on_state=lambda *state: received.append(state))
        responder = pip.Service(remote)
        machine = Machine([entry(B, 'Client')])
        machine.responder._screen_view_service = responder
        machine.start()
        self.addCleanup(machine.stop)
        self.addCleanup(responder.close)
        self.addCleanup(initiator.close)
        side = Side(machine)
        link = side.link(screen_view_service=initiator)
        self.addCleanup(link.stop)
        link.start()
        peer = protocol.id_text(HERE)
        self.assertTrue(wait_for(lambda: initiator.available(peer)))
        self.assertIsNotNone(initiator.request(peer, (3840, 2160)))
        self.assertTrue(wait_for(lambda: hasattr(remote, 'approve')))
        remote.approve(True)
        responder.tick()
        self.assertTrue(wait_for(lambda: any(state[1] == 'frame' for state in received)))
        frame = next(state[2] for state in received if state[1] == 'frame')
        self.assertEqual((frame.width, frame.height), (3840, 2160))
        self.assertTrue(wait_for(lambda: not next(iter(responder._peers.values())).pending_ack))
