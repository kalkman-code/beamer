import base64
import hashlib
import hmac
import json
from pathlib import Path
import unittest

from nacl.bindings import crypto_scalarmult_base
from nacl.signing import VerifyKey

from core import group_crypto as crypto, protocol


def b64(data):
    return base64.b64encode(data).decode("ascii")


class EncodingTests(unittest.TestCase):
    def test_literal_typed_length_prefixed_vector(self):
        expected = (
            b"m\x00\x00\x00'"
            b"s\x00\x00\x00\x01ab\x00\x00\x00\x01\x01"
            b"s\x00\x00\x00\x01zl\x00\x00\x00\x10"
            b"u\x00\x00\x00\x01\x00s\x00\x00\x00\x05caf\xc3\xa9"
        )
        self.assertEqual(crypto.encode({"z": [0, "café"], "a": True}), expected)
        self.assertEqual(crypto.encode({"a": True, "z": [0, "café"]}), expected)
        self.assertEqual(crypto.digest({"z": [0, "café"], "a": True}), hashlib.sha256(expected).hexdigest())

    def test_types_cannot_collide(self):
        values = (True, False, 1, 0, "1", "", [], {})
        self.assertEqual(len({crypto.encode(value) for value in values}), len(values))
        self.assertEqual(crypto.encode(256), b"u\x00\x00\x00\x02\x01\x00")

    def test_only_wire_types_and_unsigned_64_bit_integers(self):
        for value in (None, 1.0, float("nan"), -1, 2**64, b"x", (1,), {1: "x"}, "\ud800"):
            with self.subTest(value=repr(value)), self.assertRaises(ValueError):
                crypto.encode(value)

    def test_size_and_depth_are_bounded_before_signing(self):
        self.assertEqual(len(crypto.encode("a" * (16384 - 5))), 16384)
        for value in ("a" * 16380, [0] * 4000, {"long": "a" * 16380}):
            with self.subTest(kind=type(value)), self.assertRaises(ValueError):
                crypto.encode(value)
        value = 0
        for _ in range(25):
            value = [value]
        with self.assertRaises(ValueError):
            crypto.encode(value)
        value = []
        value.append(value)
        with self.assertRaises(ValueError):
            crypto.encode(value)


class SignatureTests(unittest.TestCase):
    seed = bytes(range(32))

    def test_real_signature_has_domain_and_canonical_public_key(self):
        key = crypto.public_key(self.seed)
        self.assertEqual(base64.b64decode(key).hex(), "03a107bff3ce10be1d70dd18e74bc09967e4d6309ba50d5f1ddc8664125531b8")
        body = {"to": "peer", "v": 1}
        signature = crypto.sign(self.seed, "grant", body)
        VerifyKey(base64.b64decode(key)).verify(
            b"beamer-group-v1/grant\x00" + crypto.encode(body), base64.b64decode(signature))
        self.assertTrue(crypto.verify(key, "grant", body, signature))
        self.assertFalse(crypto.verify(key, "receipt", body, signature))
        self.assertFalse(crypto.verify(key, "grant", {**body, "v": 2}, signature))
        self.assertFalse(crypto.verify(crypto.public_key(b"z" * 32), "grant", body, signature))

    def test_invalid_base64_lengths_and_pad_bits_are_rejected(self):
        key = crypto.public_key(self.seed)
        signature = crypto.sign(self.seed, "grant", {})
        for bad in (None, 1, "", key.rstrip("="), key + "\n", b64(bytes(31)), b64(bytes(33)), "!" * 44):
            with self.subTest(key=bad):
                self.assertFalse(crypto.verify(bad, "grant", {}, signature))
        for bad in (None, "", signature.rstrip("="), signature + "\n", b64(bytes(63)), b64(bytes(65))):
            with self.subTest(signature=bad):
                self.assertFalse(crypto.verify(key, "grant", {}, bad))
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        noncanonical = key[:-2] + alphabet[alphabet.index(key[-2]) + 1] + "="
        self.assertEqual(base64.b64decode(noncanonical), base64.b64decode(key))
        self.assertFalse(crypto.verify(noncanonical, "grant", {}, signature))

    def test_invalid_seeds_labels_and_bodies(self):
        for seed in (None, "a" * 32, b"a" * 31, b"a" * 33):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                crypto.public_key(seed)
            with self.assertRaises(ValueError):
                crypto.sign(seed, "grant", {})
        for label in (None, "", "é", "a\x00b", "x" * 65):
            with self.subTest(label=label), self.assertRaises(ValueError):
                crypto.sign(self.seed, label, {})
            self.assertFalse(crypto.verify(crypto.public_key(self.seed), label, {}, b64(bytes(64))))
        for body in ([], None, {"bad": 1.0}, {"large": "x" * 16384}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                crypto.sign(self.seed, "grant", body)
            self.assertFalse(crypto.verify(crypto.public_key(self.seed), "grant", body, b64(bytes(64))))


class ExchangeTests(unittest.TestCase):
    def test_frozen_phone_interoperability_fixture(self):
        vector = json.loads(Path(__file__).with_name("group_vectors.json").read_text())
        self.assertEqual(vector["encoding"]["hex"], crypto.encode(vector["encoding"]["body"]).hex())
        self.assertEqual(vector["transcript_digest"], crypto.digest(vector["transcript"]))
        token, initiator, responder = crypto.derive(base64.b64decode(vector["member_ephemeral"]),
            vector["transcript"]["answer"]["share"], vector["transcript"])
        self.assertEqual(vector["token"], token)
        self.assertEqual(vector["initiator_key"], b64(initiator))
        self.assertEqual(vector["responder_key"], b64(responder))
        self.assertEqual(vector["initiator_tag"], crypto.confirm(initiator, "initiator", vector["transcript"]))
        self.assertEqual(vector["responder_tag"], crypto.confirm(responder, "responder", vector["transcript"]))
        for label, body, signer, field in (("identity", "identity", "member", "identity_signature"),
                ("setup", "setup", "owner", "setup_signature"), ("grant", "grant", "owner", "grant_signature"),
                ("start", "start", "member", "start_signature"), ("answer", "transcript", "target", "answer_signature"),
                ("confirm", "transcript", "member", "confirm_signature"), ("stored", "transcript", "target", "stored_signature")):
            key = crypto.public_key(base64.b64decode(vector["seeds"][signer]))
            self.assertTrue(crypto.verify(key, label, vector[body], vector[field]))

    def test_ephemerals_are_fresh_and_both_sides_derive_same_separated_keys(self):
        a_secret, a_share, a_nonce = crypto.new_ephemeral()
        b_secret, b_share, b_nonce = crypto.new_ephemeral()
        self.assertEqual(len(a_secret), 32)
        self.assertEqual(base64.b64decode(a_share), crypto_scalarmult_base(a_secret))
        self.assertEqual(len(base64.b64decode(a_nonce)), 32)
        self.assertNotEqual(a_share, b_share)
        self.assertNotEqual(a_nonce, b_nonce)
        transcript = {"initiator": a_share, "responder": b_share, "a_nonce": a_nonce, "b_nonce": b_nonce}
        a_keys = crypto.derive(a_secret, b_share, transcript)
        self.assertEqual(a_keys, crypto.derive(b_secret, a_share, transcript))
        token, initiator, responder = a_keys
        self.assertTrue(protocol.is_paired_token(token))
        token_bytes = base64.urlsafe_b64decode(token + "=")
        self.assertEqual({len(token_bytes), len(initiator), len(responder)}, {32})
        self.assertEqual(len({token_bytes, initiator, responder}), 3)
        self.assertNotEqual(a_keys, crypto.derive(a_secret, b_share, {**transcript, "b_nonce": a_nonce}))

    def test_rfc7748_shared_secret_and_independent_hkdf(self):
        alice = bytes.fromhex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")
        bob_share = bytes.fromhex("de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f")
        shared = bytes.fromhex("4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742")
        salt = hashlib.sha256(b"m\x00\x00\x00\x00").digest()
        extracted = hmac.new(salt, shared, hashlib.sha256).digest()
        expected = tuple(hmac.new(extracted, b"beamer-group-v1/" + label + b"\x01", hashlib.sha256).digest()
                         for label in (b"token", b"initiator-confirm", b"responder-confirm"))
        token, initiator, responder = crypto.derive(alice, b64(bob_share), {})
        self.assertEqual((base64.urlsafe_b64decode(token + "="), initiator, responder), expected)

    def test_low_order_and_noncanonical_shares_and_bad_secrets(self):
        secret, share, _ = crypto.new_ephemeral()
        low_order = (bytes(32), b"\x01" + bytes(31), (2**255 - 20).to_bytes(32, "little"),
                     (2**255 - 19).to_bytes(32, "little"), (2**255 - 18).to_bytes(32, "little"))
        for point in low_order:
            with self.subTest(point=point.hex()), self.assertRaises(ValueError):
                crypto.derive(secret, b64(point), {})
        high_bit_alias = bytes([9]) + bytes(30) + b"\x80"
        with self.assertRaises(ValueError):
            crypto.derive(secret, b64(high_bit_alias), {})
        for malformed in (None, share.rstrip("="), share + "\n", b64(bytes(31)), b64(bytes(33)), "!" * 44):
            with self.subTest(share=malformed), self.assertRaises(ValueError):
                crypto.derive(secret, malformed, {})
        for bad in (None, "x" * 32, b"x" * 31, b"x" * 33):
            with self.subTest(secret=bad), self.assertRaises(ValueError):
                crypto.derive(bad, share, {})
        with self.assertRaises(ValueError):
            crypto.derive(secret, share, [])

    def test_confirmation_is_independent_hmac_bound_to_label_and_transcript(self):
        key = bytes(range(32))
        transcript = {"v": 1}
        wire = b"m\x00\x00\x00\x0cs\x00\x00\x00\x01vu\x00\x00\x00\x01\x01"
        expected = hmac.new(key, b"beamer-group-v1/initiator\x00" + hashlib.sha256(wire).digest(), hashlib.sha256).digest()
        proof = crypto.confirm(key, "initiator", transcript)
        self.assertEqual(proof, b64(expected))
        self.assertNotEqual(proof, crypto.confirm(key, "responder", transcript))
        self.assertNotEqual(proof, crypto.confirm(key, "initiator", {"v": 2}))
        self.assertNotEqual(proof, crypto.confirm(b"z" * 32, "initiator", transcript))
        for bad in (None, b"x" * 31, b"x" * 33):
            with self.assertRaises(ValueError):
                crypto.confirm(bad, "initiator", transcript)
        with self.assertRaises(ValueError):
            crypto.confirm(key, "a\x00b", transcript)
        with self.assertRaises(ValueError):
            crypto.confirm(key, "initiator", [])
