"""Correlate synthetic AUD2 packet captures with application traces by sequence.

Only same-clock intervals are compared. A NIC observation is a driver indication,
not the hardware's over-the-air receive time.
"""

import argparse
from collections import Counter
from fractions import Fraction
import json
from pathlib import Path
import struct


def packets(path):
    data = Path(path).read_bytes()
    offset = 0
    endian = '<'
    resolutions = []
    while offset < len(data):
        if len(data) - offset < 12:
            raise ValueError('Truncated pcapng block header')
        if data[offset:offset + 4] == b'\x0a\x0d\x0d\x0a':
            endian = '<' if data[offset + 8:offset + 12] == b'\x4d\x3c\x2b\x1a' else '>'
            resolutions = []
        kind, length = struct.unpack_from(endian + 'II', data, offset)
        if length < 12 or length % 4 or offset + length > len(data):
            raise ValueError('Invalid pcapng block length')
        if struct.unpack_from(endian + 'I', data, offset + length - 4)[0] != length:
            raise ValueError('Mismatched pcapng block trailer')
        body = data[offset + 8:offset + length - 4]
        if kind == 1:
            resolution = 1_000
            option = 8
            while option + 4 <= len(body):
                code, size = struct.unpack_from(endian + 'HH', body, option)
                value = body[option + 4:option + 4 + size]
                if code == 9:
                    exponent = value[0]
                    resolution = Fraction(1_000_000_000, 2 ** (exponent & 127) if exponent & 128 else 10 ** exponent)
                if code == 0:
                    break
                option += 4 + (size + 3) // 4 * 4
            resolutions.append(resolution)
        elif kind == 6:
            interface, high, low, captured, _ = struct.unpack_from(endian + 'IIIII', body)
            packet = body[20:20 + captured]
            magic = packet.find(b'AUD2')
            if 0 <= magic <= 64 and len(packet) >= magic + 60:
                _, stream, source, destination, seq = struct.unpack_from('!4s16s16s16sQ', packet, magic)
                sample = struct.unpack_from('!Q', packet, magic + 60)[0] if len(packet) >= magic + 68 else None
                captured_ns = struct.unpack_from('!Q', packet, magic + 68)[0] if len(packet) >= magic + 76 else None
                source_address = None
                if magic >= 28 and packet[magic - 28] == 0x45 and packet[magic - 19] == 17:
                    source_address = ['.'.join(str(n) for n in packet[magic - 16:magic - 12]),
                                      struct.unpack_from('!H', packet, magic - 8)[0]]
                if (source == b'a' * 16 and destination == b'b' * 16
                        and (sample is None or sample == seq * 480)):
                    yield dict(sequence=seq, captured_ns=captured_ns,
                               timestamp_ns=round(((high << 32) | low) * resolutions[interface]),
                               interface=interface, source_address=source_address)
        offset += length


def analyse(receipt, captures):
    data = json.loads(Path(receipt).read_text())
    raw = {r['sequence']: r for r in data['receiver']['frame_trace']['raw_arrivals']}
    sender = {r[0]: r for r in data['sender']['frame_trace']['send_completed']}
    layers = {}
    counts = {}
    for name, path in captures.items():
        rows = list(packets(path))
        layers[name] = {}
        for row in rows:
            seq = row['sequence']
            if seq in raw and (raw[seq]['captured_ns'] == row['captured_ns']
                    or (row['captured_ns'] is None and row['source_address'] is not None
                        and raw[seq].get('address') == row['source_address'])):
                if seq not in layers[name] or row['timestamp_ns'] < layers[name][seq]['timestamp_ns']:
                    layers[name][seq] = row
        counts[name] = dict(packets=len(rows), matched=len(layers[name]),
                            matched_by_flow_and_sequence=sum(r['captured_ns'] is None for r in layers[name].values()),
                            duplicates=len(rows) - len({r['sequence'] for r in rows}),
                            interfaces=dict(Counter(r['interface'] for r in rows)))
    gaps = []
    for seq in sorted(raw):
        prior = seq - 1
        if prior not in raw or prior not in sender or seq not in sender:
            continue
        gap = (raw[seq]['at_ns'] - raw[prior]['at_ns']) / 1e6
        row = dict(sequences=[prior, seq], socket_gap_ms=gap,
                   sender_return_gap_ms=(sender[seq][1] - sender[prior][1]) / 1e6,
                   capture_gap_ms=(raw[seq]['captured_ns'] - raw[prior]['captured_ns']) / 1e6,
                   kernel_gap_ms={})
        for name, layer in layers.items():
            if prior in layer and seq in layer:
                row['kernel_gap_ms'][name] = (layer[seq]['timestamp_ns'] - layer[prior]['timestamp_ns']) / 1e6
        gaps.append(row)
    receiver = data['receiver']
    for name, layer in layers.items():
        counts[name]['matched_consecutive_pairs'] = sum(seq - 1 in layer for seq in layer)
    matched = [row for row in gaps if len(row['kernel_gap_ms']) == len(layers) and layers]
    transits = {}
    names = list(layers)
    if len(names) == 2:
        first, second = names
        values = sorted((layers[second][seq]['timestamp_ns'] - row['timestamp_ns']) / 1e6
                        for seq, row in layers[first].items() if seq in layers[second])
        if values:
            transits[first + '_to_' + second + '_ms'] = dict(
                count=len(values), min=values[0], p95=values[int((len(values) - 1) * .95)], max=values[-1])
    return dict(receipt=str(receipt), captures={k: str(v) for k, v in captures.items()},
                capture_counts=counts, largest_socket_gaps=sorted(gaps, key=lambda r: r['socket_gap_ms'], reverse=True)[:20],
                largest_fully_matched_socket_gaps=sorted(matched, key=lambda r: r['socket_gap_ms'], reverse=True)[:20],
                kernel_layer_transit=transits,
                socket_gaps_above_200_ms=sum(r['socket_gap_ms'] > 200 for r in gaps),
                native=receiver['helper_report'],
                glitch_percent={k: 100 * (s['missing'] + s['buffer_holds'] + s['shed']) / s['received']
                                for k, s in receiver['sources'].items()},
                limits='Driver-edge timestamps are not hardware radio timestamps. Sender return is not kernel transmit. No cross-host absolute time subtraction. Missing packet observations are not evidence of network loss. A truncated capture stamp requires an exact sender IP/UDP-port and sequence match.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('--capture', action='append', default=[], metavar='NAME=PCAPNG')
    args = parser.parse_args()
    print(json.dumps(analyse(args.receipt, dict(item.split('=', 1) for item in args.capture)), indent=2))
