"""Seller side of a protected round (D0026): pairwise masking without dropout recovery.

Each round a seller makes a fresh X25519 key, sends the public half (protected_key.v1),
gets every cohort member's key back in one protected_peers.v1, and submits its clipped,
quantized delta plus four metric slots with one ChaCha20 mask per peer added in Z_2^32.
The masks of a pair cancel in the sum, so the coordinator learns the sum of all sellers
and nothing about one of them, as long as it relays the keys honestly (semi-honest
centre; key substitution, N-1 collusion and model inference are out of scope, D0026).
That needs MIN_COHORT (three) sellers (D0029): one has no peer, so its vector is plain and
the release minus the base is its delta; with two, each learns the other's from the mean.
protected_peers.v1 refuses fewer than three keys, so a seller never masks for such a round.

Standard primitives only (cryptography): X25519 -> HKDF-SHA256 -> ChaCha20 keystream.
The pair key is unique to (round, model, pair), so the zero ChaCha20 nonce is never reused.
The quantization helpers here are the ones the coordinator decodes with.
"""
from __future__ import annotations

import hashlib
import math
from typing import Mapping

import numpy as np
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from commerce.packages.contracts import ids
from commerce.packages.contracts.errors import ContractError
from commerce.packages.contracts.types import Payload
from commerce.packages.contracts.validate import load_schemas, validate_payload

FRAC_BITS = 20
METRIC_CLIP = 64
METRIC_FRAC_BITS = 10
METRIC_SLOTS = 4  # loss sum, loss count, grad norm sum, grad norm count
MIN_COHORT = 3  # D0029: with fewer, the release or the partner's own delta gives a seller's update
METRIC_MIN = 3  # D0032: a metric mean needs this many sellers behind it, as a round does (D0029)
RESEND_TRIES = 3  # D0035: a missing store is asked again this many times, T apart, then left out
_RING = 2 ** 32
_HALF = 2 ** 31

_SCHEMAS = None


def check_contract(contract: str, payload) -> None:
    global _SCHEMAS
    if _SCHEMAS is None:
        _SCHEMAS = load_schemas()
    verdict = validate_payload(_SCHEMAS[contract], contract, payload)
    if not verdict.ok:
        raise ContractError(verdict.code, verdict.field_path)


# --- quantization, shared with the coordinator --------------------------------

def clip_for(local_steps: int, learning_rate: float) -> float:
    """D0026: AdamW moves a weight about lr per step, so 2 x steps x lr bounds the delta with room."""
    return 2.0 * local_steps * learning_rate


def check_no_wrap(sellers: int, clip: float) -> None:
    """The signed sum of every seller's values must stay inside int32.

    The bound is on the quantized value, rint(clip x 2^bits), which can round up past clip x 2^bits.
    """
    if (sellers * int(np.rint(clip * 2 ** FRAC_BITS)) > _HALF - 1
            or sellers * int(np.rint(METRIC_CLIP * 2 ** METRIC_FRAC_BITS)) > _HALF - 1):
        raise ContractError("SCHEMA_INVALID", "/clip")


def check_public_key(public_key: str) -> None:
    """Refuse a key no pair secret can come from (a low-order point such as all zeros).

    Without this an honest seller's submit would fail on the exchange instead of the round
    refusing the key when it arrives.
    """
    try:
        X25519PrivateKey.generate().exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(public_key)))
    except ValueError:
        raise ContractError("SCHEMA_INVALID", "/public_key") from None


def element_count(manifest: Payload) -> int:
    return sum(math.prod(spec["shape"]) for spec in manifest["tensors"])


def flatten(manifest: Payload, delta: Mapping[str, np.ndarray]) -> np.ndarray:
    """The delta in manifest order as one float64 vector; refuses a wrong tensor set or a non-finite value."""
    expected = {spec["name"]: tuple(spec["shape"]) for spec in manifest["tensors"]}
    if set(delta) != set(expected):
        raise ContractError("TENSOR_SET_MISMATCH", "/tensors")
    parts = []
    for spec in manifest["tensors"]:
        array = np.asarray(delta[spec["name"]], dtype=np.float64)
        if array.shape != expected[spec["name"]]:
            raise ContractError("TENSOR_SET_MISMATCH", "/tensors")
        parts.append(array.reshape(-1))
    vector = np.concatenate(parts)
    if not np.isfinite(vector).all():
        raise ContractError("SCHEMA_INVALID", "/tensors")
    return vector


def _to_ring(values: np.ndarray, bound: float, bits: int) -> np.ndarray:
    fixed = np.rint(np.clip(values, -bound, bound) * 2 ** bits).astype(np.int64)
    return (fixed % _RING).astype(np.uint32)


def _metric(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ContractError("SCHEMA_INVALID", "/metrics")
    return float(value)


def encode(vector: np.ndarray, metrics: Mapping, clip: float) -> np.ndarray:
    """Plain (unmasked) ring vector: clipped delta at 20 bits, then the metric slots at 10 bits."""
    loss, grad = _metric(metrics.get("loss_mean")), _metric(metrics.get("grad_norm_mean"))
    slots = np.array([loss or 0.0, loss is not None, grad or 0.0, grad is not None], dtype=np.float64)
    return np.concatenate([_to_ring(vector, clip, FRAC_BITS), _to_ring(slots, METRIC_CLIP, METRIC_FRAC_BITS)])


def decode_sum(total: np.ndarray, sellers: int, count: int) -> tuple[np.ndarray, dict]:
    """(mean delta as float32, metric means over the sellers that had one) from the summed ring vector.

    A metric mean over fewer than METRIC_MIN sellers stays None: over one seller it is that
    seller's own value and over two each learns the other's, which the centre must not read
    (interfaces.md §7, D0032). The counts stay.
    """
    signed = total.astype(np.int64)
    signed[signed >= _HALF] -= _RING
    mean = (signed[:count].astype(np.float64) / 2 ** FRAC_BITS / sellers).astype(np.float32)
    loss_sum, loss_n, grad_sum, grad_n = signed[count:count + METRIC_SLOTS].astype(np.float64) / 2 ** METRIC_FRAC_BITS
    loss_n, grad_n = int(round(loss_n)), int(round(grad_n))
    metrics = {"loss_mean": loss_sum / loss_n if loss_n >= METRIC_MIN else None,
               "grad_norm_mean": grad_sum / grad_n if grad_n >= METRIC_MIN else None,
               "loss_count": loss_n, "grad_norm_count": grad_n}
    return mean, metrics


def peers_hash(peers: Payload) -> str:
    return hashlib.sha256(ids.canonical_json(peers)).hexdigest()


# --- masking -------------------------------------------------------------------

def _pair_stream(private: X25519PrivateKey, peer_key: str, round_id: str, model_version: str,
                 a: str, b: str, length: int) -> np.ndarray:
    shared = private.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(peer_key)))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=round_id.encode("utf-8"),
               info=ids.canonical_json(["protected_mask.v1", model_version, a, b])).derive(shared)
    stream = Cipher(algorithms.ChaCha20(key, bytes(16)), mode=None).encryptor().update(bytes(4 * length))
    return np.frombuffer(stream, dtype="<u4").astype(np.uint32)


class MaskingSession:
    """One seller in one protected round. The private key exists only until the mask is made."""

    def __init__(self, seller_id: str, round_id: str, private_key: bytes | None = None):
        """`private_key` resumes the same key after an app restart (D0034, rounds.RoundKeyFile)."""
        self.seller_id, self.round_id = seller_id, round_id
        self._private: X25519PrivateKey | None = (X25519PrivateKey.from_private_bytes(private_key) if private_key
                                                  else X25519PrivateKey.generate())
        self.public_key = self._private.public_key().public_bytes_raw().hex()
        self._sent: tuple[str, Payload, bytes] | None = None

    def __repr__(self) -> str:
        return "MaskingSession(%s, %s)" % (self.seller_id, self.round_id)

    def private_key_bytes(self) -> bytes:
        """The raw private key, for rounds.RoundKeyFile only; gone once the mask is made."""
        if self._private is None:
            raise ContractError("ILLEGAL_STATE_TRANSITION")
        return self._private.private_bytes_raw()

    def key_message(self) -> Payload:
        return {"schema_version": "protected_key.v1", "round_id": self.round_id, "seller_id": self.seller_id,
                "key_agreement": "x25519", "public_key": self.public_key}

    def submit(self, peers: Payload, manifest: Payload, delta: Mapping[str, np.ndarray],
               metrics: Mapping) -> tuple[Payload, bytes]:
        """(protected_submission.v1, masked bytes). A retry with the same peers returns the same bytes."""
        check_contract("protected_peers.v1", peers)
        digest = peers_hash(peers)
        if self._sent is not None:
            if self._sent[0] != digest:
                raise ContractError("ILLEGAL_STATE_TRANSITION", "/peers_hash")  # one key, one mask
            return dict(self._sent[1]), self._sent[2]
        if self._private is None:
            raise ContractError("ILLEGAL_STATE_TRANSITION")
        if peers["round_id"] != self.round_id:
            raise ContractError("NOT_FOUND", "/round_id")
        own = {k["seller_id"]: k["public_key"] for k in peers["keys"]}
        if own.get(self.seller_id) != self.public_key:
            raise ContractError("FORBIDDEN", "/keys")  # not in the cohort, or our key was replaced
        if (peers["manifest_hash"] != manifest["manifest_hash"]
                or peers["architecture_version"] != manifest["architecture_version"]
                or manifest["manifest_hash"] != ids.manifest_hash(manifest)):
            raise ContractError("MANIFEST_MISMATCH", "/manifest_hash")
        vector = flatten(manifest, delta)
        if vector.size != peers["element_count"]:
            raise ContractError("TENSOR_SET_MISMATCH", "/element_count")
        check_no_wrap(len(peers["keys"]), peers["clip"])
        masked = encode(vector, metrics, peers["clip"])
        for peer, key in own.items():
            if peer == self.seller_id:
                continue
            a, b = sorted((self.seller_id, peer))
            try:
                stream = _pair_stream(self._private, key, self.round_id, peers["model_version"], a, b, masked.size)
            except ValueError:
                raise ContractError("SCHEMA_INVALID", "/keys") from None  # a low-order peer key
            masked = masked + stream if self.seller_id == a else masked - stream  # uint32 wraps mod 2^32
        self._private = None  # the secret is gone once the mask is made (G4)
        payload = masked.astype("<u4").tobytes()
        envelope = {"schema_version": "protected_submission.v1", "transport_mode": "protected",
                    "round_id": self.round_id, "seller_id": self.seller_id, "peers_hash": digest,
                    "payload_sha256": hashlib.sha256(payload).hexdigest(), "payload_nbytes": len(payload)}
        check_contract("protected_submission.v1", envelope)
        self._sent = (digest, envelope, payload)
        return dict(envelope), payload
