"""Saved destinations over real loopback links, with synthetic capture and injection."""

import unittest
from types import SimpleNamespace

from core import key_routes, media_key_policy, peerlist, protocol, settings_sync, setup_once
from core.tests.app_methods import load_methods
from core.tests.responder_harness import CAPS, HERE
from settings_store import SettingsError, SettingsStore, config_to_raw
from two_machines import Duo, wait_for


Editor = load_methods('mac_app/kvm_bridge_app.py', 'ControlWindow',
    ['_desktop_media_peers', '_save_key_routes', '_key_route_target_changed', '_key_route_source_changed'],
    dict(config_to_raw=config_to_raw, key_routes=key_routes, media_key_policy=media_key_policy,
         peerlist=peerlist, protocol=protocol, settings_sync=settings_sync, SettingsError=SettingsError))

TraySync = load_methods('mac_app/kvm_bridge_app.py', 'TrayApp', ['_sync_paired_setup_peers'], {})


class SavedMediaTargetTests(unittest.TestCase):
    def pair(self, policy='send'):
        duo = Duo(crossing={'media_policy': policy})
        self.addCleanup(duo.close)
        duo.pc_responder.responder._key_route_sources = lambda: {
            name: [duo.mac_text] for name in key_routes.MEDIA_KEYS}
        duo.mac.system_event_converter = lambda event: (8, event['data1'])
        return duo

    def editor(self, duo):
        editor = Editor()
        editor.controller, editor.settings_store = duo.mac, duo.store
        editor.route_media_target = SimpleNamespace(value=protocol.id_text(HERE))
        editor.own_id = lambda: duo.mac_text
        editor._mac_values = lambda raw: settings_sync.mac_values(raw, duo.mac_text)
        editor.shared_updates = []
        editor._send_same = lambda: editor.shared_updates.append(config_to_raw(duo.mac.cfg))
        editor._refresh_key_routes = lambda: None
        editor._say = lambda *args: self.fail(str(args))
        return editor

    def reload(self, duo):
        # A fresh store prevents an in-memory config or a UI callback from hiding a lost save.
        cfg = SettingsStore(duo.store.path).load()
        duo.cfg = cfg
        duo.mac.apply_settings(cfg)

    def prove_saved_route(self, duo):
        duo.listen().link_mac_to_pc()
        link = next(iter(duo.mac.links.values()))
        for cycle in range(3):
            self.assertTrue(wait_for(lambda: link.key_route_ready('media_play_pause')))
            if hasattr(duo, 'settings_received'):
                self.assertTrue(wait_for(lambda: len(duo.settings_received) >= cycle + 1))
            self.assertFalse(duo.mac.keyboard_redirecting)
            self.assertEqual(duo.mac_responder.key_route_status()['media_play_pause'], 'ready')
            for down in (True, False):
                event = {'data1': (16 << 16) | ((0x0A if down else 0x0B) << 8)}
                self.assertIsNone(duo.mac._event_tap_callback(None, 14, event, None))
            expected = [('key', 'media_play_pause', down) for _ in range(cycle + 1)
                        for down in (True, False)]
            self.assertTrue(wait_for(lambda: [item for item in duo.pc_injector.seen()
                if item[0] == 'key'] == expected))
            if cycle < 2:
                old_session = link._session
                link.drop('Synthetic reconnect')
                self.assertTrue(wait_for(lambda: link.live() and link._session is not old_session))

    def test_saved_send_target_routes_at_start_and_two_reconnects_without_ui_action(self):
        duo = self.pair()
        raw = config_to_raw(duo.mac.cfg)
        raw['key_routes'] = {name: protocol.id_text(HERE) for name in key_routes.MEDIA_KEYS}
        duo.store.save(raw)
        self.reload(duo)
        self.prove_saved_route(duo)

    def test_fixed_target_survives_restart_with_receiving_enabled(self):
        duo = self.pair("receive")
        self.editor(duo)._key_route_target_changed("media")
        self.reload(duo)
        self.assertEqual(duo.mac.cfg.media_route_mode, "both")
        self.assertEqual(duo.mac.cfg.crossing["media_policy"], "follow")
        self.prove_saved_route(duo)

    def test_saved_target_survives_older_shared_policy_at_start_and_reconnect(self):
        duo = self.pair('local')
        raw = config_to_raw(duo.mac.cfg)
        raw.update(same_on_both=True, same_groups=['shortcut'], same_set_at=100,
                   same_by=duo.mac_text, same_stamps={'media_policy': [100, duo.mac_text]})
        duo.mac.apply_settings(duo.store.save(raw))
        editor = self.editor(duo)
        editor._key_route_target_changed('media')
        self.reload(duo)
        self.assertEqual(duo.mac.cfg.crossing['media_policy'], 'send')
        self.assertEqual(editor.shared_updates, [])
        self.assertEqual(duo.mac.cfg.same_stamps['media_policy'], [100, duo.mac_text])

        # The peer was last edited after our old stamp, before this destination selection.
        data = settings_sync.message_data(True, 200, {'media_policy': 'local'},
            by=protocol.id_text(HERE), groups=['shortcut'],
            stamps={'media_policy': (200, protocol.id_text(HERE))})
        data.update(crossing={'media_policy': 'local'}, stamps={'media_policy': [200, protocol.id_text(HERE)]})
        duo.settings_received = []
        def receive(data, peer):
            cfg = duo.mac.cfg
            merged = settings_sync.merge(data, cfg.same_stamps, cfg.same_set_at,
                {'alt_r'}, by_here=cfg.same_by, on_here=cfg.same_on_both, current_groups=cfg.same_groups)
            self.assertIsNotNone(merged)
            raw = settings_sync.apply_mac(config_to_raw(cfg), merged['values'])
            duo.mac.apply_settings(duo.store.save(raw))
            duo.settings_received.append(peer)
        duo.mac.on_settings = receive
        duo.pc_responder.announcements[duo.mac_id] = [protocol.settings_msg(data)]
        self.prove_saved_route(duo)

    def test_offline_selected_target_reapplies_on_cold_restart_and_reconnect_via_paired_setup(self):
        duo = Duo(crossing={'media_policy': 'local'}, pc_caps=[
            *CAPS, protocol.MEDIA_SETUP_CAPABILITY, protocol.SETUP_ONCE_CAPABILITY,
        ])
        self.addCleanup(duo.close)
        duo.mac.system_event_converter = lambda event: (8, event['data1'])
        target_text = protocol.id_text(HERE)

        def build_pc_setup(suffix):
            setup = setup_once.DesktopSetup(
                setup_once.journal(duo.store.path.with_name(f'pc-{suffix}.json')),
                duo.pc_responder.book,
                target_text,
                lambda peer, cap=setup_once.CAPABILITY: (
                    protocol.read_id(peer) in duo.pc_responder.responder.links(),
                    (lambda msg: duo.pc_responder.responder.send(protocol.read_id(peer), msg))
                    if cap in duo.pc_responder.responder.group_caps_of(protocol.read_id(peer)) else None,
                ),
                str,
                lambda *_: True,
                lambda *_: False,
                lambda *_: False,
                lambda: setup.refresh_access(lambda: None, lambda: None),
                lambda: duo.pc_responder.responder,
            )
            return setup

        pc_setup_holder = [build_pc_setup('initial')]
        duo.pc_responder.responder._media_keys_allowed = lambda: False
        duo.pc_responder.responder._media_grants_allowed = lambda: False
        duo.pc_responder.responder._media_setup = lambda: pc_setup_holder[0]
        duo.pc_responder.book.setup_once_received = lambda peer, key, msg: pc_setup_holder[0].receive(peer, key, msg)

        # Select Desk PC while offline and without _media_peers populated on ControlWindow.
        duo.mac.paired_setup = setup_once.DesktopSetup(
            setup_once.journal(duo.store.path),
            duo.mac.book,
            duo.mac_text,
            lambda _peer, _cap=setup_once.CAPABILITY: (False, None),
            str,
            lambda *_: True,
            lambda *_: False,
            lambda *_: False,
            lambda: None,
            lambda: None,
        )
        self.editor(duo)._key_route_target_changed('media')
        duo.mac.paired_setup = None

        # Cold restart from disk: reload store, recreate paired_setup, migrate + poll offline before connecting.
        self.reload(duo)
        self.assertEqual(duo.mac.cfg.crossing['media_policy'], 'send')

        def mac_route(peer, cap=setup_once.CAPABILITY):
            link_obj = duo.mac._peers_up.get(peer)
            if setup_once.outgoing_link(link_obj, cap):
                return True, link_obj.post
            return bool(link_obj is not None and link_obj.live()), None

        duo.mac.paired_setup = setup_once.DesktopSetup(
            setup_once.journal(duo.store.path),
            duo.mac.book,
            duo.mac_text,
            mac_route,
            str,
            lambda *_: True,
            lambda *_: False,
            lambda *_: False,
            lambda: duo.mac.paired_setup.refresh_access(lambda: None, lambda: None),
            lambda: duo.mac.responder,
        )
        duo.mac.book.setup_once_received = duo.mac.paired_setup.receive
        duo.mac.paired_setup.migrate(
            duo.store.current().get('audio_follow'),
            duo.mac.cfg.crossing['media_policy'],
            duo.mac.cfg.media_route_mode,
            duo.mac.cfg.key_routes,
        )
        duo.mac.paired_setup.poll()

        tray = TraySync()
        tray.controller = duo.mac
        tray.settings_store = duo.store
        duo.mac.on_status_change = tray._sync_paired_setup_peers

        duo.listen().link_mac_to_pc()
        link = next(iter(duo.mac.links.values()))
        expected = []
        for cycle in range(3):
            self.assertTrue(wait_for(lambda: link.key_route_ready('media_play_pause')))
            self.assertFalse(duo.mac.keyboard_redirecting)
            self.assertEqual(duo.mac_responder.key_route_status()['media_play_pause'], 'ready')
            for down in (True, False):
                event = {'data1': (16 << 16) | ((0x0A if down else 0x0B) << 8)}
                self.assertIsNone(duo.mac._event_tap_callback(None, 14, event, None))
            expected.extend([('key', 'media_play_pause', True), ('key', 'media_play_pause', False)])
            self.assertTrue(wait_for(lambda: [item for item in duo.pc_injector.seen()
                if item[0] == 'key'] == expected))
            if cycle == 0:
                old_session = link._session
                link.drop('Synthetic peer reconnect')
                self.assertTrue(wait_for(lambda: link.live() and link._session is not old_session))
            elif cycle == 1:
                pc_setup_holder[0] = build_pc_setup('fresh')
                old_session = link._session
                link.drop('Synthetic target restart')
                self.assertTrue(wait_for(lambda: link.live() and link._session is not old_session))


if __name__ == '__main__':
    unittest.main()
