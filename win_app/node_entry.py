"""Stripped Node executable; shared authority and receiver, without the Full UI or sender."""

import argparse
from pathlib import Path
import os
import sys

from core import node_receiver_runtime as node_mode


def main(argv=None):
    parser = argparse.ArgumentParser(description='Beamer receiver-only Node')
    base = os.environ.get('LOCALAPPDATA') or os.environ.get('XDG_CONFIG_HOME')
    parser.add_argument('--config', type=Path, default=(Path(base) if base else Path.home() / '.config') / 'Beamer/settings.json')
    parser.add_argument('--hidden', action='store_true')
    parser.add_argument('--node-relaunch', action='store_true')
    parser.add_argument('--qualify', type=Path)
    args = parser.parse_args(argv)
    if node_mode.preflight(args.config)['role'] != 'node':
        raise SystemExit('Approve a parent in the Full app before using the stripped Node executable')
    if args.qualify:
        from core.node_qualification import qualify
        qualify(args.config, 'windows' if sys.platform == 'win32' else 'linux', args.qualify)
        return
    import node_shell_qt
    release = node_mode.wait_for_claim(node_mode.claim_instance) if args.node_relaunch else node_mode.claim_instance()
    if release is None:
        return
    def restart():
        from PySide6.QtWidgets import QApplication
        QApplication.instance().quit()
    try:
        node_shell_qt.run(args.config, app_version='node', restart=restart, hidden=args.hidden)
    finally:
        release()


if __name__ == '__main__':
    main()
