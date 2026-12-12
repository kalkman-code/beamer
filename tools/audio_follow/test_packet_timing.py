import json
from pathlib import Path
import struct
import tempfile
import unittest

from packet_timing import analyse, packets


def block(kind, body):
    body += bytes((-len(body)) % 4)
    length = len(body) + 12
    return struct.pack('<II', kind, length) + body + struct.pack('<I', length)


def capture(rows, resolution=6, wifi_truncated=False):
    section = block(0x0A0D0D0A, struct.pack('<IHHq', 0x1A2B3C4D, 1, 0, -1))
    interface = block(1, struct.pack('<HHIHHB', 1, 0, 128, 9, 1, resolution) + bytes(3) + bytes(4))
    result = section + interface
    for sequence, timestamp, captured_ns in rows:
        prefix = bytearray(62 if wifi_truncated else 42)
        if wifi_truncated:
            prefix[34] = 0x45
            prefix[43] = 17
            prefix[46:50] = bytes([192, 0, 2, 7])
            prefix[54:56] = struct.pack('!H', 50000)
        packet = prefix + struct.pack('!4s16s16s16sQQQ', b'AUD2', b's' * 16,
                                        b'a' * 16, b'b' * 16, sequence, sequence * 480, captured_ns)
        if wifi_truncated:
            packet = packet[:128]
        result += block(6, struct.pack('<IIIII', 0, timestamp >> 32, timestamp & 0xFFFFFFFF,
                                       len(packet), len(packet)) + packet)
    return result


class PacketTimingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)

    def test_decimal_and_binary_timestamp_resolution(self):
        for resolution, ticks, expected in ((6, 1_800_000_000_000_001, 1_800_000_000_000_001_000),
                                             (9, 1_800_000_000_000_000_001, 1_800_000_000_000_000_001),
                                             (128 + 10, 1024, 1_000_000_000)):
            with self.subTest(resolution=resolution):
                path = self.path / 'trace.pcapng'
                path.write_bytes(capture([(42, ticks, 9000)], resolution))
                row, = packets(path)
                self.assertEqual(row['timestamp_ns'], expected)
                self.assertEqual(row['captured_ns'], 9000)

    def test_malformed_block_is_rejected(self):
        path = self.path / 'trace.pcapng'
        path.write_bytes(capture([(42, 1000, 9000)])[:-1])
        with self.assertRaises(ValueError):
            list(packets(path))

    def test_wifi_truncation_retains_sequence_and_requires_exact_source_flow(self):
        pcap = self.path / 'wifi.pcapng'
        pcap.write_bytes(capture([(42, 1_000_000, 100)], wifi_truncated=True))
        row, = packets(pcap)
        self.assertEqual(row['sequence'], 42)
        self.assertIsNone(row['captured_ns'])
        self.assertEqual(row['source_address'], ['192.0.2.7', 50000])
        receipt = self.path / 'receipt.json'
        data = {
            'sender': {'frame_trace': {'send_completed': []}},
            'receiver': {'helper_report': {}, 'sources': {}, 'frame_trace': {
                'raw_arrivals': [dict(sequence=42, captured_ns=100, at_ns=500,
                                      address=['192.0.2.7', 50001])]}}}
        receipt.write_text(json.dumps(data))
        self.assertEqual(analyse(receipt, {'NIC': pcap})['capture_counts']['NIC']['matched'], 0)
        data['receiver']['frame_trace']['raw_arrivals'][0]['address'][1] = 50000
        receipt.write_text(json.dumps(data))
        counts = analyse(receipt, {'NIC': pcap})['capture_counts']['NIC']
        self.assertEqual(counts['matched'], 1)
        self.assertEqual(counts['matched_by_flow_and_sequence'], 1)

    def test_correlation_uses_sequence_and_capture_stamp_and_compares_intervals(self):
        pcap = self.path / 'trace.pcapng'
        pcap.write_bytes(capture([(41, 1_000_000, 100), (41, 1_000_001, 100),
                                  (42, 1_400_000, 200), (43, 1_410_000, 999)]))
        receipt = self.path / 'receipt.json'
        receipt.write_text(json.dumps(dict(
            sender=dict(frame_trace=dict(send_completed=[[41, 50_000_000_000], [42, 50_010_000_000], [43, 50_020_000_000]])),
            receiver=dict(helper_report={}, sources={}, frame_trace=dict(raw_arrivals=[
                dict(sequence=41, captured_ns=100, at_ns=800_000_000_000),
                dict(sequence=42, captured_ns=200, at_ns=800_401_000_000),
                dict(sequence=43, captured_ns=300, at_ns=800_410_000_000)])))))
        result = analyse(receipt, {'nic': pcap})
        gap = result['largest_socket_gaps'][0]
        self.assertEqual(gap['sequences'], [41, 42])
        self.assertEqual(gap['socket_gap_ms'], 401)
        self.assertEqual(gap['sender_return_gap_ms'], 10)
        self.assertEqual(gap['kernel_gap_ms'], {'nic': 400})
        self.assertEqual(result['capture_counts']['nic']['matched'], 2)
        self.assertEqual(result['capture_counts']['nic']['duplicates'], 1)


if __name__ == '__main__':
    unittest.main()
