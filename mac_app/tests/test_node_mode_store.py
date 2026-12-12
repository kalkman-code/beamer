import copy
import json
from pathlib import Path
import tempfile
import unittest

from core import node_mode as node
from core.tests.test_node_mode import PARENT
from settings_store import SettingsError, SettingsStore, config_to_raw, editable_default_config


class NodeStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'settings.json'
        self.store = SettingsStore(self.path)
        self.store.save(config_to_raw(editable_default_config()))
        settings = self.store.current()
        settings['peers'] = [{'id': PARENT, 'name': 'Synthetic parent', 'platform': 'windows',
                              'token': 'synthetic-pairing', 'host': '192.0.2.1', 'port': 24820,
                              'send': True, 'allow_drive': True, 'in_use': True, 'from_1_4': True}]
        self.store.save_settings(settings)

    def enrol(self):
        policy = node.policy_from_settings(self.store.current(), 'mac')
        return self.store.node_transaction(lambda value: node.begin_enrolment(
            value, PARENT, 1, policy, local_consent=True, supported=[node.CAPABILITY]))

    def test_node_record_survives_restart_without_profile_migration_or_rewrite(self):
        enrolled = self.enrol()
        before = self.path.read_bytes()
        reloaded = SettingsStore(self.path).load_settings()
        self.assertEqual(reloaded, enrolled)
        self.assertEqual(self.path.read_bytes(), before)

    def test_link_metadata_updates_do_not_recompile_managed_policy(self):
        enrolled = self.enrol()
        changed = copy.deepcopy(enrolled)
        changed['peers'][0]['host'] = '192.0.2.55'
        saved = self.store.save_settings(changed)
        self.assertEqual(saved['node_mode'], enrolled['node_mode'])
        self.assertEqual(saved['zones'], enrolled['zones'])
        self.assertEqual(saved['peers'][0]['host'], '192.0.2.55')

    def test_link_refresh_preserves_exact_managed_display_target(self):
        settings = self.store.current()
        own = settings['machine_id']
        settings['layout'] = {
            own: {'x': 0, 'y': 0, 'w': 160, 'h': 100, 'displays': {
                'one': {'x': 0, 'y': 0, 'w': 1920, 'h': 1080},
                'two': {'x': 1920, 'y': 0, 'w': 1920, 'h': 1080}}},
            PARENT: {'x': 160, 'y': 0, 'w': 80, 'h': 100}}
        self.store.save_settings(settings)
        target = dict(peer=PARENT, display='two', side='right', methods=['edge'],
                      parts=['start', 'middle', 'end'], corner='top_right')
        policy = node.policy_from_settings(self.store.current(), 'mac', targets=[target],
                                            permissions=['input'], displays=['one', 'two'])
        staged = self.store.node_transaction(lambda value: node.begin_enrolment(
            value, PARENT, 1, policy, local_consent=True, supported=[node.CAPABILITY],
            permissions=['input'], displays=['one', 'two']))
        active = self.store.node_transaction(lambda value: node.acknowledge(
            value, PARENT, node.acknowledgement(staged), permissions=['input'],
            displays=['one', 'two'], platform='mac'))
        changed = copy.deepcopy(active)
        changed['peers'][0]['host'] = '192.0.2.55'
        saved = self.store.save_settings(changed)
        self.assertEqual(saved['zones'], active['zones'])
        self.assertEqual({zone['display'] for zone in saved['zones']}, {'two'})

    def test_generic_write_cannot_change_managed_preferences_or_remove_role(self):
        self.enrol()
        before = self.path.read_bytes()
        for change in ('preference', 'authority'):
            settings = copy.deepcopy(self.store.current())
            if change == 'preference':
                settings['crossing']['resistance_px'] = 321
            else:
                settings.pop('node_mode')
            with self.subTest(change=change), self.assertRaises(SettingsError):
                self.store.save_settings(settings)
            self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_node_never_migrates_or_writes_defaults(self):
        settings = self.store.current()
        settings['node_mode'] = {'schema': 4, 'role': 'node'}
        self.path.write_text(json.dumps(settings))
        before = self.path.read_bytes()
        with self.assertRaises(SettingsError):
            SettingsStore(self.path).load_settings()
        self.assertEqual(self.path.read_bytes(), before)

    def test_local_exit_persists_revocation_and_keeps_all_remote_grants_off(self):
        self.enrol()
        self.store.node_transaction(node.leave)
        self.assertEqual(node.runtime_role(self.store.current()), 'full')
        self.assertFalse(self.store.current()['peers'][0]['allow_drive'])
        self.assertEqual(self.store.current()['node_revocations'][PARENT], 1)

    def test_safe_recovery_never_reimports_old_pairing_from_legacy_config(self):
        legacy = config_to_raw(editable_default_config())
        legacy.update(host='192.0.2.9', auth_token='synthetic-old-pairing')
        self.path.with_name('config.json').write_text(json.dumps(legacy))
        self.store.node_transaction(lambda value: node.recover_full(value, local_consent=True))
        self.assertEqual(SettingsStore(self.path).load_settings()['peers'], [])
