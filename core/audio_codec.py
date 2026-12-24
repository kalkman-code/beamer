"""48 kHz stereo low-delay Opus used by the opt-in desktop audio service."""

import ctypes as C
import ctypes.util
import logging
import os
from pathlib import Path
import sys

from core.audio_wire import MAX_PAYLOAD

RATE = 48000
CHANNELS = 2
SAMPLES = 480
FRAME_BYTES = SAMPLES * CHANNELS * 2
PERIOD = SAMPLES / RATE
LOGGER = logging.getLogger(__name__)
BANDWIDTHS = {1101: 'narrowband', 1102: 'mediumband', 1103: 'wideband',
              1104: 'superwideband', 1105: 'fullband'}


def log_stream_settings(direction, previous, settings):
    if settings != previous:
        rate, channels, bitrate, bandwidth, samples, coded_channels = settings
        LOGGER.info('Audio stream settings%s: direction=%s sample_rate=%d channels=%d '
                    'bitrate=%d bandwidth=%s frame_samples=%d coded_channels=%d',
                    ' changed' if previous is not None else '', direction, rate, channels,
                    bitrate, BANDWIDTHS.get(bandwidth, str(bandwidth)), samples, coded_channels)
    return settings


def library_path():
    bundled = Path(sys.executable).parent.parent / 'Frameworks' / 'libopus.0.dylib'
    if bundled.is_file():
        return str(bundled)
    windows_root = Path(getattr(sys, '_MEIPASS', Path(sys.executable).parent))
    for name in ('opus.dll', 'libopus.dll', 'libopus-0.dll'):
        if (windows_root / name).is_file():
            return str(windows_root / name)
    override = os.environ.get('AUD1_OPUS_LIBRARY')
    if override:
        return override
    for name in ('libopus.so.0', 'libopus.so'):
        if (windows_root / name).is_file():
            return str(windows_root / name)
    return ctypes.util.find_library('opus')


class Opus:
    def __init__(self):
        path = library_path()
        if not path:
            raise RuntimeError('Set AUD1_OPUS_LIBRARY to a built libopus; no automatic install')
        self.lib = C.CDLL(path)
        lib = self.lib
        lib.opus_encoder_create.argtypes = [C.c_int, C.c_int, C.c_int, C.POINTER(C.c_int)]
        lib.opus_encoder_create.restype = C.c_void_p
        lib.opus_decoder_create.argtypes = [C.c_int, C.c_int, C.POINTER(C.c_int)]
        lib.opus_decoder_create.restype = C.c_void_p
        lib.opus_encode.argtypes = [C.c_void_p, C.POINTER(C.c_int16), C.c_int, C.c_void_p, C.c_int32]
        lib.opus_decode.argtypes = [C.c_void_p, C.c_void_p, C.c_int32, C.POINTER(C.c_int16), C.c_int, C.c_int]
        lib.opus_encoder_destroy.argtypes = [C.c_void_p]
        lib.opus_decoder_destroy.argtypes = [C.c_void_p]
        lib.opus_packet_get_bandwidth.argtypes = [C.c_void_p]
        lib.opus_packet_get_nb_channels.argtypes = [C.c_void_p]
        lib.opus_packet_get_nb_samples.argtypes = [C.c_void_p, C.c_int32, C.c_int]
        # ctypes needs the fixed prefix for variadic calls on Apple Silicon.
        lib.opus_encoder_ctl.argtypes = [C.c_void_p, C.c_int]
        lib.opus_encoder_ctl.restype = C.c_int
        self.encoder = self.decoder = None
        self._settings = {}
        error = C.c_int()
        try:
            self.encoder = lib.opus_encoder_create(RATE, CHANNELS, 2051, C.byref(error))
            self._check(error.value)
            self.decoder = lib.opus_decoder_create(RATE, CHANNELS, C.byref(error))
            self._check(error.value)
            for request, value in ((4002, 96000), (4006, 0), (4010, 5)):
                self._check(lib.opus_encoder_ctl(self.encoder, request, C.c_int(value)))
            lookahead = C.c_int()
            self._check(lib.opus_encoder_ctl(self.encoder, 4027, C.byref(lookahead)))
            self.lookahead = lookahead.value
        except Exception:
            self.close()
            raise

    @staticmethod
    def _check(result):
        if result < 0:
            raise ValueError(f'Opus error {result}')
        return result

    def encode(self, pcm):
        if len(pcm) != FRAME_BYTES:
            raise ValueError('expected 10 ms stereo s16 PCM at 48 kHz')
        samples = (C.c_int16 * (SAMPLES * CHANNELS)).from_buffer_copy(pcm)
        output = C.create_string_buffer(MAX_PAYLOAD)
        length = self._check(self.lib.opus_encode(self.encoder, samples, SAMPLES, output, MAX_PAYLOAD))
        payload = output.raw[:length]
        self._log_packet('send', payload)
        return payload

    def _log_packet(self, direction, payload):
        samples = self._check(self.lib.opus_packet_get_nb_samples(payload, len(payload), RATE))
        settings = (RATE, CHANNELS, len(payload) * 8 * RATE // samples,
                    self._check(self.lib.opus_packet_get_bandwidth(payload)), samples,
                    self._check(self.lib.opus_packet_get_nb_channels(payload)))
        self._settings[direction] = log_stream_settings(direction, self._settings.get(direction), settings)

    def set_bitrate(self, bitrate):
        if not isinstance(bitrate, int) or not 24000 <= bitrate <= 96000:
            raise ValueError('bitrate must be between 24 and 96 kbit/s')
        self._check(self.lib.opus_encoder_ctl(self.encoder, 4002, C.c_int(bitrate)))

    def decode(self, payload):
        if len(payload) > MAX_PAYLOAD:
            raise ValueError('oversized Opus frame')
        output = (C.c_int16 * (SAMPLES * CHANNELS))()
        count = self._check(self.lib.opus_decode(self.decoder, payload or None, len(payload), output, SAMPLES, 0))
        if count != SAMPLES:
            raise ValueError('unexpected Opus duration')
        if payload:
            self._log_packet('receive', payload)
        return bytes(output)

    def close(self):
        if self.encoder:
            self.lib.opus_encoder_destroy(self.encoder)
            self.encoder = None
        if self.decoder:
            self.lib.opus_decoder_destroy(self.decoder)
            self.decoder = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
