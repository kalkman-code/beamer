"""Reproducible network boundary properties; synthetic identities and no native devices."""

import base64
import copy
import hashlib
import json
from pathlib import Path
import random
import struct
import threading
import unittest

from core import (audio_service, audio_wire, beam_wire, clipboard, desktop_context_wire,
                  drop_helper_protocol, file_transfer, group_crypto, pairing, portal_wire,
                  protocol, headless_media)
from core.tests import pngs
from core.tests.test_group_pairing import Network
from core.tests.test_portal_wire import frame, request
from core.tests.test_headless_media_contract import offer as headless_offer


SEED = 0xBEA026
ID = 'a' * 32
A, B = b'a' * 16, b'b' * 16
VALUES = (None, False, True, -1, 0, 1, 2**64, 10**100, 0.5, '', '\ud800',
          '\x00', 'x', [], {}, [None], {'x': 1})


def mutations(value):
    """Replace/delete every JSON field, including fields below valid outer envelopes."""
    for replacement in VALUES:
        yield copy.deepcopy(replacement)
    if isinstance(value, dict):
        for key, child in value.items():
            missing = copy.deepcopy(value)
            del missing[key]
            yield missing
            for changed in mutations(child):
                yield {**copy.deepcopy(value), key: changed}
    elif isinstance(value, list):
        for index, child in enumerate(value):
            for changed in mutations(child):
                changed_list = copy.deepcopy(value)
                changed_list[index] = changed
                yield changed_list


def parsed(value):
    return protocol.parse_message(json.dumps(value).encode()) if isinstance(value, dict) else value


def link_pair():
    token = protocol.id_text(bytes(range(32)))
    a = protocol.LinkSession(token, protocol.ROLE_INITIATOR)
    b = protocol.LinkSession(token, protocol.ROLE_RESPONDER)
    b.accept_preamble(a.preamble())
    a.accept_preamble(b.preamble())
    return a, b


class ParserProperties(unittest.TestCase):
    def test_all_control_validators_are_total_over_json_field_mutations(self):
        seeds = [protocol.hello_v6(A, 'Synthetic', 'linux', '1.6.0', [], 24820),
                 protocol.welcome_v6(B, 'Synthetic', 'windows', '1.6.0', [], True),
                 protocol.ping_msg(), protocol.scroll_msg(1, seq=1), protocol.key_msg('keydown', 'a', seq=1),
                 protocol.mousemove_msg(1, 2, seq=1), protocol.text_msg('text', seq=1),
                 protocol.clipboard_msg('text'), protocol.focus_v6(1, B),
                 protocol.accept_msg(1), protocol.refuse_msg(1, 'busy'),
                 protocol.accepts_msg(True), protocol.switch_v6(1, A),
                 protocol.ack_v6(1, 0), protocol.arrangement_v6('left', 100, A),
                 protocol.paired_msg([A]), protocol.file_msg('offer', id=ID),
                 protocol.file_drag_msg('begin', ID), protocol.desktop_action_msg('next')]
        readers = [protocol.read_message, protocol.read_hello, protocol.read_welcome,
                   protocol.read_ping, protocol.read_input, protocol.read_clipboard,
                   protocol.read_accept, protocol.read_refuse, protocol.read_accepts,
                   protocol.read_switch, protocol.read_ack, protocol.read_paired,
                   protocol.read_file, protocol.read_file_drag, protocol.read_identify_screens,
                   protocol.read_desktop_action,
                   lambda m: protocol.read_focus(m, B),
                   lambda m: protocol.read_arrangement_v6(m, 100)]
        for seed in seeds:
            for index, value in enumerate(mutations(seed)):
                message = parsed(value)
                for reader in readers:
                    with self.subTest(kind=seed['type'], mutation=index, reader=reader.__name__):
                        try:
                            reader(message)
                        except protocol.ProtocolError:
                            pass

    def test_rich_clipboard_and_audio_control_validators_are_total(self):
        seeds = [({'type': clipboard.MESSAGE, 'data': {'kind': 'offer', 'id': ID}}, clipboard.valid_message),
                 ({'type': 'audio_stop', 'version': 1, 'stream': protocol.id_text(A), 'sequence': 1},
                  audio_service.AudioService._valid),
                 ({'type': 'audio_offer', 'version': 1, 'stream': protocol.id_text(A),
                   'source': protocol.id_text(A), 'destination': protocol.id_text(B), 'port': 24823},
                  audio_service.AudioService._valid),
                 ({'type': 'audio_renew', 'version': 1, 'stream': protocol.id_text(A),
                   'source': protocol.id_text(A), 'destination': protocol.id_text(B), 'epoch': 2},
                  audio_service.AudioService._valid)]
        for seed, reader in seeds:
            for index, value in enumerate(mutations(seed)):
                with self.subTest(kind=seed['type'], mutation=index):
                    reader(parsed(value))

    def test_additional_wire_validators_are_total(self):
        seeds = [({'type': portal_wire.MESSAGE, 'data': data}, portal_wire.read)
                 for data in (request(), frame(), {'kind': 'state', 'enabled': False})]
        seeds += [(desktop_context_wire.message({}, {}, 1), desktop_context_wire.read),
                  ({'type': 'beam_menu_get', 'data': {'owner_id': protocol.id_text(A),
                    'request_id': '00000000-0000-4000-8000-000000000001', 'set_id': None}}, beam_wire.read)]
        for seed, reader in seeds:
            self.assertIsNotNone(reader(seed))
            for index, value in enumerate(mutations(seed)):
                with self.subTest(kind=seed['type'], mutation=index):
                    reader(parsed(value))

    def test_every_beam_wire_kind_has_a_valid_seed_and_mutated_fields(self):
        vectors = json.loads((Path(__file__).parents[2] / 'tools/beam_wire_vectors.json').read_text())
        covered = set()
        for case in vectors['cases']:
            if not case['valid']:
                continue
            seed = case['message']
            covered.add(seed['type'])
            self.assertIsNotNone(beam_wire.read(seed, direction=case['direction']))
            for index, candidate in enumerate(mutations(seed)):
                with self.subTest(kind=seed['type'], mutation=index):
                    result = beam_wire.read(parsed(candidate), direction=case['direction'])
                    if result is not None:
                        self.assertEqual(beam_wire.parse(protocol.dumps_message(result),
                                                        direction=case['direction']), result)
        self.assertEqual(covered, beam_wire.TYPES)

    def test_headless_control_and_exact_mode_mutations_are_domain_errors(self):
        seed = headless_offer()
        accepted = dict(seed, type='headless_accept')
        state = headless_media.state_message(seed, 1, safe=True, reason='approved')
        feedback = {key: seed[key] for key in headless_media.COMMON - {'type'}}
        feedback.update(type='headless_feedback', serial=1, received=1, lost=0, delay_ms=0, keyframe=False)
        for value in (seed, accepted, state, feedback):
            self.assertEqual(headless_media.validate(value), value)
            for index, candidate in enumerate(mutations(value)):
                with self.subTest(kind=value['type'], mutation=index):
                    try:
                        headless_media.validate(parsed(candidate))
                    except ValueError:
                        pass

    def test_seeded_raw_decoders_and_image_headers(self):
        rng = random.Random(SEED)
        corpus = [b'', b'{}', b'[]', b'null', b'\xff', b'{"type":NaN}',
                  b'{"beamy":1,"beamy":1}', b'[' * 20000 + b']' * 20000,
                  b'{"x":' + b'[' * 980 + b'0' + b']' * 980 + b'}',
                  b'{"type":"clipboard","data":{"text":"\\ud800"}}']
        corpus.extend(rng.randbytes(rng.randrange(4097)) for _ in range(2000))
        for index, raw in enumerate(corpus):
            with self.subTest(case=index):
                pairing.decode(raw)
                protocol.png_fits(raw)
                beam_wire.parse(raw)
                for codec in ('jpeg', 'webp'):
                    portal_wire.frame_dimensions(raw, codec)
                for decoder, errors in ((protocol.parse_message, (protocol.ProtocolError,)),
                                        (protocol.split_preamble, (protocol.ProtocolError,)),
                                        (drop_helper_protocol.decode, (ValueError,))):
                    try:
                        decoder(raw)
                    except errors:
                        pass

    def test_generated_image_header_mutations_cannot_escape_canvas_bounds(self):
        rng = random.Random(SEED)
        for width in (0, 1, 100, protocol.PNG_MAX_SIDE, protocol.PNG_MAX_SIDE + 1, 2**32 - 1):
            for height in (0, 1, 100, protocol.PNG_MAX_SIDE, 2**32 - 1):
                accepted = protocol.png_fits(pngs.png(width, height))
                self.assertEqual(accepted, 1 <= width <= protocol.PNG_MAX_SIDE
                    and 1 <= height <= protocol.PNG_MAX_SIDE and width * height <= protocol.PNG_MAX_PIXELS)
        seeds = [pngs.png(), pngs.png(1, 1, pngs.ztxt(1024)), pngs.png(1, 1, pngs.iccp(1024))]
        for seed in seeds:
            for _ in range(500):
                raw = bytearray(seed)
                raw[rng.randrange(len(raw))] ^= rng.randrange(1, 256)
                protocol.png_fits(bytes(raw))

    def test_serialised_boundaries_reject_deep_ignored_fields_without_recursing(self):
        nested = 0
        for _ in range(20000):
            nested = [nested]
        for reader, message in ((clipboard.valid_message, {'type': clipboard.MESSAGE,
                                 'data': {'kind': 'offer', 'id': ID, 'extra': nested}}),
                                (protocol.read_file, {'type': 'file',
                                 'data': {'kind': 'offer', 'id': ID, 'extra': nested}})):
            with self.subTest(reader=reader.__name__):
                self.assertFalse(bool(reader(message)))

    def test_serialised_boundaries_keep_shallow_unknown_fields_but_bound_nesting(self):
        for depth, accepted in ((0, True), (62, True), (63, False)):
            nested = 0
            for _ in range(depth):
                nested = [nested]
            for reader, kind in ((clipboard.valid_message, clipboard.MESSAGE),
                                 (protocol.read_file, 'file')):
                message = {'type': kind, 'data': {'kind': 'offer', 'id': ID, 'extra': nested}}
                with self.subTest(depth=depth, reader=reader.__name__):
                    self.assertEqual(bool(reader(message)), accepted)

    def test_oversized_integer_in_ignored_field_marks_the_whole_message_malformed(self):
        message = protocol.parse_message(b'{"type":"ping","data":{},"extra":' + b'9' * 33 + b'}')
        self.assertTrue(message.malformed)
        self.assertIsNone(protocol.read_ping(message))

    def test_repeated_byte_order_marks_have_linear_copy_cost(self):
        copied = []

        class ObservedBytes(bytes):
            def __getitem__(self, key):
                result = super().__getitem__(key)
                if isinstance(key, slice):
                    copied.append(len(result))
                    return ObservedBytes(result)
                return result

        raw = ObservedBytes(b'\xef\xbb\xbf' * 1024 + b'{"type":"ping","data":{}}')
        message = protocol.parse_message(raw)
        self.assertTrue(message.malformed)
        self.assertIsNone(protocol.read_ping(message))
        self.assertLessEqual(sum(copied), len(raw) * 2)

    def test_file_admission_drops_nested_fields_without_starting_a_worker(self):
        nested = 0
        for _ in range(20000):
            nested = [nested]
        transfers = file_transfer.FileTransfers(lambda *a: True, lambda: {})
        try:
            transfers.receive(A, {'type': 'file', 'data': {'kind': 'offer', 'id': ID, 'extra': nested}})
            self.assertIsNone(transfers._worker)
        finally:
            transfers.close()

    def test_manifest_mutations_are_either_valid_bounded_trees_or_value_errors(self):
        manifest = [{'path': 'folder', 'kind': 'dir'},
                    {'path': 'folder/file.txt', 'kind': 'file', 'size': 4,
                     'sha256': hashlib.sha256(b'test').hexdigest()}]
        for index, candidate in enumerate(mutations(manifest)):
            with self.subTest(mutation=index):
                try:
                    total = file_transfer.validate_manifest(candidate)
                except ValueError:
                    continue
                self.assertGreaterEqual(total, 0)
                self.assertLessEqual(total, file_transfer.MAX_TOTAL_BYTES)


class ClipboardProperties(unittest.TestCase):
    def test_offer_field_mutations_cannot_crash_or_allocate_claimed_payload(self):
        offer = {'type': clipboard.MESSAGE, 'data': {'kind': 'offer', 'id': ID,
                 'formats': [{'mime': 'text/plain', 'size': 4,
                              'sha256': hashlib.sha256(b'test').hexdigest()}]}}
        for index, candidate in enumerate(mutations(offer)):
            with self.subTest(mutation=index):
                applied = []
                channel = clipboard.ClipboardChannel(lambda *a: True, lambda *a: applied.append(a))
                channel.receive('peer', parsed(candidate))
                self.assertFalse(applied)
                self.assertLessEqual(len(channel._in), 1)
                self.assertTrue(all(not state['data'] for state in channel._in.values()))

    def test_shuffled_duplicate_and_corrupted_chunks_never_apply_wrong_bytes(self):
        raw = b'FUZZ clipboard bytes'
        digest = hashlib.sha256(raw).hexdigest()
        offer = {'kind': 'offer', 'id': ID, 'formats': [{'mime': 'text/plain', 'size': len(raw), 'sha256': digest}]}
        chunks = [{'kind': 'chunk', 'id': ID, 'offset': n,
                   'bytes': base64.b64encode(raw[n:n + 4]).decode()} for n in range(0, len(raw), 4)]
        rng = random.Random(SEED)
        applied_count = 0
        for turn in range(200):
            applied = []
            clock = [0.]
            channel = clipboard.ClipboardChannel(lambda *a: True,
                lambda peer, bundle, token: applied.append(bundle) or True, clock=lambda: clock[0])
            sequence = [offer, *chunks, {'kind': 'finish', 'id': ID}]
            if turn:
                sequence += rng.choices(sequence, k=5)
                rng.shuffle(sequence)
            for data in sequence:
                channel.receive('peer', {'type': clipboard.MESSAGE, 'data': data})
            for bundle in applied:
                self.assertEqual(bundle['representations'], {'text/plain': raw})
            applied_count += len(applied)
            clock[0] = clipboard.TIMEOUT + 1
            channel.status()
            self.assertFalse(channel._in)
        self.assertGreater(applied_count, 0)

    def test_mutated_acknowledgements_cannot_complete_an_unsent_payload(self):
        seed = {'type': clipboard.MESSAGE, 'data': {'kind': 'ack', 'id': ID, 'offset': 0}}
        for index, candidate in enumerate(mutations(seed)):
            with self.subTest(mutation=index):
                clock = [0.]
                channel = clipboard.ClipboardChannel(lambda *a: True, lambda *a: True, clock=lambda: clock[0])
                channel.send('peer', {'representations': {'text/plain': b'x' * (clipboard.CHUNK_BYTES + 1)}},
                             [clipboard.CAPABILITY])
                state = channel._out['peer']
                state['id'] = ID
                channel.receive('peer', parsed(candidate))
                self.assertFalse(state.get('success', False))
                clock[0] = clipboard.TIMEOUT + 1
                channel.status()
                self.assertTrue(state['done'].is_set())
                self.assertFalse(channel.wait('peer') if 'peer' in channel._out else state.get('success', False))


class PairingProperties(unittest.TestCase):
    def test_discovery_beacon_field_mutations_and_flood_keep_a_bounded_cache(self):
        clock = [0.]
        discovery = pairing.Discovery(clock=lambda: clock[0])
        service = pairing.PairingService('Synthetic', A, 'linux', lambda: 24820, list, lambda *a: None,
                                         clock=lambda: clock[0])
        seed = {'type': 'beacon', 'name': 'Synthetic', 'port': 24820, 'pair_port': 24821,
                'pair': ID, 'pairing': 3, 'id': protocol.id_text(B), 'platform': 'linux',
                'pair_modes': ['cpace_v3', 'sas_v2'], 'nearby': ID}
        for reader in (discovery._beacon_entry, service._beacon_entry):
            self.assertIsNotNone(reader(seed, ('192.0.2.1', 24821)))
            for index, candidate in enumerate(mutations(seed)):
                if not isinstance(candidate, dict):
                    continue
                with self.subTest(reader=reader.__qualname__, mutation=index):
                    reader(candidate, ('192.0.2.1', 24821))
        for n in range(1000):
            clock[0] += .01
            address = (f'192.0.{n // 250}.{1 + n % 250}', 24821)
            entry = discovery._beacon_entry(seed, address)
            discovery._remember(address, entry)
            self.assertLessEqual(len(discovery._seen), pairing.MAX_SEEN_HOSTS)
        clock[0] += pairing.BEACON_STALE_SECONDS + 1
        self.assertEqual(discovery.pcs(), [])

    def test_host_rejects_mutated_start_without_crashing_or_saving(self):
        host = pairing.PairingHost(name='Synthetic host')
        code = host.begin()
        seed = pairing.PairingClient(host.pair_id, code, 'Synthetic client').start()
        for index, candidate in enumerate(mutations(seed)):
            if not isinstance(candidate, dict) or candidate == seed:
                continue
            with self.subTest(mutation=index):
                other = pairing.PairingHost(name='Synthetic host')
                other.begin()
                other.pair_id = host.pair_id
                other.code = code
                other.handle(candidate, '192.0.2.1')
                self.assertIsNone(other.paired)

    def test_nearby_message_mutations_fail_closed(self):
        from core.tests.test_easy_pair import windows
        a, b, _ = windows()
        seed = b.messages()[0]
        for index, candidate in enumerate(mutations(seed)):
            if not isinstance(candidate, dict):
                continue
            with self.subTest(mutation=index):
                receiver = copy.copy(a)
                receiver.receive(candidate, '192.0.2.2')
                self.assertFalse(receiver.ready)


class TransportProperties(unittest.TestCase):
    def test_foreign_audio_datagrams_cannot_starve_the_authenticated_endpoint(self):
        clock = [0.]
        lock = threading.RLock()
        args = (bytes(range(32)), b's' * 16, A, B)
        tx = audio_wire.AudioChannel(*args, True, ('192.0.2.1', 24823), lock, lambda: clock[0])
        rx = audio_wire.AudioChannel(*args, False, ('192.0.2.1', 24823), lock, lambda: clock[0])
        packet = tx.seal(0, 0, 0, b'opus')
        for _ in range(500):
            with self.assertRaises(ValueError):
                rx.open(packet, ('192.0.2.2', 24823))
        self.assertEqual(rx.open(packet, ('192.0.2.1', 24823))[3], b'opus')

    def test_ciphertext_mutations_do_not_advance_authenticated_counter(self):
        rng = random.Random(SEED)
        tx, rx = link_pair()
        expected = {'type': 'ping', 'data': {}}
        original = tx.seal(expected)[4:]
        corpus = [original[:n] for n in range(len(original))]
        for _ in range(300):
            packet = bytearray(original)
            index = rng.randrange(len(packet))
            packet[index] ^= rng.randrange(1, 256)
            corpus.append(bytes(packet))
        for packet in corpus:
            with self.assertRaises(protocol.ProtocolError):
                rx.open(packet)
            self.assertEqual(rx._recv_counter, 0)
        self.assertEqual(rx.open(original), expected)
        with self.assertRaises(protocol.ProtocolError):
            rx.open(original)

    def test_audio_mutations_reordering_and_replay_preserve_authenticated_window(self):
        clock = [0.]
        lock = threading.RLock()
        args = (bytes(range(32)), b's' * 16, A, B)
        tx = audio_wire.AudioChannel(*args, True, ('192.0.2.1', 24823), lock, lambda: clock[0])
        rx = audio_wire.AudioChannel(*args, False, ('192.0.2.1', 24823), lock, lambda: clock[0])
        packets = []
        for n in range(140):
            clock[0] += .01
            packets.append(tx.seal(n, n * 480, n, b'opus'))
        rng = random.Random(SEED)
        for n in range(400):
            clock[0] += .01
            damaged = bytearray(packets[rng.randrange(len(packets))])
            if n % 2:
                damaged = damaged[:rng.randrange(len(damaged))]
            else:
                damaged[rng.randrange(len(damaged))] ^= 1
            with self.assertRaises(ValueError):
                rx.open(bytes(damaged), ('192.0.2.1', 24823))
            self.assertEqual((rx._highest, rx._seen), (-1, 0))
        for n in (139, 138, 12):
            clock[0] += .01
            self.assertEqual(rx.open(packets[n], ('192.0.2.1', 24823))[0], n)
        for n in (139, 138, 12, 11, 0):
            clock[0] += .01
            with self.assertRaises(ValueError):
                rx.open(packets[n], ('192.0.2.1', 24823))


class GroupProperties(unittest.TestCase):
    def test_group_envelope_mutations_cannot_install_a_peer(self):
        net = Network()
        a, b = net.node(1), net.node(2)
        net.pair(a, b)
        before = copy.deepcopy(b.peers)
        for kind in ('identity', 'setup', 'intro', 'exchange', 'remove', 'ack', 'sync', 'ready', 'restore'):
            seed = {'type': 'group_' + kind, 'data': {'phase': 'proof', 'body': {}, 'signature': ''}}
            for index, candidate in enumerate(mutations(seed)):
                with self.subTest(kind=kind, mutation=index):
                    b.service.handle(a.id, candidate)
                    self.assertEqual(b.peers, before)
        net.drain()

    def test_group_transcripts_bound_depth_and_size(self):
        rng = random.Random(SEED)
        for _ in range(300):
            value = rng.choice(VALUES)
            for _ in range(rng.randrange(40)):
                value = {'nested': value} if rng.randrange(2) else [value]
            try:
                encoded = group_crypto.encode(value)
            except ValueError:
                continue
            self.assertLessEqual(len(encoded), group_crypto.MAX_MESSAGE_BYTES)
            self.assertEqual(group_crypto.encode(copy.deepcopy(value)), encoded)


if __name__ == '__main__':
    unittest.main()
