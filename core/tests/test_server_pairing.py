import unittest

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from core import pairing


class ServerPairingTests(unittest.TestCase):
    def key(self):
        return ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            Encoding.X962, PublicFormat.UncompressedPoint)

    def exchange(self):
        saved = []
        host = pairing.PairingHost(name='Fixture server', identity=bytes(range(1, 17)),
            version=4, platform='linux', port=24830, store=lambda entry, _: saved.append(entry))
        code = host.begin()
        key = self.key()
        client = pairing.PairingClient(host.pair_id, code, 'Fixture phone', bytes(range(17, 33)),
            version=4, platform='ios', port=0, server_key=key)
        return host, client, saved, key

    def test_authority_key_is_saved_only_after_confirmed_v4_transcript(self):
        host, client, saved, key = self.exchange()
        answer = host.handle(client.start(), '127.0.0.1', 'tcp')
        self.assertEqual(saved, [])
        confirm = client.accept(answer)
        client.finish(host.handle(confirm, '127.0.0.1', 'tcp'))
        self.assertEqual(saved[0]['server_key'], pairing._b64(key))
        self.assertFalse(saved[0]['allow_drive'])

    def test_substituted_authority_key_breaks_cpace_confirmation(self):
        host, client, saved, _ = self.exchange()
        start = client.start()
        start['server_key'] = pairing._b64(self.key())
        with self.assertRaises(pairing.PairingError):
            client.accept(host.handle(start, '127.0.0.1', 'tcp'))
        self.assertEqual(saved, [])

    def test_legacy_pairing_cannot_enrol_on_server(self):
        host, _, saved, _ = self.exchange()
        client = pairing.PairingClient(host.pair_id, host.code, 'Old phone', bytes(range(17, 33)),
            version=3, platform='ios', port=0)
        self.assertFalse(host.handle(client.start(), '127.0.0.1', 'tcp')['ok'])
        self.assertEqual(saved, [])

    def test_desktop_or_missing_key_cannot_use_server_profile(self):
        with self.assertRaises((ValueError, pairing.PairingError)):
            pairing.PairingClient('fixture', '123456', 'Desktop', bytes(range(17, 33)),
                version=4, platform='linux', port=24820, server_key=self.key())
        with self.assertRaises((ValueError, pairing.PairingError)):
            pairing.PairingClient('fixture', '123456', 'Phone', bytes(range(17, 33)),
                version=4, platform='ios', port=0)
