"""Generated state transitions and fragmented readers, without opening native devices."""

import base64
import copy
import hashlib
import json
from pathlib import Path
import random
import socket
import struct
import tempfile
import time
import unittest
from unittest import mock

from core import clipboard, file_transfer, group_crypto, group_pairing, group_recovery, pairing, protocol, video_contract
from core.tests.test_network_fuzz import A, B, ID, SEED, mutations, parsed
from core.tests import made_up_time, test_group_pairing as groups, test_video_security as videos


class FragmentedSocket:
    def __init__(self, data, rng, *, clock=None, step=0.):
        self.data, self.rng, self.reads = data, rng, 0
        self.timeout = 5.
        self.clock, self.step = clock, step

    def gettimeout(self):
        return self.timeout

    def settimeout(self, value):
        self.timeout = value

    def recv(self, count):
        self.reads += 1
        if self.clock is not None:
            self.clock[0] += self.step
        count = min(count, self.rng.randrange(1, 8))
        data, self.data = self.data[:count], self.data[count:]
        return data


@made_up_time.each_test
class FramingProperties(unittest.TestCase):
    def test_generated_lengths_truncation_and_fragmentation(self):
        rng = random.Random(SEED)
        for size in (0, 1, 4, 31, 255, 1024, 1025, 2**32 - 1):
            for cut in (0, 1, 3, 4, 9, 40, 2048):
                body = pairing.encode({'type': 'find'})
                sock = FragmentedSocket((struct.pack('>I', size) + body)[:cut], rng)
                try:
                    result = pairing._recv_frame(sock, time.monotonic() + 1)
                except pairing.PairingError:
                    pass
                else:
                    self.assertEqual(size, len(body))
                    self.assertEqual(result['type'], 'find')
                self.assertLess(sock.reads, 1028)
                sock = FragmentedSocket((struct.pack('>I', size) + b'x' * min(size, 1024))[:cut], rng)
                try:
                    result = protocol.recv_frame(sock, limit=1024)
                except (protocol.ProtocolError, protocol.ConnectionClosed):
                    pass
                else:
                    self.assertEqual(len(result), size)
                self.assertEqual(sock.timeout, 5.)
                self.assertLess(sock.reads, 1028)
        for _ in range(100):
            body = pairing.encode({'type': 'find', 'extra': 'x' * rng.randrange(500)})
            sock = FragmentedSocket(struct.pack('>I', len(body)) + body, rng)
            self.assertEqual(pairing._recv_frame(sock, time.monotonic() + 1)['type'], 'find')

    def test_a_trickling_peer_cannot_extend_either_frame_deadline(self):
        rng = random.Random(SEED)
        for read, errors in ((lambda s: protocol.recv_frame(s, deadline=1.), (socket.timeout,)),
                             (lambda s: pairing._recv_frame(s, deadline=1.), (pairing.PairingError,))):
            clock = [0.]
            sock = FragmentedSocket(struct.pack('>I', 1000) + b'x' * 1000, rng, clock=clock, step=.2)
            with mock.patch.object(time, 'monotonic', side_effect=lambda: clock[0]):
                with self.assertRaises(errors):
                    read(sock)
            self.assertLessEqual(sock.reads, 6)


@made_up_time.each_test
class PairingStateProperties(unittest.TestCase):
    def test_v3_mutated_answers_and_completions_never_produce_a_different_token(self):
        saved = []
        host = pairing.PairingHost(name='Host', identity=B, version=3, platform='linux', port=24820,
                                   store=lambda entry, *a: saved.append(entry))
        host.begin()
        client = pairing.PairingClient(host.pair_id, host.code, 'Client', A,
                                       version=3, platform='macos', port=24820)
        answer = host.handle(client.start(), '192.0.2.1', via='synthetic')
        reference = copy.copy(client)
        expected_confirm = reference.accept(answer)
        for index, candidate in enumerate(mutations(answer)):
            if not isinstance(candidate, dict):
                continue
            receiver = copy.copy(client)
            with self.subTest(phase='answer', mutation=index):
                try:
                    confirmation = receiver.accept(candidate)
                except pairing.PairingError:
                    self.assertIsNone(receiver._token)
                    continue
                self.assertEqual(candidate, answer)
                self.assertTrue(all(type(candidate[key]) is type(value) for key, value in answer.items()))
                self.assertEqual(confirmation, expected_confirm)
                self.assertEqual(receiver._token, reference._token)
                self.assertEqual(receiver.host_identity, B)
                self.assertEqual((receiver.host_name, receiver.host_platform, receiver.host_port),
                                 ('Host', 'linux', 24820))
        confirm = client.accept(answer)
        done = host.handle(confirm, '192.0.2.1', via='synthetic')
        expected = client.finish(done)
        self.assertEqual(len(saved), 1)
        for index, candidate in enumerate(mutations(done)):
            if not isinstance(candidate, dict):
                continue
            with self.subTest(phase='done', mutation=index):
                try:
                    token = client.finish(candidate)
                except pairing.PairingError:
                    continue
                self.assertEqual(token, expected)

    def test_randomised_nearby_delivery_requires_both_approvals_and_expires(self):
        from core.tests.test_easy_pair import windows
        rng = random.Random(SEED)
        for _ in range(30):
            a, b, clock = windows()
            for _ in range(20):
                packets = [(b, message, '192.0.2.1') for message in a.messages()]
                packets += [(a, message, '192.0.2.2') for message in b.messages()]
                rng.shuffle(packets)
                for receiver, message, source in packets:
                    if rng.randrange(4):
                        receiver.receive(message, source)
                        if rng.randrange(2):
                            receiver.receive(message, source)
                self.assertFalse(a.ready or b.ready)
            self.assertEqual(a.sas, b.sas)
            self.assertIsNotNone(a.sas)
            a.approve(a.sas, a.attempt)
            for message in a.messages():
                b.receive(message, '192.0.2.1')
            self.assertFalse(a.ready or b.ready)
            b.approve(b.sas, b.attempt)
            for message in b.messages():
                a.receive(message, '192.0.2.2')
            self.assertTrue(a.ready and b.ready)
            self.assertEqual(a.token, b.token)
            clock[0] += 61
            self.assertFalse(a.ready or b.ready)
            self.assertIsNone(a.token)
            self.assertIsNone(b.token)

    def test_qr_generated_field_mutations_are_domain_errors(self):
        seed = pairing.qr_text('192.0.2.20', 24821, '123456', bytes(range(16)))
        rng = random.Random(SEED)
        cases = ['', seed, seed + '&host=192.0.2.21', seed.replace('24821', '65536')]
        for _ in range(1000):
            at = rng.randrange(len(seed))
            cases.append(seed[:at] + rng.choice(('\0', '\ud800', '&', '%', 'x', '?')) + seed[at + 1:])
        for text in cases:
            try:
                result = pairing.read_qr(text)
            except pairing.PairingError:
                continue
            self.assertTrue(pairing._code_ok(result['code']))
            self.assertEqual(len(result['secret']), 16)


@made_up_time.each_test
class FileStateProperties(unittest.TestCase):
    def test_offer_manifest_and_cancel_sequences_stay_bounded_and_expire(self):
        rng = random.Random(SEED)
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
            sent = []
            transfers = file_transfer.FileTransfers(lambda peer, m: sent.append(m) or True,
                lambda: {'files_receive': True, 'files_max_mib': 1, 'files_destination': root})
            try:
                # Drive the serial worker's shared receive implementation synchronously.
                transfers._peers[A] = ['files_v1']
                manifest = [{'path': 'test.txt', 'kind': 'file', 'size': 4,
                             'sha256': hashlib.sha256(b'test').hexdigest()}]
                digest = hashlib.sha256(file_transfer._json(manifest)).hexdigest()
                offered = 0
                for turn in range(100):
                    ident = f'{turn:032x}'
                    offer = dict(kind='offer', id=ident, manifest=digest, count=1, total=4, name='test.txt')
                    page = dict(kind='manifest', id=ident, manifest=digest, start=0, entries=manifest)
                    sequence = [offer, page, dict(kind='finish', id=ident, manifest=digest),
                                dict(kind='resume', id=ident, manifest=digest),
                                dict(kind='chunk', id=ident, offset=0, bytes='dGVzdA==')]
                    if turn:
                        sequence += rng.choices(sequence, k=5)
                        rng.shuffle(sequence)
                    for data in sequence:
                        transfers._receive(A, data, file_transfer._wire_size({'type': 'file', 'data': data}))
                        offered += int(transfers._states.get(ident, {}).get('state') == 'offered')
                    if turn % 2:
                        transfers._receive(A, dict(kind='cancel', id=ident), 100)
                    else:
                        expired = time.monotonic() + file_transfer.OFFER_TIMEOUT_SECONDS + 1
                        with mock.patch.object(time, 'monotonic', return_value=expired):
                            transfers._tick()
                    self.assertLessEqual(sum(t['state'] not in file_transfer.TERMINAL
                                             for t in transfers._states.values()), file_transfer.MAX_ACTIVE)
                    self.assertFalse(any(Path(root).iterdir()))
                self.assertTrue(all(t['state'] in file_transfer.TERMINAL for t in transfers._states.values()))
                self.assertLessEqual(len(transfers.snapshot()), file_transfer.MAX_RECORDS)
                self.assertGreater(offered, 0)
            finally:
                transfers.close()

    def test_accepted_chunk_sequences_commit_only_the_verified_payload(self):
        rng = random.Random(SEED)
        completed, failed = 0, 0
        for turn in range(50):
            with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as root:
                transfers = file_transfer.FileTransfers(lambda *a: True,
                    lambda: {'files_receive': True, 'files_max_mib': 1, 'files_destination': root})
                transfers._peers[A] = ['files_v1']
                raw = rng.randbytes(128)
                manifest = [{'path': 'test.bin', 'kind': 'file', 'size': len(raw),
                             'sha256': hashlib.sha256(raw).hexdigest()}]
                digest = hashlib.sha256(file_transfer._json(manifest)).hexdigest()

                def receive(data):
                    transfers._receive(A, data, file_transfer._wire_size({'type': 'file', 'data': data}))

                try:
                    receive(dict(kind='offer', id=ID, manifest=digest, count=1, total=len(raw), name='test.bin'))
                    receive(dict(kind='manifest', id=ID, manifest=digest, start=0, entries=manifest))
                    self.assertEqual(transfers._states[ID]['state'], 'offered')
                    transfers._accept(ID)
                    self.assertEqual(transfers._states[ID]['state'], 'transferring')
                    self.assertTrue(transfers._states[ID]['accepted'])
                    chunks = [dict(kind='chunk', id=ID, offset=offset,
                        bytes=base64.b64encode(raw[offset:offset + 32]).decode()) for offset in range(0, len(raw), 32)]
                    if turn == 0:
                        chunks = [chunk for chunk in chunks for _ in range(2)]
                    elif turn == 1:
                        chunks[0]['bytes'] = base64.b64encode(b'!' * 32).decode()
                    else:
                        chunks += rng.choices(chunks, k=3)
                        rng.shuffle(chunks)
                    for chunk in chunks:
                        receive(chunk)
                    receive(dict(kind='finish', id=ID, manifest=digest))
                    transfer = transfers._states[ID]
                    self.assertIn(transfer['state'], file_transfer.TERMINAL)
                    if transfer['state'] == 'complete':
                        completed += 1
                        self.assertEqual((Path(transfer['path']) / 'test.bin').read_bytes(), raw)
                    else:
                        failed += 1
                        self.assertEqual(list(Path(root).iterdir()), [])
                finally:
                    for transfer in transfers._states.values():
                        transfers._cleanup(transfer)
                    transfers.close()
        self.assertGreater(completed, 0)
        self.assertGreater(failed, 0)


@made_up_time.each_test
class GroupStateProperties(unittest.TestCase):
    def test_valid_signed_grant_field_mutations_never_install_without_consent(self):
        fixture = groups.GroupTests()
        fixture.setUp()
        net, a, b, c = fixture.net, fixture.a, fixture.b, fixture.c
        a.service.introduce(fixture.gid, c.id, b.id)
        source, target, seed = next(item for item in net.queue if item[1] == b.id)
        for index, candidate in enumerate(mutations(seed)):
            if isinstance(candidate, dict) and isinstance(candidate.get('data'), dict):
                data = candidate['data']
                if 'grant' in data:
                    try:
                        data['signature'] = group_crypto.sign(a.seed, 'grant', data['grant'])
                    except ValueError:
                        pass
            with self.subTest(mutation=index):
                b.service.handle(source, candidate)
                self.assertEqual([peer['id'] for peer in b.peers], [a.id])
        net.now += 61 + group_pairing.CLOCK_SKEW_SECONDS
        b.service.flush()
        self.assertEqual(b.service.pending(), [])
        self.assertEqual([peer['id'] for peer in b.peers], [a.id])

    def test_reordered_replayed_introductions_eventually_settle_with_one_pair(self):
        rng = random.Random(SEED)
        for _ in range(10):
            fixture = groups.GroupTests()
            fixture.setUp()
            net, a, b, c = fixture.net, fixture.a, fixture.b, fixture.c
            request = a.service.introduce(fixture.gid, c.id, b.id)
            captured = copy.deepcopy(net.queue)
            for _ in range(25):
                rng.shuffle(net.queue)
                if net.queue:
                    net.queue.append(copy.deepcopy(rng.choice(net.queue)))
                net.drain()
                for node in (b, c):
                    if any(p['id'] == request for p in node.service.pending()):
                        node.service.approve(request)
                    node.service.flush()
                a.service.flush()
            net.drain()
            self.assertEqual(len([peer for peer in b.peers if peer['id'] == c.id]), 1)
            self.assertEqual(len([peer for peer in c.peers if peer['id'] == b.id]), 1)
            self.assertEqual(next(p['token'] for p in b.peers if p['id'] == c.id),
                             next(p['token'] for p in c.peers if p['id'] == b.id))
            net.now += 61 + group_pairing.CLOCK_SKEW_SECONDS
            for node in (a, b, c):
                node.service.flush()
            for source, target, message in captured:
                self.assertFalse(net.nodes[target].service.handle(source, message))

    def test_recovery_datagram_field_mutations_do_not_install_or_crash(self):
        fixture = groups.GroupTests()
        fixture.setUp()
        recovery = group_recovery.OwnerRecovery(fixture.b.service)
        seed = {'type': group_recovery.TYPE, 'phase': 'hello', 'b': {}, 's': ''}
        for index, candidate in enumerate(mutations(seed)):
            if not isinstance(candidate, dict):
                continue
            with self.subTest(mutation=index):
                recovery.receive(candidate, ('192.0.2.20', 24821))
                self.assertEqual([p['id'] for p in fixture.b.peers], [fixture.a.id])


@made_up_time.each_test
class VideoProperties(unittest.TestCase):
    def test_video_control_field_mutations_are_domain_errors(self):
        vectors = json.loads((Path(__file__).parents[2] / 'docs/pipj2/vectors.json').read_text())
        for seed in vectors:
            for index, candidate in enumerate(mutations(seed)):
                with self.subTest(kind=seed['type'], mutation=index):
                    try:
                        video_contract.validate(parsed(candidate))
                    except ValueError:
                        pass

    def test_fragment_mutations_and_reordering_cannot_deliver_corrupt_video(self):
        fixture = videos.VideoTests()
        fixture.setUp()
        payload = b'synthetic frame' * 300
        packets = list(fixture.packets(payload=payload))
        rng = random.Random(SEED)
        for _ in range(300):
            fixture.clock.now += .0001
            packet = bytearray(rng.choice(packets))
            packet[rng.randrange(len(packet))] ^= rng.randrange(1, 256)
            with self.assertRaises(ValueError):
                fixture.rx.open(bytes(packet), ('127.0.0.1', 24830))
        fixture.clock.now += .05
        rng.shuffle(packets)
        result = fixture.receive(packets)
        self.assertEqual(result.payload, payload)
        for packet in packets:
            with self.assertRaises(ValueError):
                fixture.rx.open(packet, ('127.0.0.1', 24830))


if __name__ == '__main__':
    unittest.main()
