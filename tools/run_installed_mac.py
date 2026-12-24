"""Run one synthetic test module against bundled production code."""

from tools import keychain_guard  # noqa: F401
import argparse
import json
import sys
import unittest

from tools.installed_mac_harness import install


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('module')
    parser.add_argument('--bundle', default='/Applications/Beamer.app')
    args = parser.parse_args()
    bundle = install(args.bundle)
    identity = bundle.identity()
    result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromName(args.module))
    bundle.validate_modules(sys.modules)
    for name in ('kvm_bridge_app', 'widgets', 'objc._objc', 'CoreText._manual', 'core.effects'):
        module = sys.modules.get(name)
        if module is not None:
            origin = getattr(module, '__file__', None) or getattr(getattr(module, '__spec__', None), 'origin', None)
            print(f'{name}: {origin}')
    if bundle.identity() != identity:
        raise RuntimeError('The installed bundle changed during the test; rerun against a stable bundle.')
    print('Bundle identity:', json.dumps(identity, sort_keys=True))
    if result.testsRun == 0:
        print('No tests executed; installed-bundle qualification failed.', file=sys.stderr)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())
