import unittest

from core import app_beam
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, Machine, entry, wait_for
from core.tests.test_link import Side
from core.tests.test_portal_wire import jpeg


class Hooks:
    enabled = True

    def __init__(self):
        self.attached, self.detached, self.received = [], [], []
        self.allowed = True

    def attach(self, *args):
        self.attached.append(args)

    def detach(self, key):
        self.detached.append(key)

    def handle(self, key, message):
        self.received.append((key, message))

    def may_send(self, key, message):
        return self.allowed and key not in self.detached


@made_up_time.each_test
class AppBeamLinkTests(unittest.TestCase):
    def connection(self, enabled=True):
        inbound, outbound = Hooks(), Hooks()
        inbound.enabled = outbound.enabled = enabled
        machine = Machine([entry(B, 'Synthetic desktop')], caps=list(CAPS))
        machine.responder._app_beam_service = inbound
        machine.start()
        self.addCleanup(machine.stop)
        side = Side(machine)
        link = side.link(app_beam_service=outbound)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: side.ups))
        return machine, link, inbound, outbound

    def test_encrypted_session_negotiates_and_delivers_both_directions(self):
        machine, link, inbound, outbound = self.connection()
        self.assertTrue(wait_for(lambda: inbound.attached and outbound.attached))
        value = app_beam.message('stop', 'a' * 32)
        self.assertTrue(outbound.attached[0][-1](value))
        self.assertTrue(inbound.attached[0][-1](value))
        self.assertTrue(wait_for(lambda: inbound.received and outbound.received))
        self.assertEqual(inbound.received[0][1], value)
        self.assertEqual(outbound.received[0][1], value)
        outbound.allowed = False
        self.assertFalse(link.post(value))
        link.stop()
        self.assertTrue(wait_for(lambda: outbound.detached and inbound.detached))

    def test_disabled_service_has_no_advertisement_or_attachment(self):
        _machine, link, inbound, outbound = self.connection(enabled=False)
        self.assertEqual(inbound.attached, [])
        self.assertEqual(outbound.attached, [])
        self.assertNotIn(app_beam.CAPABILITY, link._caps)
        self.assertFalse(link.post(app_beam.message('stop', 'a' * 32)))

    def test_runtime_stream_crosses_real_encryption_only_after_consent(self):
        from types import SimpleNamespace
        captured = []
        def capture(window, quality):
            captured.append((window, quality))
            return jpeg(640, 360)
        adapter = SimpleNamespace(capture=capture, available=lambda: True)
        viewer = app_beam.Service(adapter, allowed=lambda _: True, safe=lambda: True, enabled=True)
        source = app_beam.Service(adapter, allowed=lambda _: True, safe=lambda: True, enabled=True)
        self.addCleanup(viewer.close)
        self.addCleanup(source.close)
        machine = Machine([entry(B, 'Synthetic desktop')], caps=list(CAPS))
        machine.responder._app_beam_service = viewer
        machine.start()
        self.addCleanup(machine.stop)
        side = Side(machine)
        link = side.link(app_beam_service=source)
        self.addCleanup(link.stop)
        link.start()
        self.assertTrue(wait_for(lambda: source.snapshot()['links']))
        key = source.snapshot()['links'][0][0]
        self.assertTrue(source.offer(key, '12:34', 'Synthetic editor', 'balanced'))
        self.assertTrue(wait_for(lambda: viewer.snapshot()['incoming']))
        source.tick()
        self.assertEqual(captured, [])
        viewer.decide(True)
        self.assertTrue(wait_for(lambda: source.snapshot()['state'] == 'sending'))
        viewer.tick()
        def pump():
            source.tick()
            return viewer.snapshot()['image'] is not None
        self.assertTrue(wait_for(pump))
        self.assertEqual(viewer.snapshot()['image'], jpeg(640, 360))
        viewer.stop()
        self.assertTrue(wait_for(lambda: source.snapshot()['state'] == 'idle'))
        self.assertIsNone(viewer.snapshot()['image'])
