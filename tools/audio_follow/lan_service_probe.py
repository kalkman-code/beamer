"""Run an owned-tone LAN proof with a fresh in-memory test pairing key."""

import argparse
import base64
import json
import os
from pathlib import Path
import select
import shlex
import subprocess
import sys
import threading


def run(args):
    windows = args.remote_platform == 'windows'
    worktree = ('"' + args.remote_worktree.replace('"', '') + '"' if windows
                else shlex.quote(args.remote_worktree))
    update = (f'git -C {worktree} diff --quiet && git -C {worktree} diff --cached --quiet'
              f' && git -C {worktree} fetch origin'
              f' && git -C {worktree} checkout --detach --quiet {shlex.quote(args.remote_ref)}')
    updated = subprocess.run(['ssh', '-o', 'BatchMode=yes', args.remote, update],
                             capture_output=True, timeout=20)
    if updated.returncode:
        raise RuntimeError('The dedicated audio test worktree could not be updated safely')
    env = os.environ.copy()
    env['AUDWIRE_TEST_TOKEN'] = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip('=')
    probe = str(Path(__file__).with_name('service_probe.py'))
    server = subprocess.Popen([sys.executable, '-B', probe, 'receive', '--seconds', str(args.seconds),
                               '--host', args.local_ip, '--peer-ip', args.remote_ip,
                               '--mac-helper', args.mac_helper, '--output', args.output,
                               '--latency-budget-ms', str(args.latency_budget_ms),
                               *(['--trace'] if args.trace else []),
                               *(['--result', args.receiver_result] if args.receiver_result else [])],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    client = None
    # Drain the receiver's stderr while it runs: its drop-trace warnings filled the 64 KB pipe on a
    # lossy link, and the blocked write stalled the receiver's control thread until a renewal
    # reply from the receiving Mac was late and the stream ended.
    receiver_tail = bytearray()
    def drain_receiver_errors():
        for line in iter(server.stderr.readline, b''):
            receiver_tail.extend(line)
            del receiver_tail[:-65536]
    drainer = threading.Thread(target=drain_receiver_errors, daemon=True)
    drainer.start()
    try:
        if not select.select([server.stdout], [], [], 10)[0] or server.stdout.readline() != b'ready\n':
            raise RuntimeError('The explicit Mac synthetic receiver did not become ready')
        if windows:
            def psquote(value):
                return "'" + value.replace("'", "''") + "'"
            script = (f'Set-Location {psquote(args.remote_worktree)}; '
                f'$env:AUDWIRE_TEST_TOKEN={psquote(env["AUDWIRE_TEST_TOKEN"])}; '
                f'$env:AUD1_OPUS_LIBRARY={psquote(args.remote_opus)}; '
                f'& {psquote(args.remote_python)} -B tools/audio_follow/service_probe.py send-windows '
                f'--host {psquote(args.local_ip)} --seconds {args.seconds} '
                f'--windows-helper {psquote(args.windows_helper)}'
                f'{" --windows-app-wav " + psquote(args.windows_app_wav) if args.windows_app_wav else ""}'
                f'{" --trace" if args.trace else ""}; exit $LASTEXITCODE')
            remote_command = 'pwsh -NoProfile -NonInteractive -Command "' + script + '"'
        else:
            remote_command = (
                f'cd {worktree} && AUDWIRE_TEST_TOKEN={shlex.quote(env["AUDWIRE_TEST_TOKEN"])}'
                f' AUD1_OPUS_LIBRARY={shlex.quote(args.remote_opus)} {shlex.quote(args.remote_python)}'
                ' -B tools/audio_follow/service_probe.py'
                f' send-linux --host {shlex.quote(args.local_ip)} --seconds {args.seconds}'
                f'{" --trace" if args.trace else ""}')
        client = subprocess.Popen(['ssh', '-o', 'BatchMode=yes', args.remote, remote_command],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        source_out, source_err = client.communicate(timeout=args.seconds + 30)
        receiver_out = server.stdout.read()
        server.wait(timeout=15)
        drainer.join(5)
        receiver_err = bytes(receiver_tail)
        def parsed(value):
            try:
                return json.loads(value.decode().strip().splitlines()[-1])
            except (ValueError, IndexError):
                return None
        result = dict(source_exit=client.returncode, receiver_exit=server.returncode,
                    source=parsed(source_out), receiver=parsed(receiver_out),
                    source_error=source_err.decode(errors='replace')[-4096:],
                    receiver_error=receiver_err.decode(errors='replace')[-4096:],
                    measurement='receiver-clock UDP-to-native-submit only; host clocks are not synchronised')
        if args.result:
            Path(args.result).write_text(json.dumps(result, sort_keys=True) + '\n')
        return result
    finally:
        for process in (client, server):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--remote', required=True)
    parser.add_argument('--remote-worktree', required=True)
    parser.add_argument('--remote-ref', default='origin/feat/1.6.0-audq1')
    parser.add_argument('--remote-platform', choices=('linux', 'windows'), default='linux')
    parser.add_argument('--remote-python', default='python3')
    parser.add_argument('--remote-opus', default='libopus.so.0')
    parser.add_argument('--windows-helper')
    parser.add_argument('--result')
    parser.add_argument('--receiver-result')
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--latency-budget-ms', type=int, choices=(100, 200), default=100)
    parser.add_argument('--local-ip', required=True)
    parser.add_argument('--remote-ip', required=True)
    parser.add_argument('--mac-helper', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--seconds', type=int, default=30, choices=range(1, 1801))
    parser.add_argument('--windows-app-wav', help='Windows path of a WAV a real app loops as the source')
    args = parser.parse_args()
    if args.remote_platform == 'windows' and not args.windows_helper:
        parser.error('--windows-helper is required for a Windows source')
    if args.remote_platform == 'windows' and args.seconds > 30 and not args.windows_app_wav:
        parser.error('the owned Windows tone stops at 45 seconds; use --windows-app-wav for longer runs')
    result = run(args)
    print(json.dumps(result, sort_keys=True))
    if (result['source_exit'] or result['receiver_exit']
            or (result['receiver'] or {}).get('status') != 'ok'):
        raise SystemExit(4)


if __name__ == '__main__':
    main()
