"""Upgrade cases from local v1.5.18 ed8a6a8e, generated and saved by its real code."""

import copy
import errno
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import portable_runtime, profile_preferences, profiles
from core.portable_store import PortableStore

ROOT = Path(__file__).resolve().parents[2]
# A portable upgrade keeps the 1.6.0 rollback and the global-profile copy, both encrypted.
UPGRADED_NAMES = {'settings.beamer', 'settings.beamer.before-1.6.0',
                  'settings.beamer' + profile_preferences.BACKUP_SUFFIX}
FIXTURE = Path(__file__).with_name('fixtures') / 'upgrade_1518.json'
A = 'AQEBAQEBAQEBAQEBAQEBAQ'
B = 'AgICAgICAgICAgICAgICAg'
PASSWORD = 'Synthetic upgrade passphrase'


def legacy_settings():
    return json.loads(FIXTURE.read_text(encoding='utf-8'))


def windows_settings():
    sys.path.insert(0, str(ROOT / 'win_app'))
    try:
        import app_config
        return app_config
    finally:
        sys.path.pop(0)


class UpgradeAssertions(unittest.TestCase):
    def assert_pairings_and_settings(self, saved, original):
        self.assertEqual(saved['machine_id'], original['machine_id'])
        self.assertEqual(saved['layout'], original['layout'])
        self.assertEqual(saved['upgrade_fixture_setting'], {'keep': ['saved', 1518]})
        self.assertTrue(saved['hide_addresses'])
        for held, actual in zip(original['peers'], saved['peers'], strict=True):
            for key in ('id', 'token', 'host', 'port', 'send', 'allow_drive', 'paired_with', 'paired_at'):
                self.assertEqual(actual[key], held[key], key)


class Upgrade1518Tests(UpgradeAssertions):
    def test_installed_1518_backup_failure_aborts_migration(self):
        from core.tests.test_mobile_pairing_config import disk_adapters
        original = json.dumps(legacy_settings()).encode()
        app_config = windows_settings()
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            store, _qt, path = disk_adapters(Path(folder))
            for target, load in ((store.path, store.load_settings),
                                 (path, lambda: app_config.load_settings(path))):
                with self.subTest(platform=target.parent.name):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(original)
                    with mock.patch.object(app_config.shutil, 'copyfile', side_effect=OSError('backup denied')):
                        with self.assertRaisesRegex(OSError, 'backup denied'):
                            load()
                    self.assertEqual(target.read_bytes(), original)
                    self.assertFalse(target.with_name('settings.json.before-1.6.0').exists())

    def test_installed_1518_json_keeps_exact_rollback_beside_an_older_backup(self):
        from core.tests.test_mobile_pairing_config import disk_adapters
        source = legacy_settings()
        original = (json.dumps(source, indent=2) + '\n').encode()
        app_config = windows_settings()
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            store, _qt, path = disk_adapters(Path(folder))
            for target, load, save in (
                    (store.path, store.load_settings, store.save_settings),
                    (path, lambda: app_config.load_settings(path),
                     lambda settings: app_config.write_settings(path, settings))):
                with self.subTest(platform=target.parent.name):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(original)
                    older = target.with_name('settings.json.before-1.5.5')
                    older.write_bytes(b'Older synthetic rollback')
                    saved = load()
                    save(saved)
                    backup = target.with_name('settings.json.before-1.6.0')
                    self.assertTrue(backup.exists(), 'first 1.6 write must preserve the 1.5.18 source')
                    self.assertEqual(backup.read_bytes(), original)
                    saved['name'] = 'Later edit'
                    save(saved)
                    self.assertEqual(backup.read_bytes(), original)
                    self.assertEqual(older.read_bytes(), b'Older synthetic rollback')

    def test_saved_1518_preferences_survive_both_disk_loaders_and_saves(self):
        from core.tests.test_mobile_pairing_config import disk_adapters
        source = legacy_settings()
        choices = dict(language='it', pointer_speed=1.7, scroll_speed=1.3,
                       reverse_scroll=True, check_updates=False, hide_addresses=True)
        source.update(choices)
        app_config = windows_settings()
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            store, _qt, path = disk_adapters(Path(folder))
            for target, load, save in (
                    (store.path, store.load_settings, store.save_settings),
                    (path, lambda: app_config.load_settings(path),
                     lambda settings: app_config.write_settings(path, settings))):
                with self.subTest(platform=target.parent.name):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(source), encoding='utf-8')
                    saved = load()
                    self.assert_pairings_and_settings(saved, source)
                    save(saved)
                    reloaded = load()
                    for key, value in choices.items():
                        self.assertEqual(reloaded[key], value, key)
                    self.assertEqual(reloaded['crossing_own']['row'], source['crossing_own']['row'])

    def test_valid_1518_profiles_are_accepted_without_rebuilding(self):
        original = legacy_settings()
        # Isolate shape validation from the missing-notch default drift in item 3.
        original['peers'][0]['notch_return'] = False
        self.assertTrue(profiles._local_shape(original['crossing_own'], original['crossing_desk']))
        for shared in (False, True):
            with self.subTest(shared=shared):
                source = copy.deepcopy(original)
                source['crossing_desk']['on']['value'] = shared
                saved, notes = profiles.before_load(source, now=200)
                saved, _ = profiles.after_load(saved, platform='pc', now=200, app='1.6.0')
                self.assertEqual(notes, [])
                self.assertNotIn('crossing_own_unreadable', saved)
                self.assertNotIn('crossing_desk_unreadable', saved)
                for key in ('row', 'saved', 'shake', 'shake_sensitivity'):
                    self.assertEqual(saved['crossing_own'][key], source['crossing_own'][key])
                for pid, profile in source['crossing_desk']['profiles'].items():
                    for key, value in profile.items():
                        self.assertEqual(saved['crossing_desk']['profiles'][pid][key], value, (pid, key))
                self.assert_pairings_and_settings(saved, source)

    def test_malformed_state_is_retained_exactly_and_pairings_survive(self):
        source = legacy_settings()
        source['crossing_desk']['profiles'][profiles.DESK_ID]['rows'][A]['value'][B]['ways']['thirds'] = []
        self.assertFalse(profiles._local_shape(source['crossing_own'], source['crossing_desk']))
        saved, notes = profiles.before_load(source, now=200)
        self.assertEqual(notes, ['upgraded'])
        self.assertEqual(saved['crossing_own_unreadable'], source['crossing_own'])
        self.assertEqual(saved['crossing_desk_unreadable'], source['crossing_desk'])
        self.assert_pairings_and_settings(saved, source)

    def test_first_16_load_does_not_invent_an_older_version_edit(self):
        source = legacy_settings()
        self.assertNotIn('notch_return', source['peers'][0])
        self.assertFalse(source['crossing_own']['applied'][B]['notch_return'])
        for platform in ('pc', 'mac', 'linux'):
            with self.subTest(platform=platform):
                saved, notes = profiles.before_load(source, now=200)
                self.assertNotIn('older_version', notes)
                saved, _ = profiles.after_load(saved, platform=platform, now=200, app='1.6.0')
                self.assertEqual(saved['crossing_own']['row'], source['crossing_own']['row'])
                self.assertEqual(saved['crossing_own']['saved'], source['crossing_own']['saved'])
                self.assertFalse(saved['peers'][0]['notch_return'])
                for pid, profile in source['crossing_desk']['profiles'].items():
                    self.assertEqual(saved['crossing_desk']['profiles'][pid]['rows'], profile['rows'])
                again, notes = profiles.before_load(saved, now=201)
                self.assertEqual(notes, [])
                self.assertEqual(again['crossing_own']['saved'], source['crossing_own']['saved'])
                self.assert_pairings_and_settings(saved, source)

    def test_real_older_version_edit_still_reaches_active_profile(self):
        source = legacy_settings()
        source['peers'][0]['ways']['thirds'] = ['middle']
        saved, notes = profiles.before_load(source, now=200)
        self.assertIn('older_version', notes)
        row = saved['crossing_desk']['profiles'][profiles.DESK_ID]['rows'][A]['value']
        self.assertEqual(row[B]['ways']['thirds'], ['middle'])
        self.assertFalse(row[B]['notch_return'])

    def test_new_peer_keeps_16_default_and_explicit_legacy_choice_wins(self):
        source = legacy_settings()
        source['peers'][0]['notch_return'] = True
        new_peer = 'BQUFBQUFBQUFBQUFBQUFBQ'
        source['peers'].append(dict(id=new_peer, port=24820, send=False, ways={'edge': False}))
        saved, notes = profiles.before_load(source, now=200)
        self.assertIn('older_version', notes)
        self.assertTrue(saved['crossing_own']['row'][B]['notch_return'])
        self.assertTrue(saved['crossing_own']['row'][new_peer]['notch_return'])

    def test_mac_disk_methods_preserve_pairings_and_crossing_rows(self):
        from core.tests.test_mobile_pairing_config import disk_adapters
        source = legacy_settings()
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            store, _qt, _path = disk_adapters(Path(folder))
            store.path.write_text(json.dumps(source), encoding='utf-8')
            saved = store.load_settings()
            self.assertEqual(store.profile_load_notes, set())
            self.assertEqual(saved['crossing_own']['saved'], source['crossing_own']['saved'])
            for pid, profile in source['crossing_desk']['profiles'].items():
                self.assertEqual(saved['crossing_desk']['profiles'][pid]['rows'], profile['rows'])
            self.assert_pairings_and_settings(saved, source)
            self.assertEqual(store.load_settings(), saved)

    def test_windows_disk_load_preserves_pairings_and_crossing_rows(self):
        app_config = windows_settings()
        source = legacy_settings()
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path = Path(folder) / 'settings.json'
            path.write_text(json.dumps(source), encoding='utf-8')
            saved = app_config.load_settings(path)
            self.assertEqual(app_config.load_notes(path), [])
            self.assertEqual(saved['crossing_own']['saved'], source['crossing_own']['saved'])
            for pid, profile in source['crossing_desk']['profiles'].items():
                self.assertEqual(saved['crossing_desk']['profiles'][pid]['rows'], profile['rows'])
            self.assert_pairings_and_settings(saved, source)
            self.assertEqual(app_config.load_settings(path), saved)


class PortableUpgrade1518Tests(UpgradeAssertions):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'data').mkdir()
        self.path = self.root / 'data' / 'settings.beamer'
        self.backup = self.path.with_name('settings.beamer.before-1.6.0')
        self.store = PortableStore(self.path)
        self.store.unlock(PASSWORD)
        self.addCleanup(self.store.lock)
        self.source = legacy_settings()
        self.store.write(self.source)
        self.original = self.path.read_bytes()
        for patcher in (mock.patch.object(portable_runtime, '_root', self.root),
                        mock.patch.object(portable_runtime, 'store', self.store),
                        mock.patch.object(portable_runtime, 'reserve_listener', return_value=24820)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app_config = windows_settings()

    def test_portable_profile_upgrade_keeps_exact_encrypted_rollback_once(self):
        saved = self.app_config.load_settings(self.path)
        self.assertTrue(self.backup.exists(), 'profile migration needs an encrypted rollback copy')
        self.assertEqual(self.backup.read_bytes(), self.original)
        rollback = PortableStore(self.backup)
        self.addCleanup(rollback.lock)
        rollback.unlock(PASSWORD)
        self.assertEqual(rollback.read(), self.source)
        self.store.lock()
        self.store.unlock(PASSWORD)
        self.assert_pairings_and_settings(self.store.read(), self.source)
        self.app_config.write_settings(self.path, saved)
        self.assertEqual(self.backup.read_bytes(), self.original)
        preferences_backup = self.path.with_name(self.path.name + profile_preferences.BACKUP_SUFFIX)
        self.assertEqual(preferences_backup.read_bytes(), self.original)
        self.assertEqual({p.name for p in self.path.parent.iterdir()}, UPGRADED_NAMES)
        for path in self.path.parent.iterdir():
            for secret in (b'b' * 43, b'c' * 43, b'Upgrade fixture'):
                self.assertNotIn(secret, path.read_bytes())

    @unittest.skipUnless(sys.platform == 'win32', 'Windows portable filesystem publication')
    def test_portable_upgrade_without_hard_links_keeps_readable_rollback_on_retry(self):
        with mock.patch.object(self.app_config.os, 'link',
                               side_effect=OSError(errno.ENOTSUP, 'Hard links unavailable')):
            saved = self.app_config.load_settings(self.path)
            self.assert_pairings_and_settings(saved, self.source)
            self.assertEqual(self.backup.read_bytes(), self.original)
            rollback = PortableStore(self.backup)
            self.addCleanup(rollback.lock)
            rollback.unlock(PASSWORD)
            self.assertEqual(rollback.read(), self.source)
            self.store.lock()
            self.store.unlock(PASSWORD)
            self.assertEqual(self.app_config.load_settings(self.path), saved)
            self.app_config.write_settings(self.path, saved)
        self.assertEqual(self.backup.read_bytes(), self.original)
        self.assertEqual({p.name for p in self.path.parent.iterdir()}, UPGRADED_NAMES)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows portable filesystem publication')
    def test_backup_publication_failure_preserves_vault_and_allows_retry(self):
        with mock.patch.object(self.app_config.os, 'rename', side_effect=OSError('rename denied')):
            with self.assertRaisesRegex(OSError, 'rename denied'):
                self.app_config.load_settings(self.path)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.store.read(), self.source)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assert_pairings_and_settings(self.app_config.load_settings(self.path), self.source)
        self.assertEqual(self.backup.read_bytes(), self.original)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows portable filesystem publication')
    def test_backup_publication_race_never_replaces_existing_rollback(self):
        existing = self.original
        self.store.write(self.source)
        self.assertNotEqual(self.path.read_bytes(), existing)
        rename = self.app_config.os.rename

        def publish_with_competing_backup(source, destination):
            self.backup.write_bytes(existing)
            return rename(source, destination)

        with mock.patch.object(self.app_config.os, 'rename', side_effect=publish_with_competing_backup):
            self.assert_pairings_and_settings(self.app_config.load_settings(self.path), self.source)
        self.assertEqual(self.backup.read_bytes(), existing)
        rollback = PortableStore(self.backup)
        self.addCleanup(rollback.lock)
        rollback.unlock(PASSWORD)
        self.assertEqual(rollback.read(), self.source)
        self.assertEqual({p.name for p in self.path.parent.iterdir()}, UPGRADED_NAMES)

    def test_backup_failure_aborts_migration_without_touching_vault(self):
        with mock.patch.object(self.app_config.shutil, 'copyfile', side_effect=OSError('backup denied')):
            with self.assertRaisesRegex(OSError, 'backup denied'):
                self.app_config.load_settings(self.path)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.store.read(), self.source)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_failed_migration_write_retains_original_and_readable_backup(self):
        with mock.patch('core.portable_store.os.replace', side_effect=OSError('replace denied')):
            with self.assertRaisesRegex(OSError, 'replace denied'):
                self.app_config.load_settings(self.path)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.store.read(), self.source)
        self.assertTrue(self.backup.exists(), 'failed migration must retain its rollback copy')
        self.assertEqual(self.backup.read_bytes(), self.original)

    def test_fresh_16_settings_do_not_create_an_upgrade_backup(self):
        self.store.write({})
        saved = self.app_config.load_settings(self.path)
        self.app_config.write_settings(self.path, saved)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])


if __name__ == '__main__':
    unittest.main()
