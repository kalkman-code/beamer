"""Mac sender control only. PCM, Opus, authentication and UDP stay in the helper."""

import json
import logging
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import threading
import time

from core.audio_codec import library_path, log_stream_settings
from core.audio_macos import child_identity

CONFIG = struct.Struct('!32s16s16s16sQ')
STATUS = struct.Struct('!4sii8Q')
MAX_STATUS = 4096
LOGGER = logging.getLogger(__name__)


def opus_library_path(helper):
    override = os.environ.get('AUD1_OPUS_LIBRARY')
    if override:
        return override
    try:
        resolved = Path(helper).resolve()
    except (OSError, RuntimeError):
        resolved = None
    if resolved is not None and len(resolved.parents) > 1:
        bundled = resolved.parents[1] / 'Frameworks' / 'libopus.0.dylib'
        if bundled.is_file():
            return str(bundled)
    return library_path()


class NativeMacSender:
    def __init__(self, channel, sock, capture):
        self.channel, self.sock, self.capture = channel, sock, capture
        self.process = None
        self.process_identity = None
        self.lock = threading.RLock()
        self.cancelled = False
        self._reports = bytearray()
        self._last_error = ''
        self._settings = None

    def update(self, key, stream, source, destination, expires):
        with self.lock:
            if self.cancelled or self.process is None or self.process.poll() is not None:
                raise OSError('Native audio sender is stopped')
            record = CONFIG.pack(key, stream, source, destination, round(expires * 1e9))
            if os.write(self.process.stdin.fileno(), record) != len(record):
                raise OSError('Partial native audio control record')

    def cancel(self):
        with self.lock:
            self.cancelled = True
            process = self.process
            if process is None:
                return
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            # Only this Popen child is owned here. EOF wakes its native poll loop.
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self._signal_owned_child(process.terminate)
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self._signal_owned_child(process.kill)
                    process.wait(timeout=1)

    def _child_identity(self):
        return child_identity(self.process)

    def _signal_owned_child(self, signal_child):
        # Poll, wait and signals share this lock: an unreaped child cannot be replaced by PID reuse.
        if self.process.poll() is not None:
            return
        if self.process_identity is None or self._child_identity() != self.process_identity:
            raise OSError('Native audio child ownership could not be verified; no signal sent')
        signal_child()

    def _failure_detail(self, result):
        # The helper's fail() writes one JSON line, {"error": step and errno}, to stderr before exit.
        try:
            text = os.read(self.process.stderr.fileno(), MAX_STATUS)
        except OSError:
            text = b''
        self._read_reports(text, final=True)
        return self._last_error or f'exit {result}'

    def _read_reports(self, text, *, final=False):
        self._reports.extend(text)
        if len(self._reports) > MAX_STATUS:
            raise ValueError('Oversized native sender report')
        while b'\n' in self._reports or (final and self._reports):
            line, separator, tail = self._reports.partition(b'\n')
            self._reports[:] = tail
            line = line.decode('utf-8', 'replace').strip()
            if not line:
                continue
            try:
                report = json.loads(line)
            except ValueError:
                report = {}
            settings = report.get('audio_settings') if isinstance(report, dict) else None
            if (isinstance(settings, list) and len(settings) == 6
                    and all(type(value) is int for value in settings)):
                self._settings = log_stream_settings('send', self._settings, tuple(settings))
            else:
                detail = report.get('error') if isinstance(report, dict) else None
                self._last_error = str(detail or line)[:300]

    def run(self, worker):
        if self.sock.gettimeout() != 0:
            raise ValueError('audio transport requires a non-blocking socket')
        helper = self.capture.command[0]
        capture_fd, socket_fd = self.capture.process.stdout.fileno(), self.sock.fileno()
        host, port = self.channel._endpoint
        LOGGER.info('Audio sender transport: local=%s destination=%s family=%s bound_interface=%s helper=%s',
                    self.sock.getsockname(), (host, port), self.sock.family,
                    self.sock.getsockopt(socket.IPPROTO_IP, 25), helper)  # Darwin IP_BOUND_IF
        command = [helper, 'send-pcm', str(capture_fd), str(socket_fd), host, str(port),
                   opus_library_path(helper)]
        pending = bytearray()
        ready = False
        output_closed = False
        errors_closed = False
        startup = time.monotonic() + 5
        try:
            with self.lock:
                if self.cancelled or worker.stop.is_set():
                    return
                self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=subprocess.PIPE, bufsize=0, close_fds=True,
                                                pass_fds=(capture_fd, socket_fd))
                self.process_identity = self._child_identity()
                os.set_blocking(self.process.stdin.fileno(), False)
                os.set_blocking(self.process.stdout.fileno(), False)
                os.set_blocking(self.process.stderr.fileno(), False)
            self.channel.bind_native_sender(self)
            while True:
                if worker.stop.is_set():
                    self.cancel()
                watched = [self.process.stdout] + ([] if errors_closed else [self.process.stderr])
                readable = select.select(watched, [], [], .05)[0]
                if self.process.stderr in readable:
                    report = os.read(self.process.stderr.fileno(), MAX_STATUS - len(self._reports))
                    errors_closed = not report
                    self._read_reports(report)
                if self.process.stdout in readable:
                    value = os.read(self.process.stdout.fileno(), MAX_STATUS - len(pending))
                    if value:
                        pending.extend(value)
                        if len(pending) > MAX_STATUS:
                            raise ValueError('Oversized native sender status')
                        while len(pending) >= STATUS.size:
                            magic, qos, realtime, *values = STATUS.unpack_from(pending)
                            del pending[:STATUS.size]
                            if magic != b'ASN1':
                                raise ValueError('Invalid native sender status')
                            status = dict(zip(('sent', 'dropped', 'max_capture_to_send_ns',
                                'max_inter_send_ns', 'last_capture_ns', 'last_send_ns',
                                'late_frames', 'first_send_ns'), values))
                            status.update(qos=qos, realtime=realtime == 0,
                                scheduling_error=(f'QoS={qos}, time-constraint={realtime}'
                                                  if qos or realtime else ''))
                            worker.sent, worker.dropped = status['sent'], status['dropped']
                            worker.audio_scheduling = status['realtime']
                            worker.audio_scheduling_error = status['scheduling_error']
                            worker.native_metrics = status
                            if not ready:
                                with self.lock:
                                    if not self.cancelled and not worker.stop.is_set():
                                        self.capture.start_capture()
                            ready = True
                    else:
                        output_closed = True
                with self.lock:
                    result = self.process.poll()
                if result is not None and output_closed:
                    if pending:
                        raise ValueError('Truncated native sender status')
                    if result and not worker.stop.is_set() and not self.cancelled:
                        raise OSError(f'Native audio sender failed: {self._failure_detail(result)}')
                    return
                if not ready and time.monotonic() >= startup:
                    raise TimeoutError('Native audio sender startup timed out')
        finally:
            try:
                self.channel.revoke()
            finally:
                try:
                    self.cancel()
                finally:
                    if self.process is not None:
                        for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
                            if pipe is not None:
                                pipe.close()
