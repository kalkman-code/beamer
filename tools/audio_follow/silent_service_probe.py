"""Owned synthetic silence over real AudioService control/UDP, with native Windows output."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import protocol
from core.audio_service import AudioService
from core.audio_runtime import WINDOWS_PLAYBACK_LEAD
from service_probe import A, B, continuous, epochs, network_session, report, settings, wait_hub


class SilentSource:
    def __init__(self):
        self.stop = threading.Event()
        self.due = time.monotonic()

    def read_frame(self, timeout):
        self.due += .01
        if self.stop.wait(max(0, self.due - time.monotonic())):
            raise EOFError('Synthetic source closed')
        return round(self.due * 1e9), bytes(1920)

    def close(self):
        self.stop.set()


class SilentAdapter:
    def __init__(self, mac_helper=None, seconds=30):
        self.mac_helper, self.seconds = mac_helper, seconds

    def snapshot(self):
        return dict(capture_available=True, playback_available=False, permission='ready',
                    route='owned-synthetic-silence', outputs=[])

    def set_sources(self, pids):
        if tuple(pids) != (os.getpid(),):
            raise ValueError('Only this synthetic source is allowed')

    def capture(self, pids):
        self.set_sources(pids)
        if self.mac_helper:
            if sys.platform != 'darwin':
                raise ValueError('Native Mac sender fixture requires macOS')
            from core.audio_macos import NativeAudioWorker
            return NativeAudioWorker([self.mac_helper, 'synthetic-silence', str(self.seconds + 30)])
        return SilentSource()


def passed(result):
    source = result.get('sender') or {}
    workers = source.get('workers') or []
    return (result.get('sender_exit') == 0 and result.get('receiver_exit') == 0
            and (result.get('receiver') or {}).get('status') == 'ok'
            and source.get('receiver_finished') is True and not source.get('service_error')
            and bool(workers) and all(w.get('sent', 0) > 0 and w.get('dropped') == 0
                                     and not w.get('error') for w in workers))


def run(args):
    trace = None
    from receipt_reporting import HostLoad, ReceiverDiagnostics, helper_result, track_holds
    diagnostics = ReceiverDiagnostics() if args.mode == 'receive' and not args.trace else None
    host_load = HostLoad() if args.mode == 'send' and sys.platform == 'darwin' else None
    if args.mode == 'receive':
        track_holds()
    if args.trace:
        import service_probe
        from pause_ledger import PauseLedger
        trace = PauseLedger()
        trace.install(service_probe)
    def finish(result):
        # Freeze owned producers before draining their final ledger slots.
        service.close()
        if service.thread is not None and service.thread.is_alive():
            raise RuntimeError('Synthetic audio control did not stop before ledger drain')
        if diagnostics:
            result['receiver_diagnostics'] = diagnostics.close()
        if host_load:
            result['host_load'] = host_load.close()
        if trace:
            result['pause_ledger'] = trace.report()
        return result
    with ExitStack() as setup:
        sending = args.mode == 'send'
        if sending:
            sock = socket.create_connection((args.host, args.port), timeout=10)
            setup.callback(sock.close)
            adapter = SilentAdapter(getattr(args, 'mac_sender_helper', None), args.seconds)
            service = AudioService(adapter=adapter, feature_enabled=True)
            setup.callback(service.close)
            if not service.select_sources(pids=(os.getpid(),)):
                raise RuntimeError('Synthetic source selection failed')
            service.configure(settings(destination=protocol.id_text(B)), [])
            service.resume()
        else:
            from core.audio_windows import WindowsAudioAdapter
            adapter = WindowsAudioAdapter(args.helper)
            setup.callback(adapter.close)
            native_events = []
            if args.trace:
                os.environ['BEAMER_NATIVE_TRACE'] = '1'
                from core.audio_windows import WindowsPlaybackWorker
                def drain_native(worker):
                    for line in iter(worker.process.stderr.readline, b''):
                        if line.startswith(b'{"native_trace":'):
                            native_events.append(json.loads(line))
                            del native_events[:-128]
                        else:
                            worker._stderr.extend(line)
                            del worker._stderr[:-4096]
                WindowsPlaybackWorker._drain_stderr = drain_native
            outputs = adapter.enumerate_outputs()
            if not outputs:
                raise RuntimeError('No active Windows output')
            output = args.output or outputs[0]['id']
            if output not in [item['id'] for item in outputs]:
                raise ValueError('Explicit output is unavailable')
            service = AudioService(platform='windows', adapter=adapter, feature_enabled=True)
            setup.callback(service.close)
            service.configure(settings(sources=[protocol.id_text(A)], output=output), [])
            service.resume()
            listener = socket.socket()
            setup.callback(listener.close)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((args.host, args.port))
            listener.listen(1)
            listener.settimeout(20)
            print('ready', flush=True)
            sock, address = listener.accept()
            setup.callback(sock.close)
            listener.close()
            if address[0] != args.peer_ip:
                raise ValueError('Unexpected synthetic peer')
        workers = []
        stopped = threading.Event()
        completed = threading.Event()
        # The runtime finally block owns teardown after setup succeeds.
        setup.pop_all()
    try:
        session = network_session(sock, sending)
        sock.settimeout(None)
        def post(message):
            try:
                protocol.send_msg(sock, session, message)
                return True
            except OSError:
                return False
        service.attach('synthetic', session, protocol.id_text(B if sending else A),
                       sock.getpeername()[0], ['audio_follow_v1'], post)
        def controls():
            try:
                while not stopped.is_set():
                    message = protocol.recv_msg(sock, session, limit=1024)
                    if message == {'type': 'audfix_done'}:
                        completed.set()
                        stopped.set()
                        return
                    service.handle('synthetic', message)
            except (OSError, ValueError, protocol.ProtocolError, protocol.ConnectionClosed):
                stopped.set()
        reader = threading.Thread(target=controls, daemon=True)
        reader.start()
        if sending:
            until = time.monotonic() + args.seconds + 25
            observed = {}
            while not stopped.wait(.05) and time.monotonic() < until:
                with service.lock:
                    for managed in service.product.streams.values():
                        worker = getattr(managed, 'worker', None)
                        if worker is not None and worker not in workers:
                            workers.append(worker)
                    observed.update(epochs(service))
            return finish(dict(mode='synthetic-silence-send', service_error=service._error,
                        receiver_finished=completed.is_set(), epochs=observed,
                        workers=[dict(sent=w.sent, dropped=w.dropped, error=w.error,
                            audio_scheduling=w.audio_scheduling,
                            audio_scheduling_error=w.audio_scheduling_error,
                            native_metrics=getattr(w, 'native_metrics', None)) for w in workers]))
        hub = wait_hub(service)
        first = time.monotonic() + 8
        while not hub.rendered and time.monotonic() < first:
            time.sleep(.01)
        if not hub.rendered:
            raise RuntimeError('No rendered synthetic media')
        measurements = continuous(service, hub, args.seconds, stopped)
        hub.stop.set()
        hub.thread.join(2)
        if hub.thread.is_alive():
            raise RuntimeError('Synthetic mixer did not stop')
        measurements.sample(hub)
        result = report(hub, args.seconds, same_clock=args.peer_ip == '127.0.0.1',
                        latency_budget_ms=args.latency_budget_ms, measurements=measurements)
        result['dropouts'] = {peer: source.stats.report()
                              for peer, source in hub.mixer.sources.items()}
        with hub.lock:
            result['receiver_streams'] = {peer: dict(received=stream.received,
                rejected=stream.rejected, last_rejection=stream.last_rejection,
                last_sequence=stream.last_sequence) for peer, stream in hub.streams.items()}
        result['receiver_epochs'] = epochs(service)
        result['service_error'] = service._error
        result['source_method'] = 'generated digital silence; no native capture or app consent'
        result['native_output'] = 'explicit Windows endpoint; generated digital silence'
        result['output'] = output
        result['receiver_udp_to_queue_admission_ms'] = result.pop('receiver_udp_to_native_submit_ms')
        if 'capture_to_native_submit_ms' in result:
            result['capture_to_queue_admission_ms'] = result.pop('capture_to_native_submit_ms')
        latency = result.get('capture_to_queue_admission_ms', result['receiver_udp_to_queue_admission_ms'])
        lead_ms = WINDOWS_PLAYBACK_LEAD * 1000
        result['native_lead_ms'] = lead_ms
        result['native_submission_p95_upper_estimate_ms'] = latency['p95'] + lead_ms if latency else None
        tail = result['tail_latency_ms']
        result['native_submission_tail_upper_estimate_ms'] = tail['p95'] + lead_ms if tail else None
        result['clock'] = 'receiver monotonic; Windows native submission is asynchronous'
        result['latency_limit'] = (f'Admission plus the {lead_ms:g} ms scheduling lead is a conservative estimate; '
                                   'native submission timestamps and acoustic output are not measured')
        # Admission is asynchronous. Drain before retaining the native helper's final counters.
        hub.stop.set()
        hub.thread.join(2)
        player = hub.player
        time.sleep(.08)
        result.update(helper_result(player))
        result['writer_expired'] = player.expired
        result['writer_written'] = player.written
        result['writer_pending'] = player.records.qsize()
        if result['helper_report'] is None:
            result['status'] = 'degraded'
            post({'type': 'audfix_done'})
            return finish(result)
        result['audio_scheduling'] = dict(mixer=hub.audio_scheduling, writer=player.audio_scheduling)
        result['native_trace'] = native_events
        result['native_record_gap'] = hub.submitted - result['helper_report']['submitted_frames'] // 480
        result['native_accounting'] = dict(
            admitted=hub.submitted, writer_expired=player.expired, writer_written=player.written,
            writer_pending=player.records.qsize(), helper_received=result['helper_report']['received_records'],
            helper_expired=result['helper_report']['expired_records'],
            helper_submitted=result['helper_report']['submitted_frames'] // 480)
        accounting = result['native_accounting']
        result['native_accounting_ok'] = (
            accounting['admitted'] == accounting['writer_expired'] + accounting['writer_written']
            and not accounting['writer_pending']
            and accounting['writer_written'] == accounting['helper_received']
            == accounting['helper_expired'] + accounting['helper_submitted'])
        player.close()
        result['audio_scheduling'].update(mixer_released=hub.audio_scheduling_released,
                                         writer_released=player.audio_scheduling_released)
        if (not all(result['audio_scheduling'].values()) or not result['native_accounting_ok']
                or result['helper_exit'] or result['native_record_gap']
                or result['helper_report'].get('expired_records')
                or result['helper_report'].get('underruns')
                or result['native_submission_p95_upper_estimate_ms'] is None
                or result['native_submission_p95_upper_estimate_ms'] >= args.latency_budget_ms
                or result['native_submission_tail_upper_estimate_ms'] >= args.latency_budget_ms):
            result['status'] = 'degraded'
        post({'type': 'audfix_done'})
        return finish(result)
    finally:
        stopped.set()
        service.close()
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()


def lan(args):
    # The pairing exists only in these two children; no installed settings are read.
    env = os.environ.copy()
    env['AUDWIRE_TEST_TOKEN'] = protocol.id_text(os.urandom(32))
    def quote(value):
        return "'" + value.replace("'", "''") + "'"
    if args.mode == 'local':
        command = [sys.executable, '-B', __file__, 'receive', '--host', '127.0.0.1',
            '--peer-ip', '127.0.0.1', '--port', str(args.port), '--seconds', str(args.seconds),
            '--helper', args.helper, '--latency-budget-ms', str(args.latency_budget_ms)]
        if args.trace:
            command.append('--trace')
    else:
        profile = ''
        if home := getattr(args, 'remote_home', None):
            profile = ''.join(f'$env:{key}={quote(home + suffix)}; ' for key, suffix in
                              (('HOME', ''), ('USERPROFILE', ''), ('APPDATA', '/roaming'), ('LOCALAPPDATA', '/local'),
                               ('TEMP', '/tmp'), ('TMP', '/tmp')))
            profile += ("$env:QT_QPA_PLATFORM='offscreen'; "
                        'New-Item -ItemType Directory -Force -ErrorAction Stop $env:HOME,$env:APPDATA,'
                        '$env:LOCALAPPDATA,$env:TEMP | Out-Null; ')
        script = (profile + f'$env:AUDWIRE_TEST_TOKEN={quote(env["AUDWIRE_TEST_TOKEN"])}; '
            f'$env:AUD1_OPUS_LIBRARY={quote(args.opus)}; '
            f'& {quote(args.python)} -B {quote(args.remote_source + "/tools/audio_follow/silent_service_probe.py")} '
            f'receive --host 0.0.0.0 --peer-ip {args.local_ip} --port {args.port} '
            f'--seconds {args.seconds} --helper {quote(args.helper)} '
            f'--latency-budget-ms {args.latency_budget_ms}'
            f'{" --trace" if args.trace else ""}; exit $LASTEXITCODE')
        command = ['ssh', '-o', 'BatchMode=yes', args.remote,
                   'pwsh -NoProfile -NonInteractive -Command "' + script + '"']
    remote = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    token = env['AUDWIRE_TEST_TOKEN']
    def safe(value):
        if isinstance(value, bytes):
            value = value.decode(errors='replace')
        return value.replace(token, '[pairing token removed]')
    def decoded(value):
        for line in reversed(safe(value).splitlines()):
            try:
                result = json.loads(line)
            except ValueError:
                continue
            if isinstance(result, dict):
                return result
        return None
    result = dict(sender_exit=None, receiver_exit=None, sender=None, receiver=None,
                  status='degraded', lifecycle=[])
    began = time.monotonic()
    def stage(name):
        result['lifecycle'].append(dict(stage=name, elapsed_seconds=time.monotonic() - began))
    stage('receiver_launched')
    errors = bytearray()
    output_chunks = []
    ready = queue.Queue()
    def drain_output():
        ready.put(remote.stdout.readline().strip())
        for block in iter(remote.stdout.readline, b''):
            output_chunks.append(block)
    output_reader = threading.Thread(target=drain_output, daemon=True)
    output_reader.start()
    traces = dict(count=0, first=None, last=None)
    def drain_errors():
        for line in iter(remote.stderr.readline, b''):
            line = safe(line).encode()
            errors.extend(line)
            del errors[:-4096]
            if b'audio_drop_trace ' in line:
                try:
                    trace = json.loads(line.split(b'audio_drop_trace ', 1)[1])
                except ValueError:
                    continue
                traces['count'] += 1
                traces['first'] = traces['first'] or trace
                traces['last'] = trace
    error_reader = threading.Thread(target=drain_errors, daemon=True)
    error_reader.start()
    try:
        try:
            signal = ready.get(timeout=60)
        except queue.Empty:
            raise RuntimeError('Receiver emitted no ready signal within 60 seconds') from None
        if signal != b'ready':
            raise RuntimeError('Receiver exited or emitted an unexpected readiness signal')
        stage('receiver_ready')
        completion_deadline = time.monotonic() + args.seconds + 80
        sender = subprocess.run([sys.executable, '-B', __file__, 'send', '--host', args.host,
            '--port', str(args.port), '--seconds', str(args.seconds),
            *(['--mac-sender-helper', args.mac_sender_helper]
              if getattr(args, 'mac_sender_helper', None) else []),
            *(['--trace'] if args.trace else [])], env=env,
            capture_output=True, timeout=args.seconds + 40)
        result.update(sender_exit=sender.returncode, sender=decoded(sender.stdout),
                      sender_error=safe(sender.stderr)[-4096:])
        stage('sender_exited')
        if args.receipt:
            Path(args.receipt + '.partial.json').write_text(json.dumps(result), encoding='utf-8')
        # Sender failure can precede the receiver's full measurement interval.
        remote.wait(timeout=max(.1, completion_deadline - time.monotonic()))
        stage('receiver_exited')
        output_reader.join(2)
        if output_reader.is_alive():
            raise RuntimeError('Synthetic receiver output did not finish')
    except Exception as error:
        # TimeoutExpired.__str__ includes the remote command and its pairing token.
        result['launcher_error'] = type(error).__name__
        if isinstance(error, RuntimeError):
            result['launcher_error'] += ': ' + safe(str(error))
        if isinstance(error, subprocess.TimeoutExpired) and result['sender_exit'] is None:
            result.update(sender=decoded(error.output or b''),
                          sender_error=safe(error.stderr or b'')[-4096:])
        stage('launcher_failed')
    finally:
        if remote.poll() is None:
            # Popen identifies this job's own SSH/local child, never a remote PID.
            remote.terminate()
            try:
                remote.wait(timeout=3)
            except subprocess.TimeoutExpired:
                result['launcher_cleanup'] = 'Owned transport did not exit; remote shutdown unknown'
        output_reader.join(2)
        error_reader.join(1)
        result.update(receiver_exit=remote.poll(), receiver=decoded(b''.join(output_chunks)),
            receiver_error=safe(bytes(errors))[-4096:], audio_drop_trace=traces)
        result['status'] = 'ok' if not result.get('launcher_error') and passed(result) else 'degraded'
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('send', 'receive', 'lan', 'local'))
    parser.add_argument('--seconds', type=int, default=30, choices=range(1, 601))
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--peer-ip')
    parser.add_argument('--port', type=int, default=24839)
    parser.add_argument('--helper')
    parser.add_argument('--mac-sender-helper', help='Use native synthetic Mac capture and the product native sender')
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--receipt', help='Write the full parent receipt here; print compact totals')
    parser.add_argument('--output')
    parser.add_argument('--latency-budget-ms', type=int, choices=(100, 200), default=100)
    parser.add_argument('--remote', default='user@192.0.2.3')
    parser.add_argument('--remote-source')
    parser.add_argument('--remote-home', help='Use this synthetic profile for the Windows receiver')
    parser.add_argument('--python')
    parser.add_argument('--opus')
    parser.add_argument('--local-ip', default='192.0.2.7')
    args = parser.parse_args()
    result = lan(args) if args.mode in ('lan', 'local') else run(args)
    if args.receipt:
        Path(args.receipt).write_text(json.dumps(result, sort_keys=True), encoding='utf-8')
        receiver = result.get('receiver') or result
        print(json.dumps(dict(status=result.get('status'), receipt=args.receipt,
            native=receiver.get('helper_report'), sources=receiver.get('sources'),
            writer_expired=receiver.get('writer_expired'),
            failures=receiver.get('stage_trace', {}).get('failure_counts'))), flush=True)
    else:
        print(json.dumps(result, sort_keys=True), flush=True)
    if args.mode != 'send' and result.get('status') != 'ok':
        raise SystemExit(4)
    if args.mode == 'send' and not result.get('receiver_finished'):
        raise SystemExit(4)
