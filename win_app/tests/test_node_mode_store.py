import copy
import json
from pathlib import Path
import tempfile
import unittest

import app_config
from core import node_mode as node
from core.tests.test_node_mode import PARENT


class NodeStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'settings.json'
        app_config.save_config(self.path, app_config.default_config())
        settings = app_config.load_settings(self.path)
        settings['peers'] = [{'id': PARENT, 'name': 'Synthetic parent', 'platform': 'macos',
                              'token': 'synthetic-pairing', 'host': '192.0.2.1', 'port': 24820,
                              'send': True, 'allow_drive': True, 'in_use': True, 'from_1_4': True}]
        app_config.write_settings(self.path, settings)

    def enrol(self):
        policy = node.policy_from_settings(app_config.load_settings(self.path), 'pc')
        return app_config.node_transaction(self.path, lambda value: node.begin_enrolment(
            value, PARENT, 1, policy, local_consent=True, supported=[node.CAPABILITY]))

    def test_node_record_survives_restart_without_profile_migration_or_rewrite(self):
        enrolled = self.enrol()
        before = self.path.read_bytes()
        self.assertEqual(app_config.load_settings(self.path), enrolled)
        self.assertEqual(self.path.read_bytes(), before)

    def test_pc_policy_carries_and_applies_shortcut_colour(self):
        settings = app_config.load_settings(self.path)
        settings['shortcut_colour'] = 'signal'
        policy = node.policy_from_settings(settings, 'pc')
        self.assertEqual(policy['values']['shortcut_colour'], 'signal')
        staged = app_config.node_transaction(self.path, lambda value: node.begin_enrolment(
            value, PARENT, 1, policy, local_consent=True, supported=[node.CAPABILITY]))
        active = app_config.node_transaction(self.path, lambda value: node.acknowledge(
            value, PARENT, node.acknowledgement(staged), platform='pc'))
        self.assertEqual(active['shortcut_colour'], 'signal')
        self.assertEqual(app_config.load_settings(self.path)['shortcut_colour'], 'signal')

    def test_link_refresh_preserves_exact_managed_display_target(self):
        settings = app_config.load_settings(self.path)
        own = settings['machine_id']
        settings['layout'] = {
            own: {'x': 0, 'y': 0, 'w': 160, 'h': 100, 'displays': {
                'one': {'x': 0, 'y': 0, 'w': 1920, 'h': 1080},
                'two': {'x': 1920, 'y': 0, 'w': 1920, 'h': 1080}}},
            PARENT: {'x': 160, 'y': 0, 'w': 80, 'h': 100}}
        app_config.write_settings(self.path, settings)
        target = dict(peer=PARENT, display='two', side='right', methods=['edge'],
                      parts=['start', 'middle', 'end'], corner='top_right')
        policy = node.policy_from_settings(app_config.load_settings(self.path), 'pc', targets=[target],
                                            permissions=['input'], displays=['one', 'two'])
        staged = app_config.node_transaction(self.path, lambda value: node.begin_enrolment(
            value, PARENT, 1, policy, local_consent=True, supported=[node.CAPABILITY],
            permissions=['input'], displays=['one', 'two']))
        active = app_config.node_transaction(self.path, lambda value: node.acknowledge(
            value, PARENT, node.acknowledgement(staged), permissions=['input'],
            displays=['one', 'two'], platform='pc'))
        changed = copy.deepcopy(active)
        changed['peers'][0]['host'] = '192.0.2.55'
        app_config.write_settings(self.path, changed)
        saved = app_config.load_settings(self.path)
        self.assertEqual(saved['zones'], active['zones'])
        self.assertEqual({zone['display'] for zone in saved['zones']}, {'two'})

    def test_generic_write_cannot_change_managed_preferences_or_remove_role(self):
        self.enrol()
        before = self.path.read_bytes()
        for change in ('preference', 'authority'):
            settings = copy.deepcopy(app_config.load_settings(self.path))
            if change == 'preference':
                settings['resistance_px'] = 321
            else:
                settings.pop('node_mode')
            with self.subTest(change=change), self.assertRaises(app_config.SettingsFileError):
                app_config.write_settings(self.path, settings)
            self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_node_never_migrates_or_writes_defaults(self):
        settings = app_config.load_settings(self.path)
        settings['node_mode'] = {'schema': 4, 'role': 'node'}
        self.path.write_text(json.dumps(settings))
        before = self.path.read_bytes()
        with self.assertRaises(app_config.SettingsFileError):
            app_config.load_settings(self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_local_exit_persists_revocation_and_keeps_all_remote_grants_off(self):
        self.enrol()
        saved = app_config.node_transaction(self.path, node.leave)
        self.assertEqual(node.runtime_role(saved), 'full')
        self.assertFalse(saved['peers'][0]['allow_drive'])
        self.assertEqual(saved['node_revocations'][PARENT], 1)

    def test_safe_recovery_never_reimports_old_pairing_from_legacy_config(self):
        legacy = app_config.config_to_dict(app_config.default_config())
        legacy.update(mac_host='192.0.2.9', auth_token='synthetic-old-pairing')
        self.path.with_name('config.json').write_text(json.dumps(legacy))
        app_config.node_transaction(self.path, lambda value: node.recover_full(value, local_consent=True))
        self.assertEqual(app_config.load_settings(self.path)['peers'], [])
