"""Use the actual desktop offer literals without loading either GUI."""
import ast
import copy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from core import beam_wire, portal_wire, protocol
from core.tests import made_up_time


def desktop_caps(platform):
    root = Path(__file__).resolve().parents[2]
    if platform == 'macos':
        tree = ast.parse((root / 'mac_app/bridge.py').read_text())
        value = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == 'CAPABILITIES'
                             for target in node.targets))
        return ['file_drag_v1' if cap == 'ping_rtt' else cap
                for cap in ast.literal_eval(value)]
    tree = ast.parse((root / 'win_app/kvm_bridge_win.py').read_text())
    method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                  and node.name == '_identity')
    value = next(node.value for node in ast.walk(method) if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == 'caps'
                         for target in node.targets))
    return eval(compile(ast.Expression(value), '<desktop offer>', 'eval'),
                dict(self=SimpleNamespace(file_drag=True), protocol=protocol,
                     OWN_PLATFORM='windows', platform_parts=SimpleNamespace(WAYLAND=False)))


@made_up_time.each_test
class CapabilityBudgetTests(unittest.TestCase):
    def test_mixed_version_links_only_use_the_capabilities_the_legacy_peer_saw(self):
        from core.tests.responder_harness import B, HERE, Machine, entry, wait_for
        from core.tests.test_link import Side
        original = protocol._identity

        def legacy_wire(*args, **kwargs):
            data = original(*args, **kwargs)
            if data['app'] == 'legacy':
                data.pop('caps_extra', None)
            return data

        for old_initiator in (False, True):
            with self.subTest(old_initiator=old_initiator), mock.patch.object(
                    protocol, '_identity', side_effect=legacy_wire):
                legacy_caps = ['files_v2', 'files_v1', 'text', 'layout', 'displays']
                caps = desktop_caps('windows') if old_initiator else legacy_caps
                machine = Machine([entry(B, 'Near')], caps=caps)
                machine.responder._identity = lambda: dict(id=HERE, name='Far', platform='windows',
                    app='1.6.0' if old_initiator else 'legacy', caps=caps)
                machine.start()
                self.addCleanup(machine.stop)
                side = Side(machine)
                side.identity = lambda: dict(id=B, name='Near', platform='macos', port=24820,
                    app='legacy' if old_initiator else '1.6.0',
                    caps=legacy_caps if old_initiator else desktop_caps('macos'))
                link = side.link()
                self.addCleanup(link.stop)
                link.start()
                self.assertTrue(wait_for(link.live))
                own = machine.responder._links[B].own_caps if old_initiator else link._own_caps
                self.assertNotIn('files_v2', own)
                self.assertIn('files_v1', own)
                self.assertLessEqual(len(own), 16)
                link.stop()
                machine.stop()

    def test_real_offers_keep_enabled_portals_and_all_input_and_file_caps(self):
        for platform in ('macos', 'windows'):
            with self.subTest(platform=platform):
                base = desktop_caps(platform)
                legacy = protocol.caps_for_peer(base, platform, extended=True)
                offer = portal_wire.capability_offer(legacy, None, platform, enabled=True)
                self.assertIn(portal_wire.CAPABILITY, offer)
                # The responder must retain the same offer after seeing the initiator.
                response = portal_wire.capability_offer(legacy, offer, platform, enabled=True)
                self.assertIn(portal_wire.CAPABILITY, response)
                self.assertTrue(set(base) - {'desktop_context_v1'} <= set(response))
                for factory, reader, tail in ((protocol.hello_v6, protocol.read_hello, 24820),
                                              (protocol.welcome_v6, protocol.read_welcome, True)):
                    message = factory(bytes(range(16)), 'Synthetic', platform, '1.6.0', response, tail)
                    self.assertLessEqual(len(message['data']['caps']), 16)
                    self.assertEqual(response, reader(message)['caps'])
                    # This is exactly what a reader predating caps_extra sees.
                    legacy_message = copy.deepcopy(message)
                    legacy_message['data'].pop('caps_extra')
                    self.assertEqual(protocol.caps_for_peer(base, platform), reader(legacy_message)['caps'])

    def test_real_offers_keep_enabled_beam(self):
        for platform in ('macos', 'windows'):
            with self.subTest(platform=platform):
                base = protocol.caps_for_peer(desktop_caps(platform), platform)
                offer = beam_wire.capability_offer(base, None, platform, enabled=True)
                self.assertIn(beam_wire.CAPABILITY, offer)

    def test_extended_offers_survive_another_budget_pass(self):
        for platform in ('macos', 'windows'):
            base = desktop_caps(platform)
            base += ['portal_peek_v2', 'beam_v1', 'audio_follow_v1']
            offered = protocol.caps_for_peer(base, platform, extended=True)
            self.assertTrue(set(base) - {'desktop_context_v1'} <= set(offered))

    def test_extension_is_bounded_and_strict_in_both_frames(self):
        caps = ['feature' + str(index) for index in range(protocol.MAX_EXTENDED_CAPS)]
        for factory, reader, error, tail in (
                (protocol.hello_v6, protocol.read_hello, protocol.InvalidHello, 24820),
                (protocol.welcome_v6, protocol.read_welcome, protocol.InvalidWelcome, True)):
            message = factory(bytes(range(16)), 'Synthetic', 'windows', '1.6.0', caps, tail)
            self.assertEqual(caps, reader(message)['caps'])
            for extra in (None, 'portal_peek_v2', [1], ['x' * 33], ['x'] * 49):
                bad = copy.deepcopy(message)
                bad['data']['caps_extra'] = extra
                with self.assertRaises(error):
                    reader(bad)
        with self.assertRaises(ValueError):
            protocol.offer_capability(caps, 'portal_peek_v2')

    def test_real_encrypted_link_negotiates_full_desktop_offers(self):
        from core.tests.responder_harness import B, HERE, Machine, entry, wait_for
        from core.tests.test_link import Side
        from core.tests.test_portal_link_hooks import PortalHooks
        for platform, other in (('macos', 'windows'), ('windows', 'macos')):
            with self.subTest(initiator=platform):
                inbound, outbound = PortalHooks(), PortalHooks()
                machine = Machine([entry(B, 'Near', platform=platform)], caps=desktop_caps(other))
                machine.responder._identity = lambda: dict(id=HERE, name='Far', platform=other,
                                                          app='1.6.0', caps=desktop_caps(other))
                machine.responder._portal_peek_service = inbound
                machine.start()
                self.addCleanup(machine.stop)
                side = Side(machine, platform=other)
                side.identity = lambda: dict(id=B, name='Near', platform=platform, app='1.6.0',
                                             caps=desktop_caps(platform), port=24820)
                link = side.link(portal_peek_service=outbound)
                self.addCleanup(link.stop)
                link.start()
                self.assertTrue(wait_for(lambda: inbound.attached and outbound.attached))
                self.assertIn(portal_wire.CAPABILITY, link._caps)
                for required in ('files_v1', 'files_v2', 'file_drag_v1', 'clipboard_v2', 'text'):
                    self.assertIn(required, link._caps)
                    self.assertIn(required, link._own_caps)
                link.stop()
                machine.stop()


if __name__ == '__main__':
    unittest.main()
