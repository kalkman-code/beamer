"""Fixed synthetic ephemeral handshake and video datagram vector."""

import hashlib
import hmac
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from nacl.bindings import crypto_aead_chacha20poly1305_ietf_decrypt
from nacl.exceptions import CryptoError

from core import protocol, video_wire as w
from core.tests.test_video_security import Clock, state


class VideoVectorTests(unittest.TestCase):
    def test_fixed_handshake_ciphertext_and_independent_key_domain(self):
        clock = Clock()
        token = protocol.id_text(bytes(range(32)))
        a = protocol.LinkSession(token, protocol.ROLE_INITIATOR, prefix=b'12345678', secret=b'c'*32)
        b = protocol.LinkSession(token, protocol.ROLE_RESPONDER, prefix=b'abcdefgh', secret=b'd'*32)
        b.accept_preamble(a.preamble())
        a.accept_preamble(b.preamble())
        b.open(a.seal({'type': 'hello'})[4:])
        a.open(b.seal({'type': 'welcome'})[4:])
        a.bind_media_peer(bytes.fromhex('22'*16), bytes.fromhex('33'*16))
        b.bind_media_peer(bytes.fromhex('33'*16), bytes.fromhex('22'*16))
        av = a.video_session(['video-v1'], ['video-v1'], clock=clock)
        bv = b.video_session(['video-v1'], ['video-v1'], clock=clock)
        with patch('core.video_wire.os.urandom', side_effect=[bytes.fromhex(s*16) for s in ('11', '44', '55')]):
            offer = av.offer('synthetic-display-1', 'small', 24830, approved=True, safe=True)
        vectors = json.loads((Path(__file__).parents[2] / 'docs/pipj2/vectors.json').read_text())
        self.assertEqual(offer, vectors[0])
        rx, accepted = bv.accept(offer, peer_host='127.0.0.1', port=24831)
        tx = av.finish(accepted, peer_host='127.0.0.1')
        tx.observe(state(offer))
        rx.observe(state(offer))
        packet = tx.seal_frame(0, 123, b'synthetic-IDR-SPS-PPS', keyframe=True)[0]
        expected = json.loads((Path(__file__).parents[2] / 'docs/pipj2/wire-vector.json').read_text())
        self.assertEqual(packet.hex(), expected['packet_hex'])
        context = json.dumps({k: offer[k] for k in offer if k not in ('type', 'port')},
                             sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')
        prk = hmac.new(protocol.LINK_SALT, a._send_key, hashlib.sha256).digest()
        info = b'beamer-video-v1\0' + context
        key = hmac.new(prk, info + b'\x01', hashlib.sha256).digest()
        self.assertEqual(crypto_aead_chacha20poly1305_ietf_decrypt(
            packet[w.HEADER.size:], packet[:w.HEADER.size], bytes(12), key), b'synthetic-IDR-SPS-PPS')
        for wrong_key in (a._send_key, a._recv_key,
                          hmac.new(prk, info.replace(b'video', b'audio') + b'\x01', hashlib.sha256).digest()):
            with self.assertRaises(CryptoError):
                crypto_aead_chacha20poly1305_ietf_decrypt(packet[w.HEADER.size:], packet[:w.HEADER.size], bytes(12), wrong_key)
        self.assertEqual(rx.open(packet, ('127.0.0.1', 24830)).payload, b'synthetic-IDR-SPS-PPS')


if __name__ == '__main__':
    unittest.main()
