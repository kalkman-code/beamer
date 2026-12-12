"""Stripped Node executable: no Full window or capture modules are imported."""

import argparse
from pathlib import Path
import sys

from core import node_receiver_runtime as node_mode


def main(argv=None):
    parser = argparse.ArgumentParser(description='Beamer receiver-only Node')
    parser.add_argument('--config', type=Path, default=Path.home() / 'Library/Application Support/Beamer/settings.json')
    parser.add_argument('--hidden', action='store_true')
    parser.add_argument('--node-relaunch', action='store_true')
    parser.add_argument('--qualify', type=Path)
    args = parser.parse_args(argv)
    role = node_mode.preflight(args.config)
    if role['role'] != 'node':
        raise SystemExit('Approve a parent in the Full app before using the stripped Node executable')
    if args.qualify:
        from core.node_qualification import qualify
        qualify(args.config, 'macos', args.qualify)
        return
    import node_shell_mac
    claim = node_mode.wait_for_claim(node_mode.claim_instance) if args.node_relaunch else node_mode.claim_instance()
    if claim is None:
        return
    def restart():
        # A stripped comparison cannot become Full. The ordinary app reads the saved Full role next launch.
        import rumps
        rumps.quit_application()
    try:
        node_shell_mac.run(args.config, app_version='node', restart=restart, hidden=args.hidden)
    finally:
        claim()


if __name__ == '__main__':
    main()
