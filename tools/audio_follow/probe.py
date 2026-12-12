"""Standalone AUD1 localhost probe. Never opens Beamer settings or a LAN socket."""

import argparse
from array import array
import json
import math
import os
from pathlib import Path
import selectors
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import protocol
from core.audio_wire import MAX_PACKET
from media import Opus, congestion_bitrate, FRAME_BYTES, PERIOD, SAMPLES
from engine import AudioMixer


def synthetic_channels(sender_address, receiver_address, stream=None):
    """Exercise the real link exporter with throwaway pairing material and identities.

    Control frames stay in memory; the media socket remains literal localhost. Real
    pairing/settings and consent UI belong to the later product integration job.
    """
    token = protocol.id_text(os.urandom(32))
    source, destination = os.urandom(16), os.urandom(16)
    if stream is None:
        stream = os.urandom(16)
    a = protocol.LinkSession(token, protocol.ROLE_INITIATOR)
    b = protocol.LinkSession(token, protocol.ROLE_RESPONDER)
    b.accept_preamble(a.preamble())
    a.accept_preamble(b.preamble())
    hello = protocol.hello_v6(source, 'Synthetic source', 'windows', 'prototype', [], 0)
    hello = protocol.read_hello(b.open(a.seal(hello)[4:]))
    welcome = protocol.welcome_v6(destination, 'Synthetic destination', 'macos', 'prototype', [], False)
    welcome = protocol.read_welcome(a.open(b.seal(welcome)[4:]))
    if hello['id'] != source or welcome['id'] != destination:
        raise ValueError('synthetic peer identity mismatch')
    a.bind_media_peer(source, destination)
    b.bind_media_peer(destination, source)
    offer = a.audio_offer(stream, sender_address[1])
    received = b.open(a.seal(offer)[4:])
    rx, reply = b.accept_audio_offer(received, peer_host=sender_address[0], port=receiver_address[1])
    accepted = a.open(b.seal(reply)[4:])
    tx = a.finish_audio_offer(offer, accepted, peer_host=receiver_address[0])
    return (a, b), tx, rx


def summary(values):
    ordered = sorted(values)
    if not ordered:
        return None
    return {name: round(ordered[min(len(ordered) - 1, math.ceil(len(ordered) * q) - 1)], 3)
            for name, q in (('p50', .5), ('p95', .95), ('max', 1))}


def read_pipe(pipe, size, timeout):
    result = bytearray()
    deadline = time.monotonic() + timeout
    with selectors.DefaultSelector() as selector:
        selector.register(pipe, selectors.EVENT_READ)
        while len(result) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise TimeoutError('Native audio read deadline expired')
            part = os.read(pipe.fileno(), size - len(result))
            if not part:
                if result:
                    raise RuntimeError('Truncated native capture record')
                return None
            result.extend(part)
    return bytes(result)


def write_pipe(pipe, data, timeout):
    os.set_blocking(pipe.fileno(), False)
    deadline = time.monotonic() + timeout
    pending = memoryview(data)
    with selectors.DefaultSelector() as selector:
        selector.register(pipe, selectors.EVENT_WRITE)
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise TimeoutError('Native playback stalled')
            try:
                count = os.write(pipe.fileno(), pending)
                pending = pending[count:]
            except BlockingIOError:
                continue


def playback_record(pcm, deadline):
    if len(pcm) != FRAME_BYTES or not math.isfinite(deadline) or deadline < 0:
        raise ValueError('invalid timed playback frame')
    # The native player schedules against this receiver-clock deadline; pipe stalls cannot
    # move old sound later in the player queue.
    return struct.pack('<Q', round((deadline + .02) * 1e9)) + pcm


def source_frames(args, children, stop):
    total = round(args.seconds * 100)
    if args.source == 'synthetic':
        frequency = getattr(args, 'tone_hz', 1000)
        period = PERIOD / (1 + getattr(args, 'clock_ppm', 0) / 1e6)
        start = time.monotonic()
        args.source_schedule_slip_ms = []
        for seq in range(total):
            pcm = array('h', [int(4000 * math.sin(2 * math.pi * frequency * (seq * SAMPLES + n) / 48000))
                             for n in range(SAMPLES) for _ in range(2)]).tobytes()
            if stop.wait(max(0, start + seq * period - time.monotonic())):
                return
            ready = time.monotonic_ns()
            args.source_schedule_slip_ms.append((ready / 1e9 - start - seq * period) * 1000)
            yield ready, pcm
    elif args.source == 'windows':
        from windows_capture import windows_synthetic_frames
        yield from windows_synthetic_frames(args, children, stop, total)
    elif args.source == 'linux':
        yield from pipewire_frames(args, children, stop, total)
    elif args.source == 'mac-tap':
        yield from tap_frames(args, children, stop)
    else:
        tone = subprocess.Popen([args.mac_helper, 'tone', str(args.seconds + 2)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        children.append(tone)
        if read_pipe(tone.stdout, 6, 3) != b'ready\n':
            raise RuntimeError('Synthetic tone process did not become ready')
        capture = subprocess.Popen([args.mac_helper, 'capture', str(tone.pid), str(args.seconds)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        children.append(capture)
        while not stop.is_set():
            record = read_pipe(capture.stdout, FRAME_BYTES + 8, 3)
            if record is None:
                break
            yield struct.unpack('<Q', record[:8])[0], record[8:]
        if capture.wait(timeout=2) != 0:
            raise RuntimeError(capture.stderr.read().decode('utf-8', 'replace'))


def tap_frames(args, children, stop):
    """Core Audio process tap on a synthetic tone PID, run as its own app so consent is scoped to the probe."""
    tone = subprocess.Popen([args.mac_helper, 'tone', str(args.seconds + 4)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    children.append(tone)
    if read_pipe(tone.stdout, 6, 3) != b'ready\n':
        raise RuntimeError('Synthetic tone process did not become ready')
    folder = tempfile.mkdtemp(prefix='aud2-')
    fifo, log = os.path.join(folder, 'pcm'), os.path.join(folder, 'tap.log')
    os.mkfifo(fifo, 0o600)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    # Held until the first record so the FIFO cannot report EOF before the app opens it.
    holder = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    pipe = os.fdopen(reader, 'rb', buffering=0)
    try:
        capture = subprocess.Popen(['open', '-n', '-W', '-g', '--stdout', fifo, '--stderr', log,
                                    args.mac_tap_app, '--args', 'tap', str(tone.pid), str(args.seconds)])
        children.append(capture)
        record = read_pipe(pipe, FRAME_BYTES + 8, args.tap_start_seconds)
        os.close(holder)
        holder = None
        received = 0
        # A zero timestamp is the helper's end marker; LaunchServices can hold the FIFO open after exit.
        while record is not None and record[:8] != bytes(8) and not stop.is_set():
            yield struct.unpack('<Q', record[:8])[0], record[8:]
            received += 1
            record = read_pipe(pipe, FRAME_BYTES + 8, 3)
        capture.wait(timeout=5)
        with open(log, encoding='utf-8', errors='replace') as handle:
            lines = [line for line in handle.read().splitlines() if line.startswith('{')]
        native = json.loads(lines[-1]) if lines else {}
        if 'error' in native or 'tapped_frames' not in native:
            raise RuntimeError(f'Native tap failed: {native or "no report"}')
        if not stop.is_set() and received != native['tapped_frames']:
            raise RuntimeError(f'Tap pipe lost frames: read {received} of {native["tapped_frames"]}')
        args.native_tap = native
    finally:
        if holder is not None:
            os.close(holder)
        pipe.close()
        shutil.rmtree(folder, ignore_errors=True)


def pipewire_frames(args, children, stop, total):
    node_name = f'beamer.audlin.tone.{os.getpid()}'
    properties = json.dumps({
        'node.name': node_name,
        'node.description': 'Beamer AUDLIN synthetic 997 Hz tone',
        'node.always-process': 'true',
    })
    tone = subprocess.Popen(
        ['pw-play', '--target=0', '--properties', properties, '--raw', '--rate=48000',
         '--channels=2', '--format=s16', '-'],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    children.append(tone)
    deadline = time.monotonic() + 5
    node = None
    while time.monotonic() < deadline and tone.poll() is None:
        result = subprocess.run(['pw-dump'], capture_output=True, text=True, timeout=2)
        if result.returncode:
            raise RuntimeError(f'pw-dump failed: {result.stderr.strip()}')
        for item in json.loads(result.stdout):
            props = (item.get('info') or {}).get('props') or {}
            if item.get('type', '').endswith('Node') and props.get('node.name') == node_name:
                node = props
                break
        if node:
            break
        time.sleep(.05)
    if not node:
        detail = tone.stderr.read().decode('utf-8', 'replace') if tone.poll() is not None else ''
        raise RuntimeError(f'PipeWire did not publish the synthetic tone node: {detail.strip()}')

    start = time.monotonic()
    tone_errors = []

    def feed_tone():
        try:
            for seq in range(total):
                if stop.wait(max(0, start + seq * PERIOD - time.monotonic())):
                    return
                samples = array('h', [int(4000 * math.sin(2 * math.pi * 997 * (seq * SAMPLES + n) / 48000))
                                      for n in range(SAMPLES) for _ in range(2)])
                write_pipe(tone.stdin, samples.tobytes(), .2)
        except (OSError, TimeoutError) as exc:
            tone_errors.append(str(exc))

    writer = threading.Thread(target=feed_tone, name='audlin-tone-generator', daemon=True)
    writer.start()
    capture_name = f'beamer.audlin.capture.{os.getpid()}'
    capture_properties = json.dumps({'node.name': capture_name,
                                     'node.description': 'Beamer AUDLIN synthetic-only capture'})
    capture = subprocess.Popen(
        ['pw-record', '--target', node_name, '--properties', capture_properties,
         '--raw', '--rate=48000', '--channels=2', '--format=s16', '-'],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    children.append(capture)
    try:
        graph = wait_for_pipewire_capture_graph(node_name, capture_name, timeout=5)
    except BaseException:
        stop.set()
        writer.join(timeout=2)
        raise
    args.linux_capture = {
        'target': node_name,
        'node_name': node_name,
        'node_serial': node.get('object.serial'),
        'capture_node_name': capture_name,
        'capture_node_serial': graph['capture_serial'],
        'linked_node_names': graph['linked_node_names'],
        'active_links': graph['active_links'],
        'graph_scope_verified': True,
        'target_mode': 'explicit-node',
        'sink_monitor': False,
        'monitoring': 'synthetic-tone-node-only',
        'timestamp_origin': 'monotonic immediately after full raw PCM block read',
    }
    try:
        first_read_ns = None
        for index in range(total):
            if stop.is_set():
                return
            pcm = read_pipe(capture.stdout, FRAME_BYTES, 2)
            if pcm is None:
                raise RuntimeError(f'PipeWire capture stopped early: {capture.stderr.read().decode("utf-8", "replace")}')
            ready_ns = time.monotonic_ns()
            if first_read_ns is None:
                first_read_ns = ready_ns
            else:
                deadline = first_read_ns / 1e9 + index * PERIOD
                if stop.wait(max(0, deadline - time.monotonic())):
                    return
            yield ready_ns, pcm
    finally:
        stop.set()
        writer.join(timeout=2)
        if tone.stdin and not tone.stdin.closed:
            tone.stdin.close()
        if capture.poll() is None:
            capture.terminate()
        if tone.poll() is None:
            tone.terminate()
    if tone_errors:
        raise RuntimeError(f'PipeWire tone generator failed: {tone_errors[0]}')


def inspect_pipewire_capture_graph(document, tone_name, capture_name):
    nodes = {}
    links = []
    for item in document:
        info = item.get('info') or {}
        props = info.get('props') or {}
        if item.get('type', '').endswith('Node'):
            nodes[item.get('id')] = props
        elif item.get('type', '').endswith('Link') and info.get('state') == 'active':
            links.append(info)
    tone = next(((node_id, props) for node_id, props in nodes.items()
                 if props.get('node.name') == tone_name), None)
    capture = next(((node_id, props) for node_id, props in nodes.items()
                    if props.get('node.name') == capture_name), None)
    if tone is None or capture is None:
        return None
    capture_id, capture_props = capture
    if capture_props.get('target.object') != tone_name:
        raise RuntimeError('PipeWire capture node does not target the synthetic tone')
    incoming = [link for link in links if link.get('input-node-id') == capture_id]
    if not incoming:
        return None
    if any(link.get('output-node-id') != tone[0] for link in incoming):
        raise RuntimeError('PipeWire capture node is linked to a non-synthetic source')
    return {
        'capture_serial': capture_props.get('object.serial'),
        'linked_node_names': [tone_name],
        'active_links': len(incoming),
    }


def wait_for_pipewire_capture_graph(tone_name, capture_name, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = subprocess.run(['pw-dump'], capture_output=True, text=True, timeout=2)
        if result.returncode:
            raise RuntimeError(f'pw-dump failed: {result.stderr.strip()}')
        graph = inspect_pipewire_capture_graph(json.loads(result.stdout), tone_name, capture_name)
        if graph:
            return graph
        time.sleep(.05)
    raise RuntimeError('PipeWire capture graph did not link exclusively to the synthetic tone')


def dominant_hz(pcm):
    left = array('h', pcm)[::2]
    crossings = sum(1 for a, b in zip(left, left[1:]) if (a < 0) != (b < 0))
    return crossings * 48000 / 2 / max(1, len(left) - 1)


def run(args):
    if sys.platform == 'win32':
        from windows_capture import precise_windows_timers
        # Windows wait rounding otherwise misses the mixer's 10 ms deadlines.
        with precise_windows_timers():
            return _run(args)
    return _run(args)


def _run(args):
    capture_clock_ns = time.perf_counter_ns if args.source == 'windows' else time.monotonic_ns
    if args.source == 'mac':  # ScreenCaptureKit path cannot list windowless sources
        check = subprocess.run([args.mac_helper, 'preflight'], capture_output=True, text=True, timeout=5)
        if check.returncode:
            print(json.dumps({'status': 'blocked', 'reason': 'Mac screen/system audio permission absent',
                              'preflight': check.stdout.strip(), 'detail': check.stderr.strip()}))
            return 3
    if sys.byteorder != 'little':
        raise RuntimeError('Prototype supports little-endian PCM hosts only')
    sessions = []
    count = getattr(args, 'sources', 1)
    mixer = AudioMixer()
    streams, transmitters, source_counts, finished = {}, {}, {}, {}
    for index in range(count):
        source_id = str(index)
        transmitters[source_id] = None
        source_counts[source_id] = 0
        finished[source_id] = threading.Event()
        mixer.add_source(source_id, delay=args.jitter_ms / 1000)
    stop = threading.Event()
    errors = []
    children = []
    encoded_ms, decoded_ms, transit_ms, ready_ms, written, tone_hz = [], [], [], [], [], []
    per_source_latency = {source_id: [] for source_id in transmitters}
    feedback = {source_id: 0 for source_id in transmitters}
    bitrates = {source_id: 96000 for source_id in transmitters}
    schedule_slip = {}
    stats = {'sent': 0, 'received': 0, 'decoded': 0, 'rejected': 0, 'bytes': 0,
             'peak_pcm': 0, 'mixed_frames': 0}
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    playback = None
    threads = []
    wall = time.monotonic()
    cpu = time.process_time()
    try:
        receiver.bind(('127.0.0.1', 0))
        receiver.settimeout(.002)
        sender.connect(receiver.getsockname())
        for source_id in transmitters:
            stream = os.urandom(16)
            pair, tx, rx = synthetic_channels(sender.getsockname(), receiver.getsockname(), stream)
            sessions.extend(pair)
            transmitters[source_id] = tx
            streams[stream] = source_id, rx
        if args.sink == 'mac':
            playback = subprocess.Popen([args.mac_helper, 'playback-timed'], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            children.append(playback)
            if read_pipe(playback.stdout, 6, 3) != b'ready\n':
                raise RuntimeError('Native playback did not become ready')

        def send(source_id):
            try:
                with Opus() as encoder:
                    stats['opus_lookahead_ms'] = encoder.lookahead / 48
                    source_args = SimpleNamespace(**vars(args))
                    source_args.tone_hz = 1000 + int(source_id) * 200
                    source_args.clock_ppm = getattr(args, 'clock_ppm', 0) * (1 if int(source_id) % 2 == 0 else -1)
                    previous_lost = clean_frames = 0
                    for seq, (captured, pcm) in enumerate(source_frames(source_args, children, stop)):
                        if seq and seq % 100 == 0:
                            lost = min(100, max(0, feedback[source_id] - previous_lost))
                            previous_lost = feedback[source_id]
                            clean_frames = clean_frames + 100 if lost == 0 else 0
                            bitrate = congestion_bitrate(bitrates[source_id], lost, max(100, clean_frames))
                            encoder.set_bitrate(bitrate)
                            bitrates[source_id] = bitrate
                            if clean_frames >= 500:
                                clean_frames = 0
                        begin = time.monotonic_ns()
                        packet = transmitters[source_id].seal(seq, seq * SAMPLES, captured, encoder.encode(pcm))
                        encoded_ms.append((time.monotonic_ns() - begin) / 1e6)
                        sender.send(packet)
                        source_counts[source_id] += 1
                        stats['sent'] += 1
                        stats['bytes'] += len(packet)
                    if getattr(source_args, 'native_tap', None):
                        args.native_tap = source_args.native_tap
                    if hasattr(source_args, 'source_schedule_slip_ms'):
                        schedule_slip[source_id] = summary(source_args.source_schedule_slip_ms)
                    if getattr(source_args, 'linux_capture', None):
                        args.linux_capture = source_args.linux_capture
                    if getattr(source_args, 'windows_capture', None):
                        args.windows_capture = source_args.windows_capture
            except Exception as exc:
                errors.append(str(exc))
            finally:
                finished[source_id].set()

        for source_id in transmitters:
            thread = threading.Thread(target=send, args=(source_id,), name=f'audeng-source-{source_id}', daemon=True)
            threads.append(thread)
            thread.start()
        deadline = wall + args.seconds + 8 + (args.tap_start_seconds if args.source == 'mac-tap' else 0)
        finished_at = None
        with mixer:
            while time.monotonic() < deadline:
                try:
                    packet, address = receiver.recvfrom(MAX_PACKET + 1)
                except socket.timeout:
                    packet = None
                if packet is not None:
                    try:
                        source_id, rx = streams[packet[4:20]]
                        frame = rx.open(packet, address)
                    except (ValueError, KeyError):
                        stats['rejected'] += 1
                    else:
                        now = time.monotonic()
                        transit_ms.append((capture_clock_ns() - frame[2]) / 1e6)
                        stats['received'] += 1
                        mixer.push(source_id, frame, now)
                for source_id, event in finished.items():
                    if event.is_set():
                        mixer.finish(source_id, source_counts[source_id])
                begin = time.monotonic_ns()
                pcm = mixer.render(time.monotonic(), max_lateness=.015)
                for source_id, values in mixer.source_stats.items():
                    feedback[source_id] = values['lost']
                if pcm is not None:
                    decoded_ms.append((time.monotonic_ns() - begin) / 1e6)
                    stats['mixed_frames'] += 1
                    captures = {}
                    for frame in mixer.last_render:
                        if frame.valid:
                            stats['decoded'] += 1
                            latency = (capture_clock_ns() - frame.captured_ns) / 1e6
                            ready_ms.append(latency)
                            per_source_latency[frame.source_id].append(latency)
                            stats['peak_pcm'] = max(stats['peak_pcm'], max(abs(x) for x in array('h', frame.pcm)))
                            tone_hz.append(dominant_hz(frame.pcm))
                            captures[frame.source_id] = frame.captured_ns
                    if playback:
                        write_pipe(playback.stdin, playback_record(pcm, mixer.last_deadline), .25)
                        written.append(captures)
                if all(event.is_set() for event in finished.values()):
                    if finished_at is None:
                        finished_at = time.monotonic()
                    if errors or (stats['received'] == stats['sent']
                                  and all(not value['active'] for value in mixer.source_stats.values())):
                        break
                    if time.monotonic() - finished_at >= .15:
                        break
            else:
                raise RuntimeError('Capture/receive deadline expired')
        if errors:
            raise RuntimeError('; '.join(errors))
        if stats['decoded'] == 0 or stats['peak_pcm'] == 0:
            raise RuntimeError('No non-silent audio decoded; loopback proof failed')
        elapsed = time.monotonic() - wall
        scope = ('PipeWire raw-pipe delivery to decoded PCM; excludes PipeWire graph, stream, and pipe buffering'
                 if args.source == 'linux' else 'PCM frame ready to decoded PCM; excludes physical headphone delay')
        if args.source == 'windows':
            scope = 'WASAPI first-sample QPC to decoded PCM; excludes render and physical headphone delay'
        stats.update(source=args.source, sink=args.sink, seconds=round(elapsed, 3),
                     security='pairing-session-audio-v1',
                     scope=scope,
                     frame_ready_to_decode_ms=summary(ready_ms),
                     frame_ready_to_udp_receive_ms=summary(transit_ms),
                     encode_encrypt_ms=summary(encoded_ms), decode_ms=summary(decoded_ms),
                     python_cpu_one_core_percent=round(100 * (time.process_time() - cpu) / elapsed, 3),
                     udp_kbit_s=round(stats['bytes'] * 8 / elapsed / 1000, 3),
                     lost=sum(value['lost'] for value in mixer.source_stats.values()),
                     late=sum(value['late'] for value in mixer.source_stats.values()),
                     jitter_resets=sum(value['resets'] for value in mixer.source_stats.values()),
                     jitter_peak=max(value['peak_queue'] for value in mixer.source_stats.values()),
                     jitter_ms=args.jitter_ms, clock_ppm=getattr(args, 'clock_ppm', 0),
                     sources=mixer.source_stats)
        for source_id, values in per_source_latency.items():
            stats['sources'][source_id]['ready_to_decode_ms'] = summary(values)
            stats['sources'][source_id]['decode_drift_ms'] = drift(values)
            stats['sources'][source_id]['decode_window_span_ms'] = window_span(values)
            stats['sources'][source_id]['final_bitrate'] = bitrates[source_id]
            stats['sources'][source_id]['source_schedule_slip_ms'] = schedule_slip.get(source_id)
        stats['tone_hz'] = summary(tone_hz)
        if getattr(args, 'native_tap', None):
            stats['native_tap'] = args.native_tap
        if getattr(args, 'linux_capture', None):
            stats['linux_capture'] = args.linux_capture
        if getattr(args, 'windows_capture', None):
            stats['windows_capture'] = args.windows_capture
        stats['missing_datagrams'] = stats['sent'] - stats['received']
        stats['undecoded_frames'] = stats['sent'] - stats['decoded']
        stats['status'] = ('ok' if stats['decoded'] == stats['sent'] and stats['lost'] == 0
                           and not any(value['buffer_holds'] or value['shed']
                                       for value in mixer.source_stats.values()) else 'degraded')
        if playback:
            playback.stdin.close()
            playback.stdin = None
            _, stderr = playback.communicate(timeout=4)
            if playback.returncode:
                raise RuntimeError(stderr.decode('utf-8', 'replace'))
            native = json.loads(stderr.decode('utf-8', 'replace').strip().splitlines()[-1])
            rendered = native.pop('rendered_ns', [])
            # For a trimmed frame, both the source timestamp and output start advance by
            # the trimmed duration. They cancel, so subtract the original period here too.
            outputs = {source_id: [] for source_id in transmitters}
            if len(rendered) != len(written) or not native.get('drained'):
                raise RuntimeError('Native playback report does not account for every mixed frame')
            for captures, end in zip(written, rendered):
                if end:
                    for source_id, start in captures.items():
                        outputs[source_id].append((end - PERIOD * 1e9 - start) / 1e6)
            output = [value for values in outputs.values() for value in values]
            path = native.get('output_device', {}).get('path_ms', 0)
            stats['native_playback'] = native
            stats['capture_to_render_ms'] = summary(output)
            # Core Audio's reported device path added on; an API estimate, not an acoustic measurement.
            stats['capture_to_output_estimate_ms'] = summary([value + path for value in output])
            stats['capture_to_output_paired'] = len(output)
            stats['capture_to_output_drift_ms'] = {source_id: drift(values) for source_id, values in outputs.items()}
            stats['capture_to_output_window_span_ms'] = {source_id: window_span(values) for source_id, values in outputs.items()}
            stats['native_drift_gate'] = (all(drift(values) is not None and abs(drift(values)) < 5
                                             and window_span(values) < 5
                                             for values in outputs.values())
                                         and not native.get('dropped_for_latency', 0)
                                         and not native.get('trimmed_samples', 0)
                                         if args.seconds >= 30 else None)
            if (native.get('dropped_for_latency', 0) or native.get('trimmed_samples', 0)
                    or stats['native_drift_gate'] is False):
                stats['status'] = 'degraded'
        print(json.dumps(stats, sort_keys=True))
        return 0 if stats['status'] == 'ok' else 4
    finally:
        stop.set()
        for session in sessions:
            session.revoke_media()
        for child in children:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            for pipe in (child.stdin, child.stdout, child.stderr):
                if pipe:
                    pipe.close()
        for thread in threads:
            thread.join(timeout=2)
        mixer.close()
        sender.close()
        receiver.close()


def drift(values):
    if len(values) < 200:
        return None
    return round(sorted(values[-100:])[50] - sorted(values[:100])[50], 3)


def window_span(values):
    medians = [sorted(values[offset:offset + 100])[50]
               for offset in range(0, len(values) - 99, 100)]
    return round(max(medians) - min(medians), 3) if len(medians) >= 2 else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', choices=('synthetic', 'mac', 'mac-tap', 'windows', 'linux'), default='synthetic')
    parser.add_argument('--sink', choices=('memory', 'mac'), default='memory')
    parser.add_argument('--seconds', type=float, default=5)
    parser.add_argument('--jitter-ms', type=int, choices=(20, 40, 60), default=20)
    parser.add_argument('--sources', type=int, choices=range(1, 5), default=1)
    parser.add_argument('--clock-ppm', type=int, default=0, help='synthetic source clock skew, alternates sign per source')
    parser.add_argument('--mac-helper')
    parser.add_argument('--windows-helper', help='compiled synthetic-only windows_audio.exe')
    parser.add_argument('--windows-rate', type=int, choices=(44100, 48000), default=44100)
    parser.add_argument('--mac-tap-app', help='app bundle wrapping the helper, with an audio-capture usage string')
    parser.add_argument('--tap-start-seconds', type=float, default=10,
                        help='first-frame deadline; raise it when a consent prompt is expected')
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or not 1 <= args.seconds <= 30:
        parser.error('duration must be 1–30 seconds')
    if abs(args.clock_ppm) > 1000 or (args.source != 'synthetic' and (args.sources != 1 or args.clock_ppm)):
        parser.error('multiple sources and clock skew require synthetic input; skew limit is 1000 ppm')
    if (args.source == 'mac' or args.sink == 'mac') and (not args.mac_helper or sys.platform != 'darwin'):
        parser.error('Mac capture/playback requires macOS and --mac-helper')
    if args.source == 'mac-tap' and not args.mac_tap_app:
        parser.error('Mac tap capture requires --mac-tap-app')
    if args.source in ('windows', 'linux') and args.sink != 'memory':
        parser.error('native capture must not recapture this probe playback')
    try:
        return run(args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({'status': 'failed', 'error': str(exc)}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
