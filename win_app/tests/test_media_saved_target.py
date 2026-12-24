"""Disk settings and real sender/reconnects; only desktop capture/injection are synthetic."""

import logging
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import app_config
import capture_win
import sender
from core import key_routes, media_key_policy, peerlist, protocol, receiver, settings_sync, setup_once
from core.tests import responder_harness as h
from core.tests.app_methods import load_methods
from test_media_home_routing import Application, policy_callbacks


Editor = load_methods('win_app/kvm_bridge_win.py', 'WindowsApplication',
    ['_save_key_routes', '_key_route_target_changed', '_cached_peers', '_desktop_media_peers',
     '_on_key_route_link_changed', '_sync_paired_setup_peers', '_files_link',
     '_persist', '_same_fields', '_design_fields'],
    dict(app_config=app_config, save_config=app_config.save_config, ConfigError=app_config.ConfigError,
         settings_sync=settings_sync, media_key_policy=media_key_policy, key_routes=key_routes,
         peerlist=peerlist, protocol=protocol,
         platform_parts=SimpleNamespace(WAYLAND=False), time=time, LOGGER=logging.getLogger(__name__)))


class SavedMediaTargetTests(unittest.TestCase):
    def prepare(self, policy):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'settings.json'
        settings = app_config.load_settings(path)
        own = protocol.read_id(settings['machine_id'])
        machine = h.Machine([h.entry(own, 'Near', platform='windows', token=h.TOKENS[h.B])],
                            caps=['media_keys', 'settings']).start()
        self.addCleanup(machine.stop)
        settings['peers'] = [h.entry(h.HERE, 'Far', token=h.TOKENS[h.B], host='127.0.0.1',
                                     port=machine.port, platform='macos')]
        app_config.write_settings(path, settings)
        cfg = app_config.load_config(path)
        cfg.media_policy = policy
        cfg.key_routes = {name: protocol.id_text(h.HERE) for name in key_routes.MEDIA_KEYS}
        cfg.same_on_both, cfg.same_groups = True, ['shortcut']
        cfg.same_set_at, cfg.same_by = 100, cfg.machine_id
        cfg.same_stamps = {'media_policy': [100, cfg.machine_id]}
        app_config.save_config(path, cfg)
        machine.responder._key_route_sources = lambda: {
            name: [protocol.id_text(own)] for name in key_routes.MEDIA_KEYS}
        return path, own, machine

    def editor(self, path):
        app = Editor()
        app.config_path, app._config = path, app_config.load_config(path)
        app._same_seen, app._design_seen = app._same_fields(), app._design_fields()
        app.route_media_target = SimpleNamespace(currentData=lambda: protocol.id_text(h.HERE))
        app._refresh_key_routes = app._refresh_design_follow = lambda: None
        app._configure_shake = app._window_settings = lambda **kwargs: None
        app.server = SimpleNamespace(peers_changed=lambda: None, key_routes_changed=lambda: None)
        app.sender = SimpleNamespace(refresh=lambda: None, update_config=lambda cfg: None)
        app.same_undo = SimpleNamespace(offer=lambda *args: None)
        app.same_undo_timer = SimpleNamespace(start=lambda: None)
        app._show_same = lambda: None
        app._page, app._refresh_close_footer = None, lambda: None
        app.sent = []
        app._send_same = lambda: app.sent.append(app_config.config_to_dict(app._config))
        return app

    def prove_saved_route(self, path, own, machine, shared_policy=None):
        cfg = app_config.load_config(path)
        book = receiver.PeerBook(lambda: app_config.load_settings(path),
            lambda data: app_config.write_settings(path, data), app_config.SETTINGS_LOCK)
        link_sender = sender.LinkSender(book, lambda: {
            'id': own, 'name': 'Near', 'platform': 'windows', 'app': '1.6.0',
            'caps': ['media_keys', 'settings'], 'port': cfg.port},
            desktop=h.FakeDesktop(h.MONITORS, (500, 500)), clipboard=h.FakeClipboard('near'),
            is_local=lambda host: False, arrival_callback=lambda *args: None,
            status_callback=lambda *args: None)
        link_sender.driven = lambda: False
        link_sender.on_alert = lambda *args: None
        self.addCleanup(link_sender.stop)
        app = Application()
        app.beam_endpoint = app._beam_capture = None
        app._config, app.sender = cfg, link_sender
        app.server = h.Machine([]).responder
        callbacks = policy_callbacks(app)
        app.server._media_keys_send_allowed = callbacks['media_keys_send_allowed']
        app.server._media_keys_allowed = callbacks['media_keys_allowed']
        app.server._media_keys_follow_pointer = callbacks['media_keys_follow_pointer']
        app.server._key_routes = lambda: app._config.key_routes
        app.server._key_route_links = lambda: list(link_sender.links.key_route_links())
        app._trigger = capture_win.Trigger()
        app._configure_trigger(cfg)
        received = []
        if shared_policy is not None:
            def receive(peer, data):
                merged = settings_sync.merge(data, cfg.same_stamps, cfg.same_set_at, {'cmd_r'},
                    by_here=cfg.same_by, on_here=cfg.same_on_both, current_groups=cfg.same_groups)
                self.assertIsNotNone(merged)
                settings_sync.apply_pc(cfg, merged['values'])
                app_config.save_config(path, cfg)
                app.server.key_routes_changed()
                received.append(peer)
            link_sender.settings_callback = receive
            machine.announcements[own] = [protocol.settings_msg(shared_policy)]
        link_sender.start(cfg)
        self.assertTrue(h.wait_for(lambda: link_sender.connected))
        link = next(iter(link_sender.links.key_route_links()))
        for cycle in range(3):
            self.assertTrue(h.wait_for(lambda: link.key_route_ready('media_play_pause')))
            if shared_policy is not None:
                self.assertTrue(h.wait_for(lambda: len(received) >= cycle + 1))
            self.assertFalse(link_sender.keyboard_redirecting)
            self.assertEqual(app.server.key_route_status()['media_play_pause'], 'ready')
            for down in (True, False):
                self.assertTrue(app._on_hook_key('media_play_pause', down, 0xB3))
            expected = [('key', 'media_play_pause', down) for _ in range(cycle + 1)
                        for down in (True, False)]
            self.assertTrue(h.wait_for(lambda: [item for item in machine.injected()
                if item[0] == 'key'] == expected))
            if cycle < 2:
                old_session = link._session
                link.drop('Synthetic reconnect')
                self.assertTrue(h.wait_for(lambda: link.live() and link._session is not old_session))

    def test_disk_target_routes_at_start_and_two_reconnects_without_ui_action(self):
        path, own, machine = self.prepare('send')
        self.prove_saved_route(path, own, machine)

    def test_fixed_target_survives_restart_with_receiving_enabled(self):
        path, own, machine = self.prepare("receive")
        self.editor(path)._key_route_target_changed("media")
        cfg = app_config.load_config(path)
        self.assertEqual(cfg.media_route_mode, "both")
        self.assertEqual(cfg.media_policy, "follow")
        self.prove_saved_route(path, own, machine)

    def test_enabled_and_reaffirmed_targets_survive_older_shared_policy_after_reload(self):
        for policy in ('local', 'send'):
            with self.subTest(policy=policy):
                path, own, machine = self.prepare(policy)
                app = self.editor(path)
                app._key_route_target_changed('media')
                cfg = app_config.load_config(path)
                self.assertEqual(cfg.media_policy, 'send')
                data = settings_sync.message_data(True, 200, {'media_policy': 'local'},
                    by=protocol.id_text(h.HERE), groups=['shortcut'],
                    stamps={'media_policy': (200, protocol.id_text(h.HERE))})
                data.update(crossing={'media_policy': 'local'}, stamps={'media_policy': [200, protocol.id_text(h.HERE)]})
                self.prove_saved_route(path, own, machine, data)
                self.assertEqual(app.sent, [])

    def test_failed_reaffirmation_save_keeps_disk_policy_and_author_metadata(self):
        path, _own, _machine = self.prepare('send')
        app = self.editor(path)
        before = app_config.config_to_dict(app._config)
        seen = app._same_seen
        def failed_save(*args, **kwargs):
            raise OSError('Synthetic write failure')
        with mock.patch.dict(Editor._persist.__globals__, save_config=failed_save), \
                self.assertLogs(__name__, 'ERROR'):
            app._key_route_target_changed('media')
        self.assertEqual(app_config.config_to_dict(app._config), before)
        self.assertEqual(app_config.config_to_dict(app_config.load_config(path)), before)
        self.assertEqual(app._same_seen, seen)
        self.assertEqual(app.sent, [])

    def test_offline_selected_target_reapplies_on_cold_restart_and_reconnect_via_paired_setup(self):
        import functools
        import threading

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        path = root / 'settings.json'
        settings = app_config.load_settings(path)
        own = protocol.read_id(settings['machine_id'])
        own_text = settings['machine_id']
        target_text = protocol.id_text(h.HERE)
        caps = ['media_keys', 'settings',
                protocol.MEDIA_SETUP_CAPABILITY, protocol.SETUP_ONCE_CAPABILITY]

        target_setup_holder = [None]
        constructor = functools.partial(
            receiver.LinkResponder,
            media_keys_allowed=lambda: False,
            media_grants_allowed=lambda: False,
            media_setup=lambda: target_setup_holder[0],
        )
        with mock.patch.object(receiver, 'LinkResponder', constructor):
            machine = h.Machine([h.entry(own, 'Near', platform='windows', token=h.TOKENS[h.B])],
                                caps=caps).start()
        self.addCleanup(machine.stop)

        def build_target_setup(name):
            setup = setup_once.DesktopSetup(
                setup_once.journal(root / name),
                machine.book,
                target_text,
                lambda peer, cap=setup_once.CAPABILITY: (
                    protocol.read_id(peer) in machine.responder.links(),
                    (lambda msg: machine.responder.send(protocol.read_id(peer), msg))
                    if cap in machine.responder.group_caps_of(protocol.read_id(peer)) else None,
                ),
                str,
                lambda *_: True,
                lambda *_: False,
                lambda *_: False,
                lambda: setup.refresh_access(lambda: None, lambda: None),
                lambda: machine.responder,
            )
            return setup

        target_setup_holder[0] = build_target_setup('target.json')
        machine.book.setup_once_received = lambda peer, key, msg: target_setup_holder[0].receive(peer, key, msg)

        settings['peers'] = [h.entry(h.HERE, 'Desk PC', token=h.TOKENS[h.B], host='127.0.0.1',
                                     port=machine.port, platform='windows')]
        app_config.write_settings(path, settings)

        # Select Desk PC while disconnected and before _media_peers has been populated by the UI.
        initial_book = receiver.PeerBook(
            lambda: app_config.load_settings(path),
            lambda data: app_config.write_settings(path, data),
            app_config.SETTINGS_LOCK,
        )
        editor = self.editor(path)
        editor.book = initial_book
        editor._peer_entries = []
        editor.paired_setup = setup_once.DesktopSetup(
            setup_once.journal(path),
            initial_book,
            own_text,
            lambda _peer, _cap=setup_once.CAPABILITY: (False, None),
            str,
            lambda *_: True,
            lambda *_: False,
            lambda *_: False,
            lambda: None,
            lambda: None,
        )
        editor._key_route_target_changed('media')
        del editor

        # Cold restart from disk: migrate() runs before LinkSender dials Desk PC.
        restarted_cfg = app_config.load_config(path)
        self.assertEqual(restarted_cfg.media_policy, 'send')
        self.assertEqual(restarted_cfg.key_routes['media_play_pause'], target_text)
        book = receiver.PeerBook(
            lambda: app_config.load_settings(path),
            lambda data: app_config.write_settings(path, data),
            app_config.SETTINGS_LOCK,
        )
        link_sender = sender.LinkSender(
            book,
            lambda: {'id': own, 'name': 'Near', 'platform': 'windows', 'app': '1.6.4',
                     'caps': caps, 'port': restarted_cfg.port},
            desktop=h.FakeDesktop(h.MONITORS, (500, 500)),
            clipboard=h.FakeClipboard('near'),
            is_local=lambda host: False,
            arrival_callback=lambda *args: None,
            status_callback=lambda *args: None,
        )
        link_sender.driven = lambda: False
        link_sender.on_alert = lambda *args: None
        self.addCleanup(link_sender.stop)

        app = Application()
        app.beam_endpoint = app._beam_capture = None
        app._config, app.sender = restarted_cfg, link_sender
        app.server = h.Machine([]).responder
        callbacks = policy_callbacks(app)
        app.server._media_keys_send_allowed = callbacks['media_keys_send_allowed']
        app.server._media_keys_allowed = callbacks['media_keys_allowed']
        app.server._media_keys_follow_pointer = callbacks['media_keys_follow_pointer']
        app.server._key_routes = lambda: app._config.key_routes
        app.server._key_route_links = lambda: list(link_sender.links.key_route_links())
        app._trigger = capture_win.Trigger()
        app._configure_trigger(restarted_cfg)

        def sender_route(peer, cap=setup_once.CAPABILITY):
            link_obj = link_sender.links._link(protocol.read_id(peer))
            if setup_once.outgoing_link(link_obj, cap):
                return True, link_obj.post
            return bool(link_obj is not None and link_obj.live()), None

        app.paired_setup = setup_once.DesktopSetup(
            setup_once.journal(path),
            book,
            own_text,
            sender_route,
            str,
            lambda *_: True,
            lambda *_: False,
            lambda *_: False,
            lambda: app.paired_setup.refresh_access(lambda: None, lambda: None),
            lambda: app.server,
        )
        book.setup_once_received = app.paired_setup.receive
        app.paired_setup.migrate({}, restarted_cfg.media_policy, restarted_cfg.media_route_mode, restarted_cfg.key_routes)
        app.paired_setup.poll()

        hook_host = Editor()
        hook_host._closing = False
        hook_host._config = restarted_cfg
        hook_host.book = book
        hook_host.server = app.server
        hook_host.sender = link_sender
        hook_host.paired_setup = app.paired_setup
        hook_host._setup_peers_lock = threading.Lock()
        hook_host._files_link_lock = threading.RLock()
        hook_host._files_peer_caps = {}
        hook_host._files_allowed_peers = set()
        hook_host._file_peer_caps = lambda: {}
        hook_host._files_peers_changed = lambda _peers: None
        hook_host._window_settings = lambda **_kw: {}
        hook_host.bridge = SimpleNamespace(
            peers_changed=SimpleNamespace(emit=hook_host._sync_paired_setup_peers),
            key_routes_changed=SimpleNamespace(emit=lambda: None),
        )
        link_sender.key_route_changed = hook_host._on_key_route_link_changed
        link_sender.link_callback = lambda peer, up: hook_host._files_link(peer, up)

        link_sender.start(restarted_cfg)
        self.assertTrue(h.wait_for(lambda: link_sender.connected))
        link = next(iter(link_sender.links.key_route_links()))

        expected = []
        for cycle in range(3):
            self.assertTrue(h.wait_for(lambda: link.key_route_ready('media_play_pause')))
            self.assertFalse(link_sender.keyboard_redirecting)
            self.assertEqual(app.server.key_route_status()['media_play_pause'], 'ready')
            for down in (True, False):
                self.assertTrue(app._on_hook_key('media_play_pause', down, 0xB3))
            expected.extend([('key', 'media_play_pause', True), ('key', 'media_play_pause', False)])
            self.assertTrue(h.wait_for(lambda: [item for item in machine.injected()
                if item[0] == 'key'] == expected))
            if cycle == 0:
                old_session = link._session
                link.drop('Synthetic peer reconnect')
                self.assertTrue(h.wait_for(lambda: link.live() and link._session is not old_session))
            elif cycle == 1:
                target_setup_holder[0] = build_target_setup('target-fresh.json')
                old_session = link._session
                link.drop('Synthetic target restart')
                self.assertTrue(h.wait_for(lambda: link.live() and link._session is not old_session))


if __name__ == '__main__':
    unittest.main()
