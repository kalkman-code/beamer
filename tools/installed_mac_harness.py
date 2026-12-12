"""Import a py2app bundle for synthetic tests without running its entry point."""

import importlib.abc
import importlib.machinery
import hashlib
from pathlib import Path
import sys
import zipfile


class BundleImports(importlib.abc.MetaPathFinder):
    def __init__(self, bundle):
        self.resources = Path(bundle).resolve() / 'Contents/Resources'
        self.archive = self.resources / f'lib/python{sys.version_info.major}{sys.version_info.minor}.zip'
        if not self.archive.is_file():
            raise RuntimeError('Use the same Python major/minor version as the bundle.')
        self.dynamic = self.resources / f'lib/python{sys.version_info.major}.{sys.version_info.minor}/lib-dynload'
        with zipfile.ZipFile(self.archive) as archive:
            self.roots = {name.split('/')[0].removesuffix('.pyc').removesuffix('.py') for name in archive.namelist()}
        self.roots.update(path.stem for path in self.resources.glob('*.py'))
        root = Path(__file__).resolve().parents[1]
        self.production = {path.stem for folder in (root, root / 'mac_app') for path in folder.glob('*.py')}
        self.paths = [str(self.resources), str(self.archive), str(self.dynamic)]

    def identity(self):
        return dict(version=(self.resources / 'VERSION').read_text().strip(),
                    source_sha=(self.resources / 'SOURCE_SHA').read_text().strip(),
                    source_sha256=hashlib.sha256((self.resources / 'kvm_bridge_app.py').read_bytes()).hexdigest(),
                    archive_sha256=hashlib.sha256(self.archive.read_bytes()).hexdigest())

    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'core.tests':
            return importlib.machinery.PathFinder.find_spec(fullname, [str(Path(__file__).resolve().parents[1] / 'core')])
        if '.' not in fullname and fullname in self.roots:
            return importlib.machinery.PathFinder.find_spec(fullname, self.paths)
        if '.' not in fullname and fullname in self.production:
            raise ModuleNotFoundError(f'Production module {fullname!r} is absent from the bundle')
        return None

    def install(self):
        conflicts = (self.production | {'core', 'objc', 'AppKit'}).intersection(sys.modules)
        if conflicts:
            raise RuntimeError(f'Install bundle imports before application imports: {sorted(conflicts)}')
        # py2app's generated extension stubs search sys.path for a literal lib-dynload
        # folder. Package __path__ alone cannot satisfy objc/CoreText's loaders.
        sys.path[:0] = self.paths
        sys.meta_path.insert(0, self)
        return self

    def validate_modules(self, modules):
        for name, module in tuple(modules.items()):
            production = ('.' not in name and name in self.production) or name == 'core' or name.startswith(('core.', 'mac_app.'))
            fixture = name == 'core.tests' or name.startswith(('core.tests.', 'mac_app.tests.')) or name == 'mac_app.tests'
            if not production or fixture:
                continue
            origin = getattr(module, '__file__', None) or getattr(getattr(module, '__spec__', None), 'origin', None)
            if origin is None or not Path(origin).resolve().is_relative_to(self.resources):
                raise RuntimeError(f'Production module {name!r} escaped the bundle: {origin}')


def install(bundle='/Applications/Beamer.app'):
    return BundleImports(bundle).install()
