import argparse
import json
import logging
import os
from pathlib import Path
import signal
import sys

from beamerd.runtime import ServerRuntime, ServerState, local_request
from core.server_actions import ActionError, ActionRegistry


def main(argv=None):
    parser = argparse.ArgumentParser(prog='beamerd')
    parser.add_argument('--state', type=Path, default=Path.home() / '.local/state/beamerd')
    commands = parser.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init')
    init.add_argument('--name', required=True)
    doctor = commands.add_parser('doctor')
    doctor.add_argument('--config', type=Path, required=True)
    serve = commands.add_parser('serve')
    serve.add_argument('--config', type=Path, required=True)
    serve.add_argument('--bind', default='127.0.0.1')
    serve.add_argument('--port', type=int, default=24830)
    serve.add_argument('--pair-port', type=int, default=24831)
    pair = commands.add_parser('pair')
    pair.add_argument('--address', required=True)
    revoke = commands.add_parser('revoke')
    revoke.add_argument('peer')
    for name in ('status', 'peers', 'reload', 'cancel-pairing'):
        commands.add_parser(name)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        if args.command == 'init':
            ServerState.initialise(args.state, args.name)
            print('Server identity initialised')
        elif args.command == 'doctor':
            ServerState(args.state)
            registry = ActionRegistry.load(args.config)
            print(f'Configuration valid: {len(registry.actions)} named actions; server_v2 proof required')
        elif args.command == 'serve':
            if sys.platform != 'linux':
                raise ActionError('The service package targets Linux; use host tests on other systems')
            if not 1 <= args.port <= 65535 or not 1 <= args.pair_port <= 65535 or args.port == args.pair_port:
                raise ActionError('Configure distinct valid link and pairing ports')
            runtime = ServerRuntime(args.state, args.config, bind=args.bind, port=args.port, pair_port=args.pair_port)
            for event in (signal.SIGTERM, signal.SIGINT):
                signal.signal(event, lambda *_: runtime.stop_event.set())
            try:
                runtime.start()
                runtime.stop_event.wait()
            finally:
                runtime.close()
        else:
            request = {'command': args.command}
            if args.command == 'pair':
                if not sys.stdout.isatty():
                    raise ActionError('Pairing codes are shown only in an attended terminal')
                request['address'] = args.address
            elif args.command == 'revoke':
                request['peer'] = args.peer
            response = local_request(args.state, request)
            if 'error' in response:
                raise ActionError(response['error'])
            print(json.dumps(response, ensure_ascii=False))
        return 0
    except (ValueError, OSError) as exc:
        print('beamerd: ' + (str(exc) if isinstance(exc, ActionError) else 'Server operation refused'), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
