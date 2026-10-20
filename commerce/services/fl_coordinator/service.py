"""Coordinator state over the round core: one variant, one registry, at most one open round.

HTTP-free, so tests and the demo runner drive it directly. Opening a round is an
operator action: commerce.deploy.fl_demo opens a fixed number (D0025), or
scheduler.AutoCohort opens one with the sellers that are present (D0029). The cohort is
fixed when the round opens and never changes during it (D0017).

Presence (D0029): every `/rounds/current` call records the seller and the time in memory
only. It never reaches the ledger, a file or a log, so a restart forgets it.

FL_MODE picks the round: synthetic_plaintext runs SyntheticRound (npz deltas, D0025);
protected runs ProtectedRound (pairwise masking, D0026): keys, then one peers message,
then masked vectors that are summed only when the whole cohort has sent one. A
coordinator never accepts the other mode's messages.

Restart rule (interfaces.md §6): a round that was open when the coordinator stopped
is recorded as discarded on the next start, and its round_id is never reused. The
ledger in ROUND_STATE_DIR holds round metadata only: no delta, no metric, no secret.
"""
from __future__ import annotations

import functools
import json
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

from commerce.packages.contracts import ids
from commerce.packages.contracts.errors import ContractError
from commerce.packages.contracts.types import Payload
from commerce.packages.fl_client.secure_mask import clip_for
from commerce.services.fl_coordinator.protected_round import ProtectedRound
from commerce.services.fl_coordinator.round_core import (
    SAFE_ID, ModelRegistry, SyntheticRound, atomic_write, check_contract, tensors_digest,
)

MODES = ("protected", "synthetic_plaintext")
_RUNNING = ("open", "keys", "masked")  # SyntheticRound is open; ProtectedRound collects keys, then masks


def _running(rnd) -> bool:
    return rnd is not None and rnd.state in _RUNNING


def _locked(method):
    """One caller at a time: HTTP handlers and an in-process operator share one Coordinator."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


@dataclass(frozen=True)
class RoundSettings:
    """Training fields of round_config.v1 plus the deadline. Defaults are model.md §6 starting values."""
    local_steps: int = 40
    max_local_epochs: int = 6
    n_neg: int = 200
    batch_size: int = 64
    learning_rate: float = 0.001
    seed: int = 0
    deadline_seconds: int = 600  # cover the whole cohort when one PC trains sellers in turn
    resend_seconds: int | None = None  # D0035 T for protected rounds; None: the deadline alone discards

    def __post_init__(self):
        if self.resend_seconds is not None and not (type(self.resend_seconds) is int and self.resend_seconds > 0):
            raise ValueError("resend_seconds must be a positive whole number of seconds")


class RoundLedger:
    """`<root>/<round_id>.json` per round: state, base model, deadline, cohort size, seed, result model,
    and `reopen` on a round opened again right after a failed send (D0035).

    One ledger directory is one run, and `seed` is the round seed that run uses."""

    STATES = ("open", "aggregated", "discarded")

    def __init__(self, root: Path | str):
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)
        self.seed: int | None = None
        for path in self._root.glob("*.json"):
            entry = json.loads(path.read_bytes())
            if entry["state"] == "open":  # the coordinator stopped while this round was running
                self._write(dict(entry, state="discarded", reason="coordinator_restart"))
            if entry.get("seed") is not None:
                self.seed = entry["seed"]

    def get(self, round_id: str) -> Payload | None:
        path = self._root / (round_id + ".json")
        return json.loads(path.read_bytes()) if SAFE_ID.fullmatch(round_id) and path.exists() else None

    def record(self, round_id: str, **fields) -> None:
        entry = dict(self.get(round_id) or {"round_id": round_id}, **fields)
        if entry["state"] not in self.STATES:
            raise ValueError("unknown round state")
        self._write(entry)
        if entry.get("seed") is not None:
            self.seed = entry["seed"]

    def summed(self, base_tensors_sha256: str) -> bool:
        """Whether a protected round of this run already published a sum on a base with these weights."""
        for path in self._root.glob("*.json"):
            entry = json.loads(path.read_bytes())
            if entry["state"] == "aggregated" and entry.get("base_tensors_sha256") == base_tensors_sha256:
                return True
        return False

    def reopened(self, base_tensors_sha256: str) -> bool:
        """Whether this run already opened a round again right away on a base with these weights (D0035)."""
        for path in self._root.glob("*.json"):
            entry = json.loads(path.read_bytes())
            if entry.get("reopen") and entry.get("base_tensors_sha256") == base_tensors_sha256:
                return True
        return False

    def recover(self, round_id: str, result_model_version: str) -> None:
        """A round taken for discarded at restart whose release had already gone out: aggregated."""
        entry = self.get(round_id)
        if entry is not None and entry["state"] == "discarded" and entry.get("reason") == "coordinator_restart":
            entry = dict(entry, state="aggregated", result_model_version=result_model_version)
            del entry["reason"]
            self._write(entry)

    def _write(self, entry: Payload) -> None:
        atomic_write(self._root / (entry["round_id"] + ".json"), ids.canonical_json(entry))


class Coordinator:
    def __init__(self, registry: ModelRegistry, ledger: RoundLedger, *, mode: str = "protected",
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        if mode not in MODES:
            raise ValueError("Unknown FL mode")
        self.registry, self.ledger, self.mode, self._now = registry, ledger, mode, now
        self._round: SyntheticRound | ProtectedRound | None = None
        self._declared: dict[str, Payload] = {}
        self._seen: dict[str, datetime] = {}  # D0029 presence, memory only
        self._digests: dict[str, str] = {}  # model_version -> tensors_digest; a release never changes
        self.closed_at: datetime | None = None  # when the last round stopped running
        self._lock = threading.RLock()
        # A stop between publishing a release and writing "aggregated" left the round open, and the
        # ledger took it for discarded. The release is out, so that round's sum counts (D0026).
        for version in registry.versions():
            provenance = registry.provenance(version)
            if provenance.get("source") == "fl_round" and SAFE_ID.fullmatch(str(provenance.get("round_id", ""))):
                ledger.recover(provenance["round_id"], version)

    # --- operator side ---------------------------------------------------------

    @_locked
    def open_round(self, cohort: Sequence[str], settings: RoundSettings = RoundSettings(), *,
                   round_id: str | None = None, reopen: bool = False) -> Payload:
        self._sync()
        if _running(self._round):
            raise ContractError("ILLEGAL_STATE_TRANSITION")
        latest = self.registry.latest()
        if latest is None:
            raise ContractError("NOT_FOUND", "/model_version")
        round_id = round_id or "round-%s-%s" % (self._now().strftime("%Y%m%d%H%M%S"), secrets.token_hex(3))
        if not SAFE_ID.fullmatch(round_id):
            raise ContractError("SCHEMA_INVALID", "/round_id")
        if self.ledger.get(round_id) is not None:
            raise ContractError("ILLEGAL_STATE_TRANSITION", "/round_id")  # never reuse a round_id
        if self.ledger.seed is not None and settings.seed != self.ledger.seed:
            # B picks validation customers from the seed (model.md §6): a new seed needs a new run,
            # a new ROUND_STATE_DIR and a new REGISTRY_DIR started from a base the old run never trained.
            raise ContractError("ILLEGAL_STATE_TRANSITION", "/seed")
        base_tensors = None
        if self.mode == "protected":
            base_tensors = self.base_digest(latest["model_version"])
        if base_tensors is not None and self.ledger.summed(base_tensors):
            # D0026: one protected sum per base. Two sums on the same base whose cohorts differ by
            # one seller give that seller's delta by difference. Matched by the weights themselves,
            # not by name or file bytes, so the same base imported again under another version or
            # tensor order counts; a discarded round
            # published nothing, so its base stays open.
            raise ContractError("ILLEGAL_STATE_TRANSITION", "/model_version")
        manifest = self.registry.manifest(latest["model_version"])
        deadline = self._now() + timedelta(seconds=settings.deadline_seconds)
        config = {
            "schema_version": "round_config.v1", "round_id": round_id,
            "model_version": latest["model_version"], "manifest_hash": manifest["manifest_hash"],
            "architecture_version": manifest["architecture_version"], "min_clients": len(cohort),
            "deadline": deadline.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "local_steps": settings.local_steps, "max_local_epochs": settings.max_local_epochs,
            "n_neg": settings.n_neg, "batch_size": settings.batch_size,
            "learning_rate": settings.learning_rate, "seed": settings.seed,
        }
        if self.mode == "protected":
            # D0026: the clip follows the training settings and travels in the peers message.
            self._round = ProtectedRound(self.registry, config, cohort,
                                         clip_for(settings.local_steps, settings.learning_rate), now=self._now,
                                         resend_seconds=settings.resend_seconds)
        else:
            self._round = SyntheticRound(self.registry, config, cohort, now=self._now)
        self._declared = {}
        base = {"base_tensors_sha256": base_tensors} if self.mode == "protected" else {}
        if reopen:  # written before any key, so a restart in the middle still sees it (!99 review F1)
            base["reopen"] = True
        self.ledger.record(round_id, state="open", model_version=config["model_version"],
                           deadline=config["deadline"], cohort_size=len(cohort), seed=settings.seed, **base)
        return dict(config)

    @_locked
    def present(self, within_seconds: float) -> tuple[str, ...]:
        """Sellers that asked for a round in the last `within_seconds`, sorted (D0029)."""
        now = self._now()
        return tuple(sorted(s for s, t in self._seen.items() if (now - t).total_seconds() <= within_seconds))

    @_locked
    def present_since(self, since: datetime) -> tuple[str, ...]:
        """Sellers that asked for a round at or after `since`, sorted (D0034 window cohort)."""
        return tuple(sorted(s for s, t in self._seen.items() if t >= since))

    @_locked
    def running(self) -> bool:
        self._sync()
        return _running(self._round)

    @_locked
    def resends(self) -> int:
        """Resend requests made so far in the running protected round's stage (D0035), 0 to 3."""
        self._sync()
        rnd = self._round
        return rnd.resends() if isinstance(rnd, ProtectedRound) and _running(rnd) else 0

    @_locked
    def last_failure(self) -> tuple[str, tuple[str, ...]] | None:
        """(round_id, members that sent) of the last round if it was discarded with some missing."""
        self._sync()
        rnd = self._round
        if (not isinstance(rnd, ProtectedRound) or rnd.state != "discarded" or rnd.responded is None
                or len(rnd.responded) == len(rnd.cohort)):
            return None
        return rnd.round_id, rnd.responded

    def now(self) -> datetime:
        return self._now()

    @_locked
    def base_digest(self, model_version: str) -> str:
        """tensors_digest of a release, kept per version: AutoCohort asks every few seconds."""
        if model_version not in self._digests:
            self._digests[model_version] = tensors_digest(self.registry.tensors(model_version))
        return self._digests[model_version]

    @_locked
    def base_summed(self) -> bool:
        """Whether the latest base already gave a protected sum in this run (D0026)."""
        latest = self.registry.latest()
        return (self.mode == "protected" and latest is not None
                and self.ledger.summed(self.base_digest(latest["model_version"])))

    @_locked
    def round_state(self, round_id: str) -> str | None:
        """The ledger state of a round after applying its deadline; None for an unknown round."""
        self._sync()
        entry = self.ledger.get(round_id)
        return entry["state"] if entry is not None else None

    # --- seller side -----------------------------------------------------------

    @_locked
    def current_config(self, seller_id: str) -> Payload | None:
        """The open round's config for a cohort member, else None (no active round for this seller)."""
        self._seen[seller_id] = self._now()
        self._sync()
        if not _running(self._round) or seller_id not in self._round.cohort:
            return None
        return dict(self._round.config)

    @_locked
    def register_key(self, seller_id: str, round_id: str, message: Payload) -> Payload | None:
        """Protected rounds: a member's protected_key.v1. Returns protected_peers.v1 once every key is in."""
        rnd = self._protected(round_id)
        try:
            return rnd.register_key(seller_id, message)
        finally:
            self._sync()

    @_locked
    def peers(self, seller_id: str, round_id: str) -> Payload | None:
        """Protected rounds: the one peers message for a cohort member, or None while keys are missing."""
        rnd = self._protected(round_id)
        if seller_id not in rnd.cohort:
            raise ContractError("FORBIDDEN")
        try:
            peers = rnd.peers()
        finally:
            self._sync()
        if rnd.state == "discarded":
            raise ContractError("ROUND_DISCARDED")
        return peers

    @_locked
    def declare(self, seller_id: str, round_id: str, submission: Payload) -> None:
        """First step of a submission: the envelope, checked before the bytes arrive.

        synthetic_plaintext takes round_submission.v1 (npz); protected takes protected_submission.v1
        (masked vector). A message for the other mode is refused before anything else is read.
        """
        rnd = self._find(round_id)
        if seller_id not in rnd.cohort:
            raise ContractError("FORBIDDEN")
        if not isinstance(submission, dict) or submission.get("transport_mode") != self.mode:
            raise ContractError("FORBIDDEN", "/transport_mode")
        if self.mode == "protected":
            check_contract("protected_submission.v1", submission)
            if submission["seller_id"] != seller_id:
                raise ContractError("FORBIDDEN", "/seller_id")
            if submission["round_id"] != round_id:
                raise ContractError("NOT_FOUND", "/round_id")
            self._declared[seller_id] = dict(submission)
            return
        check_contract("round_submission.v1", submission)
        if submission["delta_manifest"]["seller_id"] != seller_id:
            raise ContractError("FORBIDDEN", "/delta_manifest/seller_id")
        if submission["delta_manifest"]["round_id"] != round_id:
            raise ContractError("NOT_FOUND", "/delta_manifest/round_id")
        self._declared[seller_id] = dict(submission)

    @_locked
    def upload(self, seller_id: str, round_id: str, payload: bytes) -> Payload:
        """Second step: the bytes for the declared envelope. Returns round_submit_ack.v1."""
        rnd = self._find(round_id)
        submission = self._declared.get(seller_id)
        if submission is None:
            raise ContractError("ILLEGAL_STATE_TRANSITION")
        try:
            return rnd.submit(seller_id, submission, payload)
        finally:
            self._sync()

    @_locked
    def result(self, seller_id: str, round_id: str) -> Payload:
        rnd = self._find(round_id)
        try:
            return rnd.result(seller_id)
        finally:
            self._sync()

    # --- internals -------------------------------------------------------------

    def _protected(self, round_id: str) -> ProtectedRound:
        if self.mode != "protected":
            raise ContractError("FORBIDDEN", "/transport_mode")  # no key exchange in plaintext rounds
        return self._find(round_id)

    def _find(self, round_id: str) -> SyntheticRound | ProtectedRound:
        self._sync()
        if self._round is not None and self._round.round_id == round_id:
            return self._round
        entry = self.ledger.get(round_id)
        if entry is not None and entry["state"] == "discarded":
            raise ContractError("ROUND_DISCARDED")
        raise ContractError("NOT_FOUND")

    def _sync(self) -> None:
        """Mirror a closed round into the ledger and drop the declared envelopes."""
        rnd = self._round
        if rnd is None:
            return
        rnd.expire()
        if _running(rnd):
            return
        entry = self.ledger.get(rnd.round_id)
        if entry is not None and entry["state"] == "open":
            fields = {"state": rnd.state, "cohort_size": len(rnd.cohort)}  # D0035 may have left some out
            if rnd.release is not None:
                fields["result_model_version"] = rnd.release["model_version"]
            self.ledger.record(rnd.round_id, **fields)
            self._declared = {}
            self.closed_at = self._now()
