"""Native class registration must coexist before an application exists."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


class WindowImportTests(unittest.TestCase):
    def test_node_and_screen_view_import_in_either_order_without_application(self):
        source = Path(__file__).resolve().parents[1]
        root = source.parent
        code = '''
import ctypes
import importlib
import json
import sys
import AppKit
def refuse(*args, **kwargs):
    raise AssertionError('Application or window activation is forbidden')
AppKit.NSApplication.sharedApplication = refuse
for method in ('orderFrontRegardless', 'orderFront_', 'makeKeyAndOrderFront_', 'makeKeyWindow'):
    setattr(AppKit.NSWindow, method, refuse)
for name in sys.argv[1:]:
    importlib.import_module(name)
assert not ctypes.c_void_p.in_dll(ctypes.CDLL(None), 'NSApp').value
print(json.dumps({'modules': sys.argv[1:], 'application_initialised': False}))
'''
        for modules in (('node_window', 'screen_view_window'), ('screen_view_window', 'node_window')):
            with self.subTest(modules=modules):
                env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(source), str(root))),
                           PYTHONDONTWRITEBYTECODE='1')
                result = subprocess.run([sys.executable, '-B', '-c', code, *modules],
                                        env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)['modules'], list(modules))


if __name__ == '__main__':
    unittest.main()
