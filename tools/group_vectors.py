"""Regenerate public, deliberately fixed interoperability inputs for group clients."""

import base64
import json
from pathlib import Path

from nacl.bindings import crypto_scalarmult_base
from core import group_crypto as crypto, protocol


def b64(raw):
    return base64.b64encode(raw).decode("ascii")


def descriptor(n, platform, port):
    return dict(id=protocol.id_text(bytes([n]) * 16), name="Device %s" % n,
                platform=platform, port=port, key=crypto.public_key(bytes([n]) * 32))


def vectors():
    owner, target, member = descriptor(1, "macos", 24820), descriptor(2, "windows", 24820), descriptor(3, "ios", 0)
    setup = dict(id="10" * 16, group="20" * 16, name="Desk", owner=owner, member=member, issued=1000, expires=1060)
    grant = dict(v=1, id="30" * 16, group=setup["group"], issuer=owner, member=member, target=target,
                 member_host="", target_host="192.168.7.2", generation=1, forward=True, reverse=False,
                 issued=1000, expires=1060)
    secret_n, secret_b = bytes([5]) * 32, bytes([6]) * 32
    start = dict(grant=crypto.digest(grant), share=b64(crypto_scalarmult_base(secret_n)), nonce=b64(bytes([7]) * 32))
    transcript = dict(grant=grant, start=start,
                      answer=dict(share=b64(crypto_scalarmult_base(secret_b)), nonce=b64(bytes([8]) * 32)))
    token, n_key, b_key = crypto.derive(secret_n, transcript["answer"]["share"], transcript)
    identity = {"from": member, "to": owner["id"], "challenge": b64(bytes([9]) * 32), "nonce": b64(bytes([10]) * 32)}
    return {"notice": "Public deterministic test inputs; these are never device credentials.",
        "seeds": {"owner": b64(bytes([1]) * 32), "target": b64(bytes([2]) * 32), "member": b64(bytes([3]) * 32)},
        "encoding": {"body": {"a": True, "b": 256, "c": ["x", False]},
                     "hex": crypto.encode({"a": True, "b": 256, "c": ["x", False]}).hex()},
        "identity": identity, "identity_signature": crypto.sign(bytes([3]) * 32, "identity", identity),
        "setup": setup, "setup_signature": crypto.sign(bytes([1]) * 32, "setup", setup),
        "setup_accepted_signature": crypto.sign(bytes([3]) * 32, "setup-accepted", setup),
        "grant": grant, "grant_signature": crypto.sign(bytes([1]) * 32, "grant", grant),
        "start": start, "start_signature": crypto.sign(bytes([3]) * 32, "start", start),
        "transcript": transcript, "transcript_digest": crypto.digest(transcript),
        "answer_signature": crypto.sign(bytes([2]) * 32, "answer", transcript),
        "confirm_signature": crypto.sign(bytes([3]) * 32, "confirm", transcript),
        "stored_signature": crypto.sign(bytes([2]) * 32, "stored", transcript),
        "member_ephemeral": b64(secret_n), "target_ephemeral": b64(secret_b),
        "token": token, "initiator_key": b64(n_key), "responder_key": b64(b_key),
        "initiator_tag": crypto.confirm(n_key, "initiator", transcript),
        "responder_tag": crypto.confirm(b_key, "responder", transcript)}


if __name__ == "__main__":
    path = Path(__file__).resolve().parents[1] / "core" / "tests" / "group_vectors.json"
    path.write_text(json.dumps(vectors(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("Wrote deterministic group interoperability fixture")
