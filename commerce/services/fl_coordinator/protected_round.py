"""Coordinator side of a protected round (D0026): pairwise masking without dropout recovery.

States: keys -> masked -> aggregated | discarded. The cohort (three or more, D0029) is fixed
when the round opens. Every member sends one X25519 public key; once all keys are in, one
protected_peers.v1 is published and never changes.

D0035, with `resend_seconds` T: each stage (keys, then masked vectors from the peers on) waits
T and then asks the members that have not sent again, three times T apart (`resends()`); the
members ask, so the request is the round still being open to them. After 4T a member still
without its key is left out and the peers go out with the others, three or more, so no key
is made again; that is the only change to the cohort. After 4T at the mask stage the round
is discarded, since the missing member's pair masks would not cancel. Without T only the
deadline ends a stage. The deadline bounds the whole round either way.

Masked vectors are summed only when every member has submitted against that peers message; a partial sum is never computed,
because without dropout recovery it would be meaningless, and it is never published,
because a subset sum must not leak (G4). Past the deadline the round is discarded and the
last model stays. Only the mean delta and the metric sums leave this object.

A discarded round keeps `responded`, the members that finished the step the round had
reached (key, or masked vector once the peers were out), so the scheduler can open a new
round with them (D0035). The masked vectors are gone either way.

HTTP-free like SyntheticRound; service.Coordinator runs it when FL_MODE=protected and the
HTTP routes are in main.py (architecture.md §3).
"""
from __future__ import annotations

import copy
import hashlib
import math
import time
from datetime import datetime, timezone
from typing import Callable, Sequence

import numpy as np

from commerce.packages.contracts import ids
from commerce.packages.contracts.errors import ContractError
from commerce.packages.contracts.types import Payload
from commerce.packages.fl_client.secure_mask import (
    FRAC_BITS, METRIC_CLIP, METRIC_FRAC_BITS, METRIC_SLOTS, MIN_COHORT, RESEND_TRIES, check_contract, check_no_wrap,
    check_public_key, clip_for, decode_sum, element_count, peers_hash,
)
from commerce.services.fl_coordinator.npz_payload import MAX_PAYLOAD_BYTES, PayloadTooLarge, encode_npz
from commerce.services.fl_coordinator.round_core import SAFE_ID, ModelRegistry, _parse_deadline


class _Slot:
    def __init__(self, digest: str, arrival_t_s: float, masked: np.ndarray | None):
        self.digest, self.arrival_t_s, self.masked = digest, arrival_t_s, masked


class ProtectedRound:
    def __init__(self, registry: ModelRegistry, config: Payload, cohort: Sequence[str], clip: float, *,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 monotonic: Callable[[], float] | None = None, resend_seconds: int | None = None):
        check_contract("round_config.v1", config)
        if resend_seconds is not None and not (type(resend_seconds) is int and resend_seconds > 0):
            raise ValueError("resend_seconds must be a positive whole number of seconds")
        latest = registry.latest()
        if latest is None or config["model_version"] != latest["model_version"]:
            raise ContractError("MANIFEST_MISMATCH", "/model_version")
        manifest = registry.manifest(config["model_version"])
        if (config["manifest_hash"] != manifest["manifest_hash"]
                or config["architecture_version"] != manifest["architecture_version"]):
            raise ContractError("MANIFEST_MISMATCH", "/manifest_hash")
        if not SAFE_ID.fullmatch(config["round_id"]):
            raise ContractError("SCHEMA_INVALID", "/round_id")
        cohort = tuple(sorted(cohort))
        if (len(set(cohort)) != len(cohort) or not all(SAFE_ID.fullmatch(seller) for seller in cohort)
                or len(cohort) < max(config["min_clients"], MIN_COHORT)):
            raise ContractError("SCHEMA_INVALID", "/min_clients")
        # D0026: clip = 2 x local_steps x learning_rate of this round's config. local_steps 0
        # (no cap) has no bound, so no protected round runs on it.
        if not (clip > 0 and math.isclose(clip, clip_for(config["local_steps"], config["learning_rate"]),
                                          rel_tol=1e-9)):
            raise ContractError("SCHEMA_INVALID", "/clip")
        check_no_wrap(len(cohort), clip)
        self._registry, self.config, self.cohort, self.clip = registry, dict(config), cohort, float(clip)
        self._manifest = manifest
        self.element_count = element_count(manifest)
        self._nbytes = 4 * (self.element_count + METRIC_SLOTS)
        if self._nbytes > MAX_PAYLOAD_BYTES:
            raise ContractError("SCHEMA_INVALID", "/element_count")
        self._deadline = _parse_deadline(config["deadline"])
        self._now = now
        self._resend = resend_seconds
        self._stage_started = now()  # when the current stage (keys, then masked vectors) began
        self._monotonic = monotonic or time.monotonic
        self._started = self._monotonic()
        self._keys: dict[str, str] = {}
        self._peers: Payload | None = None
        self._slots: dict[str, _Slot] = {}
        self.state = "keys"
        self.release: Payload | None = None
        self.metrics: dict | None = None
        self.responded: tuple[str, ...] | None = None  # set only when the deadline discards the round

    @property
    def round_id(self) -> str:
        return self.config["round_id"]

    # --- keys ----------------------------------------------------------------

    def register_key(self, seller_id: str, message: Payload) -> Payload | None:
        """Record a member's public key. Returns protected_peers.v1 once every key is in."""
        self.expire()
        if seller_id not in self.cohort:
            raise ContractError("FORBIDDEN")
        check_contract("protected_key.v1", message)
        check_public_key(message["public_key"])
        if message["seller_id"] != seller_id:
            raise ContractError("FORBIDDEN", "/seller_id")
        if message["round_id"] != self.round_id:
            raise ContractError("NOT_FOUND", "/round_id")
        if self.state == "discarded":
            raise ContractError("ROUND_DISCARDED")
        if self.state != "keys":
            # The key list is published once (interfaces.md §7). After that, even after the sum,
            # a retry of the same key gets the same peers back and any other key is refused, so
            # a round never goes back to collecting keys.
            published = {k["seller_id"]: k["public_key"] for k in self._peers["keys"]}
            if published[seller_id] != message["public_key"]:
                raise ContractError("DUPLICATE_ROUND_SUBMIT", "/public_key")
            return self.peers()
        known = self._keys.get(seller_id)
        if known is not None:
            if known != message["public_key"]:
                raise ContractError("DUPLICATE_ROUND_SUBMIT", "/public_key")
            return self.peers()
        if message["public_key"] in self._keys.values():
            raise ContractError("DUPLICATE_ROUND_SUBMIT", "/public_key")
        self._keys[seller_id] = message["public_key"]
        if len(self._keys) == len(self.cohort):
            self._publish_peers()
        return self.peers()

    def _publish_peers(self) -> None:
        self._peers = {
            "schema_version": "protected_peers.v1", "round_id": self.round_id,
            "model_version": self.config["model_version"], "manifest_hash": self.config["manifest_hash"],
            "architecture_version": self.config["architecture_version"], "element_count": self.element_count,
            "clip": self.clip, "frac_bits": FRAC_BITS, "metric_clip": METRIC_CLIP,
            "metric_frac_bits": METRIC_FRAC_BITS,
            "keys": [{"seller_id": s, "public_key": self._keys[s]} for s in self.cohort],
        }
        check_contract("protected_peers.v1", self._peers)
        self._peers_hash = peers_hash(self._peers)
        self.state = "masked"
        self._stage_started = self._now()

    def peers(self) -> Payload | None:
        """The one peers message of this round, or None while keys are missing."""
        self.expire()
        if self._peers is None or self.state == "discarded":
            return None
        return copy.deepcopy(self._peers)

    # --- masked vectors ------------------------------------------------------

    def submit(self, seller_id: str, envelope: Payload, payload: bytes) -> Payload:
        self.expire()
        if seller_id not in self.cohort:
            raise ContractError("FORBIDDEN")
        check_contract("protected_submission.v1", envelope)
        if not isinstance(payload, (bytes, bytearray)):
            raise ContractError("SCHEMA_INVALID")
        payload = bytes(payload)
        digest = hashlib.sha256(ids.canonical_json(envelope) + b"\0" + payload).hexdigest()
        slot = self._slots.get(seller_id)
        if slot is not None:
            if slot.digest == digest:
                return self.result(seller_id)
            raise ContractError("DUPLICATE_ROUND_SUBMIT")
        if self.state == "discarded":
            raise ContractError("ROUND_DISCARDED")
        if self.state != "masked":
            raise ContractError("ILLEGAL_STATE_TRANSITION")  # peers not published yet
        masked = self._validate(seller_id, envelope, payload)
        self._slots[seller_id] = _Slot(digest, self._monotonic() - self._started, masked)
        if len(self._slots) == len(self.cohort):
            try:
                self._aggregate()
            except BaseException:
                self._discard()
                raise
        return self.result(seller_id)

    def result(self, seller_id: str) -> Payload:
        self.expire()
        slot = self._slots.get(seller_id)
        if slot is None:
            raise ContractError("NOT_FOUND")
        if self.state == "aggregated":
            disposition, staleness, aggregated_in = "aggregated_on_time", 0, self.round_id
        elif self.state == "discarded":
            disposition, staleness, aggregated_in = "round_discarded", None, None
        else:
            disposition, staleness, aggregated_in = "accepted_on_time", None, None
        return {
            "schema_version": "round_submit_ack.v1", "round_id": self.round_id, "seller_id": seller_id,
            "disposition": disposition, "arrival_t_s": slot.arrival_t_s,
            "staleness_rounds": staleness, "aggregated_in_round_id": aggregated_in,
        }

    def resends(self) -> int:
        """How many times the members still missing in this stage were asked again (D0035), 0 to 3."""
        if self._resend is None or self.state not in ("keys", "masked"):
            return 0
        waited = (self._now() - self._stage_started).total_seconds()
        return min(RESEND_TRIES, int(waited // self._resend))

    def expire(self) -> None:
        if self.state not in ("keys", "masked"):
            return
        now = self._now()
        if now > self._deadline:
            self.responded = tuple(sorted(self._slots if self.state == "masked" else self._keys))
            self._discard()
            return
        if self._resend is None or (now - self._stage_started).total_seconds() < (1 + RESEND_TRIES) * self._resend:
            return
        if self.state == "keys" and len(self._keys) >= MIN_COHORT:
            # D0035: no mask exists yet, so the members with a key go on alone and keep their keys
            self.cohort = tuple(sorted(self._keys))
            self._publish_peers()
            return
        self.responded = tuple(sorted(self._slots if self.state == "masked" else self._keys))
        self._discard()

    def _validate(self, seller_id: str, envelope: Payload, payload: bytes) -> np.ndarray:
        if envelope["seller_id"] != seller_id:
            raise ContractError("FORBIDDEN", "/seller_id")
        if envelope["round_id"] != self.round_id:
            raise ContractError("NOT_FOUND", "/round_id")
        if envelope["peers_hash"] != self._peers_hash:
            raise ContractError("MANIFEST_MISMATCH", "/peers_hash")
        if len(payload) > MAX_PAYLOAD_BYTES:
            raise PayloadTooLarge("payload exceeds the transfer limit")
        if len(payload) != envelope["payload_nbytes"] or len(payload) != self._nbytes:
            raise ContractError("SCHEMA_INVALID", "/payload_nbytes")
        if hashlib.sha256(payload).hexdigest() != envelope["payload_sha256"]:
            raise ContractError("SCHEMA_INVALID", "/payload_sha256")
        return np.frombuffer(payload, dtype="<u4").astype(np.uint32)

    def _discard(self) -> None:
        self.state = "discarded"
        self._keys = {}
        for slot in self._slots.values():
            slot.masked = None

    def _aggregate(self) -> None:
        total = np.zeros(self.element_count + METRIC_SLOTS, dtype=np.uint32)
        for seller in self.cohort:
            total = total + self._slots[seller].masked  # uint32 wraps: the sum is taken mod 2^32
        mean, metrics = decode_sum(total, len(self.cohort), self.element_count)
        base = self._registry.tensors(self.config["model_version"])
        new, offset = {}, 0
        for spec in self._manifest["tensors"]:
            size = int(np.prod(spec["shape"]))
            part = mean[offset:offset + size].reshape(spec["shape"])
            new[spec["name"]] = (base[spec["name"]].astype(np.float64) + part).astype(np.float32)
            offset += size
        if not all(np.isfinite(array).all() for array in new.values()):
            self._discard()
            return
        weights_sha = hashlib.sha256(encode_npz(new)).hexdigest()
        version = "model-" + hashlib.sha256(
            ids.canonical_json([self.config["model_version"], self.round_id, weights_sha])).hexdigest()[:16]
        self.release = self._registry.register(version, self._manifest, new, provenance={
            "source": "fl_round", "mode": "protected", "round_id": self.round_id,
            "base_model_version": self.config["model_version"], "cohort_size": len(self.cohort)})
        self.metrics = metrics  # only once the release is in: a failed register leaves no metrics
        self.state = "aggregated"
        self._keys = {}
        for slot in self._slots.values():
            slot.masked = None
