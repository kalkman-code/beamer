"""Build the isolated stripped Node comparison; this never installs or registers an app."""

import sys
from pathlib import Path
from setuptools import setup
from py2app.build_app import py2app


class NodeBuild(py2app):
    def collect_recipedict(self):
        recipes = super().collect_recipedict()
        recipes.pop('tkinter', None)
        return recipes


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
PRODUCT_NAME = 'BeamerNode'
setup(name=PRODUCT_NAME, app=['node_entry.py'], cmdclass={'py2app': NodeBuild},
      py_modules=['node_shell_mac', 'clipboard_mac', 'desktop_mac', 'input_injector_mac', 'no_unlock'],
      options={'py2app': {'argv_emulation': False, 'packages': ['rumps', 'cffi', 'nacl'],
          'excludes': ['tkinter', '_tkinter', 'PySide6', 'kvm_bridge_app', 'bridge', 'wake', 'machines_panel',
                       'design_studio', 'settings_store', 'windows_input'],
          'includes': ['objc', 'AppKit', 'ApplicationServices', 'Quartz', 'Foundation', 'core.node_qualification'],
          'iconfile': '../Beamer.icns', 'plist': {'CFBundleName': 'BeamerNode',
              'CFBundleIdentifier': 'uk.co.kalkman.beamer.node-comparison', 'CFBundleVersion': '1',
              'LSMinimumSystemVersion': '10.15', 'LSUIElement': True, 'NSHighResolutionCapable': True}}})
