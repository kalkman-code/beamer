"""Isolated, timed encrypted-link soak; every platform adapter is synthetic.

The controller launches one responder through SSH (or locally), passing a fresh
pairing key through stdin only. Neither side reads installed Beamer settings.
Run with --seconds 7200 --host <Mac> --remote-python <python> --remote-repo <repo>.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
from ctypes import wintypes
import json
import logging
import os
from pathlib import Path
import queue
import secrets
import subprocess
import sys
import threading
import time
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from core import clipboard, protocol, receiver
from core.audio_service import AudioService
from core.audio_wire import AudioChannel
from core.link import OutboundLink
from core.tests.responder_harness import Settings, FakeDesktop, entry, wait_for
from core.tests.test_audio_service import Capture, SyntheticCodec, SyntheticMixer

CAPS = ['clipboard', 'clipboard_image', clipboard.CAPABILITY, 'audio_follow_v1', 'ping_rtt']


class Desktop(FakeDesktop):
    def set_cursor_position(self, x, y):
        self.cursor = x, y


class Injector:
    def __init__(self, desktop):
        self.moves = 0
        self.desktop = desktop

    def inject_mouse_move(self, dx, dy):
        self.moves += 1
        x, y = self.desktop.cursor
        self.desktop.cursor = max(0, min(1919, x + dx)), max(0, min(1079, y + dy))

    def release_all(self):
        pass


class Clipboard:
    def __init__(self):
        self.stamp = self.writes = 0
        self.text = ''
        self.bundle = {'representations': {'text/plain': b''}}

    def change_stamp(self):
        return self.stamp

    def get_contents(self):
        return self.text, None

    def set_contents(self, text, image):
        self.text = text
        self.bundle = {'representations': {'text/plain': text.encode()}}
        self.stamp += 1
        self.writes += 1
        return True

    def get_bundle(self, *, exclusions=()):
        return self.bundle

    def set_bundle(self, bundle):
        self.bundle = bundle
        self.text = bundle['representations'].get('text/plain', b'').decode()
        self.stamp += 1
        self.writes += 1
        return True


class AudioAdapter:
    def __init__(self):
        self.frames = self.reads = self.captures = self.players = 0

    def snapshot(self):
        return dict(capture_available=True, playback_available=True, permission='ready',
                    route='pinned', outputs=[dict(id='phones', name='Synthetic sink', available=True)])

    def set_sources(self, sources):
        pass

    def capture(self, sources):
        self.captures += 1
        adapter = self

        class Source(Capture):
            def read_frame(self, timeout):
                result = super().read_frame(timeout)
                adapter.reads += 1
                return result

        return Source()

    def playback(self, output):
        self.players += 1
        return self

    def write_frame(self, pcm, deadline):
        if len(pcm) != 1920:
            raise ValueError('partial synthetic playback frame')
        self.frames += 1
        return True

    def close(self):
        pass


def resources():
    if sys.platform == 'win32':
        class Memory(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ('peak_rss', 'rss', 'peak_paged', 'paged',
                                                    'peak_nonpaged', 'nonpaged', 'pagefile', 'peak_pagefile')]

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        handle = kernel.GetCurrentProcess()
        memory = Memory()
        memory.cb = ctypes.sizeof(memory)
        handles = wintypes.DWORD()
        psapi = ctypes.WinDLL('psapi', use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Memory), wintypes.DWORD]
        kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel.GetProcessHandleCount(handle, ctypes.byref(handles)):
            raise ctypes.WinError(ctypes.get_last_error())
        rss, count = memory.rss, handles.value
    else:
        rss = int(subprocess.check_output(['ps', '-o', 'rss=', '-p', str(os.getpid())], text=True)) * 1024
        count = len(os.listdir('/dev/fd'))
    return dict(rss_bytes=rss, handles_or_fds=count, cpu_seconds=time.process_time(),
                threads=threading.active_count())


def audio_state(service):
    with service.lock:
        counts = dict(links=len(service.links), retired=len(service._retired),
                      streams=len(service.product.streams), events=service.events.qsize(),
                      handles=0, seen=0, cancelled=0, media_channels=0, epoch=0,
                      error=service._error)
        counts['send_workers'] = [dict(sent=m.worker.sent, dropped=m.worker.dropped, error=m.worker.error)
                                  for (direction, _), m in service.product.streams.items()
                                  if direction == 'send']
        for link in service.links.values():
            counts['handles'] += len(link.handles)
            counts['seen'] += len(link.seen)
            counts['cancelled'] += len(link.cancelled)
            counts['media_channels'] += len(link.session._media_channels)
            counts['epoch'] = max(counts['epoch'], *(c.epoch for c in link.handles.values()), 0)
        hub = service.backend.hub
        if hub is not None:
            with hub.lock:
                counts['receive_workers'] = [dict(received=s.received, rejected=s.rejected,
                    sequence=s.last_sequence, epoch=s.channel.epoch, last_rejection=s.last_rejection)
                    for s in hub.streams.values()]
                counts.update(rendered=hub.rendered, dropped=hub.dropped,
                              latency_records=len(hub.latencies), submissions=len(hub.submissions),
                              submission_count=hub.submission_count, arrivals=len(hub.received_at),
                              packet_age=max((time.monotonic() - stream.last_packet
                                  for stream in hub.streams.values() if stream.last_packet is not None),
                                  default=None))
        return counts


output_lock = threading.Lock()


def emit(kind, **fields):
    with output_lock:
        print(json.dumps(dict(kind=kind, **fields), sort_keys=True), flush=True)


def make_audio(peer, *, sending):
    adapter = AudioAdapter()
    service = AudioService(adapter=adapter, feature_enabled=True)
    report_failure = service._failure

    def failed(key, peer):
        with service.lock:
            errors = [getattr(managed.worker, 'error', '') for managed in service.product.streams.values()]
        emit('audio_failure', sending=sending, worker_errors=errors,
             playback_loop_exception=not sending and peer is None, audio=audio_state(service))
        report_failure(key, peer)

    service._failure = failed
    if sending:
        service.select_sources(pids=(os.getpid(),))
    service.configure(dict(enabled=True, capture_consent=True, muted=False, output='phones',
                           destination=protocol.id_text(peer) if sending else '',
                           sources=[] if sending else [protocol.id_text(peer)]))
    service.resume()
    return service, adapter


def responder(setup, seconds, sample_every):
    own, peer = map(protocol.read_id, (setup['responder'], setup['initiator']))
    settings = Settings([entry(peer, 'SOAK initiator', token=setup['token'], host='127.0.0.1',
                               side='left')], zones=[dict(peer=protocol.id_text(peer), kind='edge')], own=own)
    book = receiver.PeerBook(settings.load, settings.save)
    adapter, desk = Clipboard(), Desktop()
    injector = Injector(desk)
    audio, audio_adapter = make_audio(peer, sending=False)
    identity = lambda: dict(id=own, name='SOAK responder', platform=sys.platform,
                            app='1.6.0', caps=CAPS, port=server.listening_port or 1)
    server = receiver.LinkResponder(book, identity, status_callback=lambda *_: None,
        injector=injector, desktop=desk, clipboard=adapter, away=lambda: False,
        zones=lambda: settings.data['zones'], audio_service=audio)
    began = time.monotonic()
    try:
        server.start(0)
        if not wait_for(lambda: server.listening_port is not None, 10):
            raise RuntimeError('responder did not listen')
        emit('ready', port=server.listening_port, pid=os.getpid())
        next_sample = 0
        last_audio = None
        last_audio_progress = time.monotonic()
        while time.monotonic() - began < seconds + sample_every + 90:
            # The controller owns stdin and closes it after its timed workload.
            if stopped.wait(.01):
                break
            try:
                copied = commands.get_nowait()
            except queue.Empty:
                pass
            else:
                adapter.set_contents(copied['copy'], None)
            elapsed = time.monotonic() - began
            state = audio_state(audio)
            progress = state.get('submission_count', 0)
            if progress and progress != last_audio:
                last_audio = progress
                last_audio_progress = time.monotonic()
            if last_audio is not None and time.monotonic() - last_audio_progress > 15:
                raise RuntimeError('authenticated audio playback stopped for 15 seconds')
            if elapsed >= next_sample:
                emit('sample', side='responder', elapsed=elapsed, **resources(),
                     moves=injector.moves, clipboard_writes=adapter.writes,
                     audio_frames=audio_adapter.frames, audio_reads=audio_adapter.reads,
                     audio=state)
                next_sample = elapsed + sample_every
    finally:
        server.stop()
        audio.close()
    emit('closed', side='responder', **resources())


stopped = threading.Event()
commands = queue.Queue(maxsize=32)


def controller(args, gap):
    setup = dict(token=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip('='),
                 initiator=protocol.id_text(secrets.token_bytes(16)),
                 responder=protocol.id_text(secrets.token_bytes(16)))
    remote_args = ['--responder', '--seconds', str(args.seconds), '--sample-every', str(args.sample_every)]
    if args.host:
        import shlex
        ssh = str(Path(os.environ['SystemRoot']) / 'System32/OpenSSH/ssh.exe') if sys.platform == 'win32' else 'ssh'
        command = [ssh, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', args.host,
                   shlex.join([args.remote_python, args.remote_repo + '/tools/soak.py', *remote_args])]
    else:
        command = [sys.executable, str(Path(__file__).resolve()), *remote_args]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    audio = link = None
    ready = queue.Queue(maxsize=1)
    remote_last = {}
    reader_error = []

    def read_remote():
        try:
            for line in process.stdout:
                value = json.loads(line)
                if value['kind'] == 'ready':
                    ready.put_nowait(value)
                elif value['kind'] == 'sample':
                    remote_last.clear()
                    remote_last.update(value)
                emit('remote', record=value)
        except Exception as exc:
            reader_error.append(str(exc))

    reader = threading.Thread(target=read_remote, name='soak-receipts')
    reader.start()
    try:
        process.stdin.write(json.dumps(setup) + '\n')
        process.stdin.flush()
        try:
            remote = ready.get(timeout=30)
        except queue.Empty:
            raise RuntimeError('responder did not report ready') from None
        own, peer = map(protocol.read_id, (setup['initiator'], setup['responder']))
        host = args.host.split('@')[-1] if args.host else '127.0.0.1'
        settings = Settings([entry(peer, 'SOAK responder', token=setup['token'], host=host,
                                   port=remote['port'])], own=own)
        book = receiver.PeerBook(settings.load, settings.save)
        audio, audio_adapter = make_audio(peer, sending=True)
        replies = queue.Queue(maxsize=32)
        clip_received = [0]

        def applied(*_):
            clip_received[0] += 1
            return True

        channel = clipboard.ClipboardChannel(lambda _peer, msg: link.post(msg), applied)

        def message(_link, msg):
            if msg['type'] == clipboard.MESSAGE:
                channel.receive(peer, msg)
            elif msg['type'] in (protocol.MSG_ACCEPT, protocol.MSG_REFUSE, protocol.MSG_SWITCH):
                replies.put_nowait(msg)

        link = OutboundLink(setup['token'], book,
            # Port zero identifies a mobile peer and excludes it from return-edge models.
            lambda: dict(id=own, name='SOAK initiator', platform=sys.platform, app='1.6.0',
                         caps=CAPS, port=remote['port']),
            state=lambda _link, up, detail: emit('link_state', up=up, detail=detail),
            message=message, audio_service=audio, reconnect_seconds=.1)
        link.start()
        if not wait_for(link.live, 15):
            raise RuntimeError('encrypted link did not connect')
        if not wait_for(lambda: audio_adapter.reads > 0 and
                        remote_last.get('audio', {}).get('submission_count', 0) > 0,
                        max(20, args.sample_every + 15)):
            raise RuntimeError('UDP audio did not reach the synthetic player')
        began = time.monotonic()
        next_sample = next_reconnect = 0
        crossings = inputs = transfers = reconnects = 0
        route = 0
        last_reads = 0
        last_remote_elapsed = -1
        post_gap_submissions = None
        gap_recovered = False

        def expect(kind):
            answer = replies.get(timeout=10)
            if answer['type'] != kind or answer['data'].get('route') != route:
                raise RuntimeError(f'unexpected crossing response: {answer}')
            return answer

        while time.monotonic() - began < args.seconds:
            if process.poll() is not None or reader_error:
                raise RuntimeError('responder exited or receipt reader failed')
            elapsed = time.monotonic() - began
            state = remote_last.get('audio', {})
            if 'end_sequence' in gap and not gap_recovered and any(
                    worker.get('sequence', -1) >= gap['end_sequence']
                    for worker in state.get('receive_workers', [])):
                if post_gap_submissions is None:
                    post_gap_submissions = state.get('submission_count', 0)
                elif state.get('submission_count', 0) > post_gap_submissions:
                    gap_recovered = True
                    emit('audio_gap_recovered', submission_count=state['submission_count'])
            if elapsed >= next_sample:
                if audio_adapter.reads <= last_reads:
                    raise RuntimeError('synthetic capture stopped making progress')
                if elapsed > 2 * args.sample_every:
                    if remote_last.get('elapsed', -1) <= last_remote_elapsed:
                        raise RuntimeError('responder stopped reporting fresh measurements')
                    packet_age = remote_last.get('audio', {}).get('packet_age')
                    if packet_age is None or packet_age > 5:
                        raise RuntimeError('authenticated UDP audio stopped arriving')
                last_reads = audio_adapter.reads
                last_remote_elapsed = remote_last.get('elapsed', -1)
                emit('sample', side='initiator', elapsed=elapsed, **resources(), crossings=crossings,
                     inputs=inputs, clipboard_transfers=transfers, clipboard_returns=clip_received[0],
                     reconnects=reconnects, audio_frames=audio_adapter.frames, audio_reads=audio_adapter.reads,
                     audio=audio_state(audio), pending_input=link.pending())
                next_sample = elapsed + args.sample_every
            if elapsed >= next_reconnect and next_reconnect:
                link.drop('SOAK planned reconnect')
                if not wait_for(lambda: not link.live(), 5) or not wait_for(link.live, 15):
                    raise RuntimeError('planned reconnect did not recover')
                audio.resume()
                reconnects += 1
            if elapsed >= next_reconnect:
                next_reconnect = elapsed + 600
            route += 1
            if not link.post(protocol.focus_v6(route, peer, edge='left', offset=.5,
                                               resistance_px=40, reach=[])):
                raise RuntimeError('focus was not queued')
            expect(protocol.MSG_ACCEPT)
            payload = f'SOAK {crossings}\n'.encode() + b'x' * (128 * 1024)
            if not channel.send(peer, {'representations': {'text/plain': payload,
                                  'text/html': b'<p>SOAK synthetic clipboard</p>'}}, CAPS):
                raise RuntimeError('rich clipboard transfer did not start')
            if not channel.wait(peer):
                raise RuntimeError('rich clipboard transfer failed')
            transfers += 1
            process.stdin.write(json.dumps({'copy': f'SOAK return {crossings}'}) + '\n')
            process.stdin.flush()
            until = min(time.monotonic() + 4, began + args.seconds)
            while time.monotonic() < until:
                if not link.send_input(protocol.mousemove_msg(1 if inputs % 2 else -1, 0)):
                    raise RuntimeError('input was not queued')
                inputs += 1
                time.sleep(.01)
            for _ in range(60):
                link.send_input(protocol.mousemove_msg(-8, 0))
                inputs += 1
                time.sleep(.01)
            switch = expect(protocol.MSG_SWITCH)
            if switch['data'].get('next') != protocol.id_text(own) or switch['data'].get('edge') != 'right':
                raise RuntimeError('return crossing targeted the wrong peer or edge')
            crossings += 1
            route += 1
            if not link.post(protocol.focus_v6(route, own)):
                raise RuntimeError('let-go was not queued')
            # A let-go applies the returned clipboard before the next ownership visit.
            if not wait_for(lambda: clip_received[0] >= crossings, 10):
                raise RuntimeError('return clipboard was not applied')
        if not remote_last.get('moves') or not remote_last.get('clipboard_writes'):
            raise RuntimeError('responder did not verify input and clipboard application')
        if args.audio_gap_seconds and not gap_recovered:
            raise RuntimeError('injected audio gap did not complete with verified playback recovery')
        emit('complete', elapsed=time.monotonic() - began, crossings=crossings, inputs=inputs,
             clipboard_transfers=transfers, clipboard_returns=clip_received[0], reconnects=reconnects,
             audio_frames=audio_adapter.frames, audio_reads=audio_adapter.reads, **resources())
    finally:
        if link is not None:
            link.stop()
        if audio is not None:
            audio.close()
        process.stdin.close()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=5)
        reader.join(5)
    if process.returncode or reader_error:
        raise RuntimeError(f'responder exit {process.returncode}; reader errors {reader_error}')
    emit('closed', side='initiator', **resources())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=float, default=7200)
    parser.add_argument('--sample-every', type=float, default=30)
    parser.add_argument('--host')
    parser.add_argument('--remote-python')
    parser.add_argument('--remote-repo')
    parser.add_argument('--responder', action='store_true')
    parser.add_argument('--audio-gap-seconds', type=float, default=0,
                        help='drop outgoing media once, ten seconds after capture starts')
    args = parser.parse_args()
    if args.seconds <= 0 or args.sample_every <= 0 or args.audio_gap_seconds < 0:
        parser.error('duration and sampling interval must be positive')
    if args.host and (not args.remote_python or not args.remote_repo):
        parser.error('SSH requires --remote-python and --remote-repo')
    logging.basicConfig(level=logging.ERROR)
    # shortcut: codec is synthetic; use a native-codec soak for codec or hardware acceptance.
    with mock.patch('core.audio_service.library_path', return_value='synthetic-soak-codec'), \
         mock.patch('core.audio_runtime.Opus', SyntheticCodec), \
         mock.patch('core.audio_runtime.AudioMixer', SyntheticMixer):
        if args.responder:
            setup = json.loads(sys.stdin.readline())
            def read_commands():
                try:
                    for line in sys.stdin:
                        commands.put(json.loads(line), timeout=5)
                finally:
                    stopped.set()
            threading.Thread(target=read_commands, daemon=True).start()
            responder(setup, args.seconds, args.sample_every)
        else:
            send = AudioChannel.send
            first_send = None
            dropped = 0
            gap = {}
            def send_with_gap(channel, sock, seq, sample, captured_ns, opus):
                nonlocal first_send, dropped
                now = time.monotonic()
                if first_send is None:
                    first_send = now
                if 10 <= now - first_send < 10 + args.audio_gap_seconds:
                    if not dropped:
                        emit('audio_gap', phase='begin', seconds=args.audio_gap_seconds, sequence=seq)
                    dropped += 1
                    # Consume the sequence exactly as a datagram lost after sending would.
                    return len(channel.seal(seq, sample, captured_ns, opus))
                if dropped:
                    emit('audio_gap', phase='end', dropped=dropped, sequence=seq)
                    gap['end_sequence'] = seq
                    dropped = 0
                return send(channel, sock, seq, sample, captured_ns, opus)
            with mock.patch.object(AudioChannel, 'send', send_with_gap):
                controller(args, gap)


if __name__ == '__main__':
    main()
