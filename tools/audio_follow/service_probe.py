"""Synthetic-only desktop-service acceptance; never reads Beamer settings.

Local capture reuses an unchanged, previously granted AUD2 scoped app. A new
capture helper must not be passed here: its consent belongs to a human-run check.
The Linux sender creates its own unlinked playback node, not a sink monitor.
"""

import argparse
from contextlib import ExitStack
from array import array
import json
import math
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import protocol
from core.audio_macos import MacAudioAdapter, NativeAudioWorker
from core.audio_service import AudioService
from probe import read_pipe, write_pipe, summary

A, B = b'a' * 16, b'b' * 16


class ScopedTap:
    def __init__(self, helper, app, folder, seconds):
        self.tone = subprocess.Popen([helper, 'tone', str(seconds + 8)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if read_pipe(self.tone.stdout, 6, 3) != b'ready\n':
            raise RuntimeError('owned synthetic tone did not start')
        self.pid = self.tone.pid
        self.fifo, self.log = folder / 'scoped-tap.pcm', folder / 'scoped-tap.log'
        os.mkfifo(self.fifo, 0o600)
        self.reader = os.open(self.fifo, os.O_RDONLY | os.O_NONBLOCK)
        self.holder = os.open(self.fifo, os.O_WRONLY | os.O_NONBLOCK)
        self.pipe = os.fdopen(self.reader, 'rb', buffering=0)
        self.capture = None
        self.closed = False
        self.app, self.seconds = app, seconds

    def start(self):
        self.capture = subprocess.Popen(['open', '-n', '-W', '-g', '--stdout', str(self.fifo),
                                         '--stderr', str(self.log), self.app, '--args', 'tap',
                                         str(self.pid), str(self.seconds + 2)])
        self.first = read_pipe(self.pipe, 1928, 5)
        os.close(self.holder)
        self.holder = None
        return self

    def read_frame(self, timeout):
        record, self.first = getattr(self, 'first', None), None
        record = record or read_pipe(self.pipe, 1928, max(timeout, .25))
        if record is None or record[:8] == bytes(8):
            raise EOFError('scoped synthetic capture ended')
        return struct.unpack('<Q', record[:8])[0], record[8:]

    def close(self):
        if self.closed:
            return
        self.closed = True
        # The existing helper has a fixed duration. Drain it to its end marker before
        # closing the FIFO, avoiding SIGPIPE and preserving its normal tap cleanup.
        if self.capture is not None:
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                try:
                    record = read_pipe(self.pipe, 1928, .2)
                except TimeoutError:
                    if self.capture.poll() is not None:
                        break
                    continue
                if record is None or record[:8] == bytes(8):
                    break
            self.capture.wait(timeout=2)
        self.pipe.close()
        if self.holder is not None:
            os.close(self.holder)
        if self.tone.poll() is None:
            self.tone.terminate()
        self.tone.wait(timeout=2)
        self.fifo.unlink(missing_ok=True)


class MacProbeAdapter(MacAudioAdapter):
    def __init__(self, helper, output, tap=None):
        super().__init__(helper)
        self.output, self.tap = output, tap
        self.permission = 'ready' if tap else 'unavailable'
        self.players = []
        self.native_reports = []
        self.route_history = []
        self.snapshot_errors = []

    def set_sources(self, pids):
        if self.tap is None or tuple(pids) != (self.tap.pid,):
            raise ValueError('probe capture must name its owned synthetic child')
        self.sources = tuple(pids)

    def capture(self, pids):
        self.set_sources(pids)
        return self.tap.start()

    def snapshot(self, *, active=True):
        # AudioService turns a raising snapshot into an empty state; keep the reason for the receipt.
        try:
            values = super().snapshot(active=active)
        except Exception:
            import traceback
            if len(self.snapshot_errors) < 8:
                self.snapshot_errors.append(traceback.format_exc()[-1500:])
            raise
        values['capture_available'] = self.tap is not None
        route = list(values['route'])
        permission = values['permission']
        if (not self.route_history or self.route_history[-1]['route'] != route
                or self.route_history[-1]['permission'] != permission):
            self.route_history.append(dict(at=time.monotonic(), route=route,
                                           permission=permission))
        return values

    def playback(self, output):
        if output != self.output:
            raise ValueError('probe output changed')
        player = super().playback(output)
        original = player.write_frame
        def quiet(pcm, deadline):
            trace = getattr(player, '_runtime_trace', None)
            began = time.monotonic_ns()
            cpu = time.thread_time_ns()
            headroom = (deadline - began) / 1e6
            samples = array('h', pcm)
            samples = array('h', (round(value * .02) for value in samples))
            if trace is not None:
                trace.record('native.attenuation', began, cpu,
                             deadline_headroom_before_ms=headroom)
            return original(samples.tobytes(), deadline)
        player.write_frame = quiet
        original_close = player.close
        def close():
            if not player.closed:
                player.process.stdin.close()
                player.process.stdin = None
                try:
                    out, err = player.process.communicate(timeout=3)
                    self.native_reports.append(dict(exit=player.process.returncode,
                        result=json.loads(err.decode().strip().splitlines()[-1])))
                except (ValueError, IndexError, subprocess.TimeoutExpired) as error:
                    self.native_reports.append(dict(error=type(error).__name__))
            original_close()
        player.close = close
        self.players.append(player)
        return player


class GeneratedTap:
    """Native synthetic PCM only; deliberately does not invoke a capture API."""
    def __init__(self, helper, seconds):
        self.helper, self.seconds = helper, seconds
        self.pid = os.getpid()
        self.worker = None

    def start(self):
        self.worker = NativeAudioWorker([self.helper, 'synthetic-pcm', str(self.seconds + 10)])
        return self.worker

    def close(self):
        if self.worker is not None:
            self.worker.close()


def epochs(service):
    with service.lock:
        return {ident: channel.epoch for link in service.links.values()
                for ident, channel in link.handles.items()}


def settings(destination='', sources=(), output=''):
    return dict(enabled=True, capture_consent=True, destination=destination, sources=list(sources),
                output=output, muted=False)


def session_pair():
    token = protocol.id_text(os.urandom(32))
    a = protocol.LinkSession(token, protocol.ROLE_INITIATOR)
    b = protocol.LinkSession(token, protocol.ROLE_RESPONDER)
    b.accept_preamble(a.preamble())
    a.accept_preamble(b.preamble())
    b.open(a.seal({'type': 'hello'})[4:])
    a.open(b.seal({'type': 'welcome'})[4:])
    a.bind_media_peer(A, B)
    b.bind_media_peer(B, A)
    return a, b


class Measurements:
    """Collect the entire bounded probe, beyond the runtime's last-minute rings."""
    def __init__(self):
        self.latencies, self.submissions = [], []
        self.latency_count = self.submission_count = 0
        self.elapsed = 0.
        self.failure = ''
        self.last_sources = {}
        self.epochs = {}

    def sample(self, hub):
        observed = hub.observation(measurements=True)
        if observed['sources']:
            self.last_sources = observed['sources']
        for name, counter in (('latencies', 'latency_count'), ('submissions', 'submission_count')):
            count = observed[counter]
            delta = count - getattr(self, counter)
            values = observed[name]
            collected = getattr(self, name)
            if not 0 <= delta <= len(values) or len(collected) + delta > 186_000:
                raise RuntimeError('bounded whole-run measurement coverage was lost')
            if delta:
                collected.extend(values[-delta:])
            setattr(self, counter, count)


def continuous(service, hub, seconds, stopped=None):
    measurements = Measurements()
    start = time.monotonic()
    while True:
        measurements.sample(hub)
        measurements.elapsed = time.monotonic() - start
        with service.lock:
            if (hub.stop.is_set() or (stopped is not None and stopped.is_set())
                    or not service.product.streams or not service.links):
                measurements.failure = 'native audio stopped before the full probe duration'
                return measurements
            try:
                for link in service.links.values():
                    for ident, channel in link.handles.items():
                        channel.live()
                        measurements.epochs[ident] = channel.epoch
            except ValueError as error:
                measurements.failure = str(error)
                measurements.channel_state = [dict(epoch=channel.epoch, age_seconds=round(
                    channel._clock() - channel._created, 3), key_live=channel._key is not None,
                    session_revoked=link.session._media_revoked, cancelled=ident in link.cancelled,
                    stream=link.streams.get(ident)) for link in service.links.values()
                    for ident, channel in link.handles.items()]
                return measurements
        if measurements.elapsed >= seconds:
            return measurements
        time.sleep(.05)


def report(hub, seconds, same_clock=False, latency_budget_ms=100, measurements=None):
    observed = hub.observation(measurements=True)
    samples = list(measurements.latencies if measurements else observed['latencies'])
    submissions = list(measurements.submissions if measurements else observed['submissions'])
    stats = observed['sources']
    rendered = observed['rendered']
    submitted, dropped = observed['submitted'], observed['dropped']
    late = observed['render_late_ms']
    max_iteration = observed['max_iteration_ms']
    result = dict(seconds=seconds, rendered=rendered, sources=stats,
                  latency_samples=len(samples), submission_samples=len(submissions),
                  measurement_scope='whole run' if measurements else 'bounded runtime tail',
                  native_submitted=submitted, native_dropped=dropped,
                  render_tick_late_ms=summary(late), receiver_iteration_max_ms=max_iteration,
                  receiver_udp_to_native_submit_ms=summary(samples),
                  receiver_delay_drift_ms=round(sum(samples[-100:]) / len(samples[-100:])
                      - sum(samples[:100]) / len(samples[:100]), 3) if samples else None,
                  clock='receiver monotonic; output submission is not acoustic render',
                  native_output='explicit UID; synthetic PCM attenuated by 0.02',
                  # Submit latency excludes the output lead: a frame plays one lead after its tick.
                  output_lead_ms=observed.get('output_lead_ms'),
                  output_lead_changes=observed.get('output_lead_changes'),
                  playback_scheduling=dict(active=getattr(hub, 'audio_scheduling', None),
                                           error=getattr(hub, 'audio_scheduling_error', '')))
    result['latency_budget_ms'] = latency_budget_ms
    if same_clock:
        delays = [(now - captured) / 1e6 for now, captured in submissions if captured]
        result['capture_to_native_submit_ms'] = summary(delays)
        result['capture_to_submit_drift_ms'] = (sum(delays[-100:]) / len(delays[-100:])
                                               - sum(delays[:100]) / len(delays[:100])) if delays else None
    # First/last "drift" is reported but not gated: it measures deliberate, ledgered
    # buffer steps plus where Wi-Fi jitter put those frames, independent of clock drift.
    # Creep is gated instead as tail latency staying inside the budget.
    latency = result.get('capture_to_native_submit_ms', result['receiver_udp_to_native_submit_ms'])
    tail = summary([(now - captured) / 1e6 for now, captured in submissions[-1000:] if captured]
                   if same_clock else samples[-1000:])
    result['tail_latency_ms'] = tail
    result['status'] = ('ok' if rendered >= seconds * 98 and not dropped
                        and latency and latency['p95'] < latency_budget_ms
                        and tail and tail['p95'] < latency_budget_ms
                        and stats and all(not state['resets'] and state['received'] > 0
                            and (state['late'] + state['shed']) / state['received'] < .005
                            and (state.get('missing', state['lost']) + state['buffer_holds'] + state['shed'])
                                / state['received'] < .003
                            for state in stats.values()) else 'degraded')
    if measurements:
        result.update(elapsed_seconds=round(measurements.elapsed, 3),
                      stopped_reason=measurements.failure, observed_epochs=measurements.epochs)
        if hasattr(measurements, 'channel_state'):
            result['channel_state_at_stop'] = measurements.channel_state
        if measurements.failure:
            result['status'] = 'degraded'
            result['last_sources_before_stop'] = measurements.last_sources
    return result


def wait_hub(service):
    end = time.monotonic() + 12
    while time.monotonic() < end:
        hub = service.backend.hub
        if hub is not None:
            return hub
        time.sleep(.01)
    with service.lock:
        state = {key: service._state.get(key) for key in ('capture_available', 'playback_available',
                                                          'permission', 'route', 'outputs')}
        product = dict(paused=service.product._paused, peers=sorted(service.product.peers),
                       settings=service.product.settings, links=sorted(link.peer for link in service.links.values()),
                       snapshot_errors=getattr(service.adapter, 'snapshot_errors', None),
                       control_log=getattr(service, 'control_log', None),
                       stall_stacks=getattr(service, 'stall_stacks', None))
    raise RuntimeError('native stream did not start: ' + service.snapshot()['status']
                       + ' ' + json.dumps(dict(state=state, product=product), default=str))


def local(args):
    folder = Path(args.folder)
    folder.mkdir(parents=True, exist_ok=True)
    tap = (GeneratedTap(args.mac_helper, args.seconds) if args.mode == 'local-synthetic' else
           ScopedTap(args.tone_helper, args.granted_tap_app, folder, args.seconds))
    adapter = MacProbeAdapter(args.mac_helper, args.output, tap)
    receiver = AudioService(adapter=adapter, feature_enabled=True)
    sender = AudioService(adapter=adapter, feature_enabled=True)
    a, b = session_pair()
    sender.attach('send', a, protocol.id_text(B), '127.0.0.1', ['audio_follow_v1'],
                  lambda m: receiver.handle('receive', b.open(a.seal(m)[4:])))
    receiver.attach('receive', b, protocol.id_text(A), '127.0.0.1', ['audio_follow_v1'],
                    lambda m: sender.handle('send', a.open(b.seal(m)[4:])))
    receiver.configure(settings(sources=[protocol.id_text(A)], output=args.output), [])
    sender.select_sources(pids=(tap.pid,))
    sender.configure(settings(destination=protocol.id_text(B)), [])
    try:
        try:
            hub = wait_hub(receiver)
        except RuntimeError:
            print(json.dumps(dict(sender_error=sender._error, sender_status=sender.product.status,
                sender_state=sender._state, sender_selected=sender.selected,
                sender_paused=sender.product._paused, receiver_error=receiver._error,
                receiver_paused=receiver.product._paused, receiver_state=receiver._state)), flush=True)
            raise
        first_deadline = time.monotonic() + 8
        while not hub.rendered and time.monotonic() < first_deadline:
            time.sleep(.01)
        if not hub.rendered:
            raise RuntimeError('capture produced no rendered synthetic frames')
        measurements = continuous(receiver, hub, args.seconds)
        result = report(hub, args.seconds, True, measurements=measurements)
        result['native_reports'] = adapter.native_reports
        result['route_history'] = adapter.route_history
        result['capture_method'] = 'unchanged, previously granted AUD2 synthetic-PID app'
        if args.mode == 'local-synthetic':
            result['capture_method'] = 'native generated PCM; no process-tap capture or capture permission'
        result['sender_epochs'], result['receiver_epochs'] = epochs(sender), epochs(receiver)
        result['service_errors'] = dict(sender=sender._error, receiver=receiver._error)
        return result
    finally:
        sender.close()
        receiver.close()
        tap.close()


def network_session(sock, sending):
    token = os.environ.get('AUDWIRE_TEST_TOKEN')
    if not token or not protocol.is_paired_token(token):
        raise ValueError('set a fresh synthetic AUDWIRE_TEST_TOKEN in the environment on both test hosts')
    role = protocol.ROLE_INITIATOR if sending else protocol.ROLE_RESPONDER
    session = protocol.LinkSession(token, role)
    if sending:
        sock.sendall(session.preamble())
        session.accept_preamble(protocol.recv_link_preamble(sock))
        protocol.send_msg(sock, session, {'type': 'audwire_synthetic_hello', 'id': protocol.id_text(A)})
        reply = protocol.recv_msg(sock, session, limit=1024)
        if reply != {'type': 'audwire_synthetic_welcome', 'id': protocol.id_text(B)}:
            raise ValueError('unexpected synthetic receiver')
        session.bind_media_peer(A, B)
    else:
        session.accept_preamble(protocol.recv_link_preamble(sock))
        sock.sendall(session.preamble())
        first = protocol.recv_msg(sock, session, limit=1024)
        if first != {'type': 'audwire_synthetic_hello', 'id': protocol.id_text(A)}:
            raise ValueError('unexpected synthetic source')
        protocol.send_msg(sock, session, {'type': 'audwire_synthetic_welcome', 'id': protocol.id_text(B)})
        session.bind_media_peer(B, A)
    return session


class OwnedWindowsTone:
    def __init__(self, helper):
        import queue
        self.process = subprocess.Popen([helper, 'tone', '997', '44100', '40'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.pid = self.process.pid
        ready = queue.Queue()
        threading.Thread(target=lambda: ready.put(self.process.stdout.readline()), daemon=True).start()
        try:
            if ready.get(timeout=6) != b'ready\n':
                raise RuntimeError('Owned Windows tone did not start')
            self.process.stdin.write(b's\n')
            self.process.stdin.flush()
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
        self.process.communicate(timeout=3)


class WindowsAppPlayer:
    """A real Windows app as the source: PowerShell's SoundPlayer loops a WAV through winmm.

    The owned tone helper stops at 45 s, so ten-minute runs capture this process instead.
    """
    def __init__(self, wav, seconds):
        wav = str(Path(wav).resolve(strict=True)).replace("'", "''")
        script = (f"$p = New-Object System.Media.SoundPlayer '{wav}'; $p.Load(); $p.PlayLooping(); "
                  f"Start-Sleep -Seconds {int(seconds) + 30}; $p.Stop()")
        self.process = subprocess.Popen(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.pid = self.process.pid
        time.sleep(3)
        if self.process.poll() is not None:
            raise RuntimeError('The Windows app source exited before playback')

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
        self.process.wait(timeout=3)


def network(args):
    with ExitStack() as setup:
        sending = args.mode in ('send-linux', 'send-windows')
        if sending:
            sock = socket.create_connection((args.host, args.port), timeout=8)
            setup.callback(sock.close)
            if args.mode == 'send-windows':
                from core.audio_windows import WindowsAudioAdapter
                tone = (WindowsAppPlayer(args.windows_app_wav, args.seconds) if args.windows_app_wav
                        else OwnedWindowsTone(args.windows_helper))
                setup.callback(tone.close)
                adapter = WindowsAudioAdapter(args.windows_helper)
                setup.callback(adapter.close)
                service = AudioService(platform='windows', adapter=adapter, feature_enabled=True)
                setup.callback(service.close)
                selected = service.select_sources(pids=(tone.pid,))
            else:
                from linux_adapter_probe import OwnedTone
                from core.audio_linux import PipeWireAdapter
                tone = OwnedTone(args.seconds + 10)
                setup.callback(tone.close)
                adapter = PipeWireAdapter()
                setup.callback(adapter.close)
                service = AudioService(platform='linux', adapter=adapter, feature_enabled=True)
                setup.callback(service.close)
                selected = service.select_sources(nodes=(tone.identity,))
            if not selected:
                raise RuntimeError('Owned synthetic source selection was cancelled')
            service.configure(settings(destination=protocol.id_text(B)), [])
            if not service.request_capture_permission(confirmed=True):
                raise RuntimeError('the owned synthetic PipeWire node was not authorised')
            service.resume()
        else:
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
                sock.close()
                raise ValueError('connection was not from the explicit synthetic test host')
            from mac_app.hardware_mac import wifi_with_awdl_at
            adapter = MacProbeAdapter(args.mac_helper, args.output)
            service = AudioService(adapter=adapter, feature_enabled=True, wifi_check=wifi_with_awdl_at)
            setup.callback(service.close)
            service.configure(settings(sources=[protocol.id_text(A)], output=args.output), [])
            # Choosing the output is a route change, which pauses until the user resumes (as the Audio page does).
            service.resume()
            tone = None
        # The runtime finally block owns teardown after setup succeeds.
        setup.pop_all()
    service.control_log = control_log = []
    original_control = service._control
    started = time.monotonic()
    def logged_control(key, message):
        def state():
            link = service.links.get(key)
            known = link is not None and message.get('stream') in (*link.streams, *link.pending, *link.handles)
            return dict(paused=service.product._paused, known=known,
                        playback=service._state.get('playback_available'), error=service._error)
        before = state()
        if message.get('type') in ('audio_renew', 'audio_renew_accept') and len(control_log) < 64:
            control_log.append(dict(at=round(time.monotonic() - started, 3), type='enter ' + message['type']))
        original_control(key, message)
        if len(control_log) < 64:
            control_log.append(dict(at=round(time.monotonic() - started, 3), type=message.get('type'),
                                    before=before, after=state()))
    service._control = logged_control
    service.arrival_log = arrival_log = []
    original_handle = service.handle
    def logged_handle(key, message):
        accepted = original_handle(key, message)
        kind = message.get('type') if isinstance(message, dict) else None
        if kind in ('audio_renew', 'audio_renew_accept', 'audio_stop') and len(arrival_log) < 64:
            arrival_log.append(dict(at=round(time.monotonic() - started, 3), type=kind, accepted=accepted,
                                    queued=service.events.qsize()))
        return accepted
    service.handle = logged_handle
    # Control-thread stages that can stall a renewal reply: record any call over 200 ms.
    service.slow_log = slow_log = []
    def timed(name):
        original = getattr(service, name)
        def run(*args, **kwargs):
            began = time.monotonic()
            try:
                return original(*args, **kwargs)
            finally:
                spent = time.monotonic() - began
                if spent > .2 and len(slow_log) < 64:
                    slow_log.append(dict(at=round(began - started, 3), stage=name, ms=round(spent * 1000, 1)))
        setattr(service, name, run)
    for name in ('_drain_retired', '_refresh_snapshot', '_trace_drop_counts', '_renew', '_start', '_sync_stopped'):
        timed(name)
    # Watchdog: when controls wait unprocessed for 2 s, keep the control thread's stack.
    service.stall_stacks = stall_stacks = []
    def watchdog():
        import traceback
        waiting_since = None
        while not service.stop.is_set() and len(stall_stacks) < 4:
            time.sleep(.25)
            if service.events.qsize():
                waiting_since = waiting_since or time.monotonic()
                if time.monotonic() - waiting_since >= 2:
                    thread = service.thread
                    frame = sys._current_frames().get(thread.ident) if thread is not None else None
                    stall_stacks.append(dict(at=round(time.monotonic() - started, 3), queued=service.events.qsize(),
                                             alive=thread is not None and thread.is_alive(),
                                             stack=''.join(traceback.format_stack(frame))[-3000:] if frame else None))
                    waiting_since = None
            else:
                waiting_since = None
    threading.Thread(target=watchdog, name='probe-watchdog', daemon=True).start()
    try:
        session = network_session(sock, sending)
        sock.settimeout(None)
        def post(message):
            kind = message.get('type') if isinstance(message, dict) else None
            began = time.monotonic()
            try:
                protocol.send_msg(sock, session, message)
                sent = True
            except OSError:
                sent = False
            if time.monotonic() - began > .2 and len(slow_log) < 64:
                slow_log.append(dict(at=round(began - started, 3), stage='post ' + str(kind),
                                     ms=round((time.monotonic() - began) * 1000, 1)))
            if kind in ('audio_renew', 'audio_renew_accept', 'audio_stop', 'audio_offer', 'audio_accept') and len(arrival_log) < 64:
                arrival_log.append(dict(at=round(time.monotonic() - started, 3), type='sent ' + kind, accepted=sent))
            return sent
        service.attach('network', session, protocol.id_text(B if sending else A), sock.getpeername()[0],
                       ['audio_follow_v1'], post, local_host=protocol.local_socket_address(sock))
        stopped = threading.Event()
        def controls():
            try:
                while not stopped.is_set():
                    service.handle('network', protocol.recv_msg(sock, session, limit=1024))
            except (OSError, ValueError, protocol.ProtocolError, protocol.ConnectionClosed):
                stopped.set()
                service.detach('network')
        reader = threading.Thread(target=controls, daemon=True)
        reader.start()
        if sending:
            deadline = time.monotonic() + args.seconds + 20
            observed = {}
            while not stopped.wait(.05) and time.monotonic() < deadline:
                observed.update(epochs(service))
            return dict(mode=args.mode, status=service.snapshot()['status'], epochs=observed,
                        service_error=service._error, receiver_closed=stopped.is_set(),
                        control_log=control_log, arrival_log=arrival_log, slow_log=slow_log,
                        stall_stacks=stall_stacks)
        hub = wait_hub(service)
        first_deadline = time.monotonic() + 8
        while not hub.rendered and time.monotonic() < first_deadline:
            time.sleep(.01)
        if not hub.rendered:
            raise RuntimeError('remote source produced no rendered synthetic frames')
        measurements = continuous(service, hub, args.seconds, stopped)
        result = report(hub, args.seconds, latency_budget_ms=args.latency_budget_ms, measurements=measurements)
        result['native_reports'] = adapter.native_reports
        if not sending:
            result['route_history'] = adapter.route_history
        result['receiver_epochs'] = epochs(service)
        result['service_error'] = service._error
        result['control_log'] = control_log
        result['arrival_log'] = arrival_log
        result['slow_log'] = slow_log
        result['stall_stacks'] = stall_stacks
        return result
    finally:
        service.close()
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()
        if tone:
            tone.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['local', 'local-synthetic', 'receive', 'send-linux', 'send-windows'])
    parser.add_argument('--seconds', type=int, default=30)
    parser.add_argument('--mac-helper')
    parser.add_argument('--tone-helper')
    parser.add_argument('--granted-tap-app')
    parser.add_argument('--output')
    parser.add_argument('--folder')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--peer-ip')
    parser.add_argument('--port', type=int, default=24831)
    parser.add_argument('--windows-helper')
    parser.add_argument('--windows-app-wav', help='capture a real app (PowerShell SoundPlayer) looping this WAV')
    parser.add_argument('--result')
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--latency-budget-ms', type=int, choices=(100, 200), default=100,
                        help='200 ms is an explicitly reported Wi-Fi submission budget')
    args = parser.parse_args()
    if not 1 <= args.seconds <= 1800:
        parser.error('synthetic runs must be one to 1800 seconds')
    if args.mode == 'local' and args.seconds > 40:
        parser.error('the unchanged granted process-tap fixture supports at most forty seconds')
    if args.mode == 'send-windows' and args.seconds > 30 and not args.windows_app_wav:
        parser.error('the owned Windows tone stops at 45 seconds; use --windows-app-wav for longer runs')
    trace = None
    if args.trace:
        from runtime_trace import RuntimeTrace
        trace = RuntimeTrace(windows_capture=args.mode == 'send-windows')
        trace.install(sys.modules[__name__])
    result = local(args) if args.mode in ('local', 'local-synthetic') else network(args)
    if trace:
        result['stage_trace'] = trace.report()
    if 'native_reports' in result and (not result['native_reports'] or any(
            row.get('exit') != 0 or row.get('result', {}).get('dropped_for_latency', 1)
            or not row.get('result', {}).get('drained') for row in result['native_reports'])):
        result['status'] = 'degraded'
    if args.result:
        Path(args.result).write_text(json.dumps(result, sort_keys=True) + '\n')
    brief = {key: value for key, value in result.items() if key not in ('stage_trace', 'native_reports')}
    if trace:
        brief['stage_summary'] = {key: result['stage_trace'][key] for key in ('counts', 'maxima')}
    brief['native_reports'] = [{key: value for key, value in row.items() if key != 'result'} | {
        'result': {key: value for key, value in row.get('result', {}).items() if key != 'rendered_ns'}}
        for row in result.get('native_reports', ())]
    print(json.dumps(brief, sort_keys=True), flush=True)
    if result.get('status') == 'degraded':
        raise SystemExit(4)


if __name__ == '__main__':
    main()
