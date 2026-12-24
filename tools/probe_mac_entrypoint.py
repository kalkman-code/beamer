"""Exercise py2app's __main__ identity without starting services or opening windows."""
import keychain_guard  # noqa: F401
import argparse
import importlib
import json
from pathlib import Path
import runpy
import sys


def probe(script):
    script = script.resolve()
    sys.path.insert(0, str(script.parent))
    entry = None

    class BeforeMain(Exception):
        pass

    def stop_before_main(frame, event, arg):
        nonlocal entry
        if event == 'call' and frame.f_code.co_name == 'main' and Path(frame.f_code.co_filename) == script:
            entry = frame.f_globals
            raise BeforeMain
        return stop_before_main

    previous = sys.gettrace()
    try:
        sys.settrace(stop_before_main)
        try:
            runpy.run_path(str(script), run_name='__main__')
        except BeforeMain:
            pass
    finally:
        sys.settrace(previous)
    if entry is None:
        raise AssertionError('The real entrypoint did not reach main()')
    # Overview.refresh and the shortcut editor both import this name after launch.
    canonical = importlib.import_module('kvm_bridge_app')
    assert canonical.__dict__ is entry, 'Launcher and lazy imports loaded different modules'
    assert canonical._GestureCaptureView is entry['_GestureCaptureView']
    assert canonical.accessibility_granted is entry['accessibility_granted']
    print(json.dumps({'result': 'PASS', 'entrypoint': str(script),
                      'same_module': True, 'services_started': False, 'windows_opened': False}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('script', type=Path)
    probe(parser.parse_args().script)
