"""Bundle import isolation without importing native frameworks."""

from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools.installed_mac_harness import BundleImports


class BundleImportTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.bundle = Path(self.directory.name) / 'Fixture.app'
        resources = self.bundle / 'Contents/Resources'
        (resources / 'lib').mkdir(parents=True)
        self.archive = resources / f'lib/python{sys.version_info.major}{sys.version_info.minor}.zip'
        with zipfile.ZipFile(self.archive, 'w') as archive:
            archive.writestr('synthetic_bundled_module.py', 'VALUE = 42\n')
        self.finder = BundleImports(self.bundle)

    def test_module_resolves_from_the_archive_and_native_path_is_explicit(self):
        spec = self.finder.find_spec('synthetic_bundled_module')
        self.assertTrue(Path(spec.origin).is_relative_to(self.archive.resolve()))
        self.assertEqual(Path(self.finder.paths[-1]).name, 'lib-dynload')
        self.assertEqual(self.finder.paths[-1], str(self.finder.dynamic))

    def test_missing_production_module_cannot_fall_back_to_the_checkout(self):
        with self.assertRaisesRegex(ModuleNotFoundError, 'absent from the bundle'):
            self.finder.find_spec('kvm_bridge_app')
        self.assertIsNone(self.finder.find_spec('an_unrelated_test_dependency'))

    def test_loaded_native_runtime_is_rejected_instead_of_mixing_runtimes(self):
        with patch.dict(sys.modules, {'objc': object()}):
            with self.assertRaisesRegex(RuntimeError, 'before application imports'):
                self.finder.roots.add('objc')
                self.finder.install()

    def test_wrong_python_archive_is_rejected_before_importing_code(self):
        self.archive.unlink()
        with self.assertRaisesRegex(RuntimeError, 'same Python major/minor'):
            BundleImports(self.bundle)

    def test_preloaded_theme_and_settings_cannot_bypass_the_finder(self):
        for name in ('theme', 'settings_store'):
            with self.subTest(name=name), patch.dict(sys.modules, {name: object()}):
                with self.assertRaisesRegex(RuntimeError, name):
                    self.finder.install()

    def test_origin_check_rejects_source_modules_including_namespaced_mac_imports(self):
        for name in ('theme', 'settings_store', 'mac_app.bridge', 'core.effects'):
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'escaped the bundle'):
                self.finder.validate_modules({name: SimpleNamespace(__file__='/checkout/source.py')})
        self.finder.validate_modules({
            'theme': SimpleNamespace(__file__=str(self.finder.resources / 'lib/python312.zip/theme.pyc')),
            'core.tests.fixture': SimpleNamespace(__file__='/checkout/core/tests/fixture.py'),
            'mac_app.tests.fixture': SimpleNamespace(__file__='/checkout/mac_app/tests/fixture.py')})

    def test_parent_path_cannot_escape_bundle_prefix(self):
        origin = str(self.finder.resources / '../source.py')
        with self.assertRaisesRegex(RuntimeError, 'escaped the bundle'):
            self.finder.validate_modules({'theme': SimpleNamespace(__file__=origin)})
