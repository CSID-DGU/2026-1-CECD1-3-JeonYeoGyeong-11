"""Seller FL client lifecycle: one round loop for synthetic_plaintext (D0025) and protected (D0026).

Both modes start only with a coordinator URL, a seller token and a synthetic input
attestation (D0025). For protected rounds the attestation is a temporary limit: protected
FL on real data is the last G4 step and stays off until the checks before it are done
(C card, G4 completion order). install_only (a seller outside every cohort, such as a new
seller) needs no attestation: it only installs released models and never submits. The loop polls the coordinator: it installs a newer release
first, then joins an open round of this seller's cohort after checking that the pinned
snapshot is the attested synthetic input. A failed check submits nothing. Every B call
goes through the injected seller jobs executor. Default config: disabled, protected.

close_snapshot (D0029, default off): at closing (stop) the client pins the snapshot it will
train on, writing only its local_data_ref to `state_dir/closing.json`. At opening (start)
it has data to send, and only then does it ask for a round, which is how the coordinator
sees it present. It trains on the pinned snapshot and drops the file once its round gave
a sum. A discarded round keeps the file for the next round. Without a file it never asks.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

from commerce.packages.contracts.errors import FeatureNotImplemented, JobBusyError
from commerce.packages.contracts.ports import RecommenderRuntime, SellerJobExecutor
from commerce.packages.contracts.types import ModelVariant
from commerce.packages.fl_client import attestation, rounds
from commerce.packages.fl_client.transport import CoordinatorTransport

# Failures that pass on their own: a busy job thread or the network. A round that failed this
# way before its upload started is tried again; any other failure would only repeat the training.
TRANSIENT = (JobBusyError, httpx.HTTPError, OSError)
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FLClientConfig:
    enabled: bool = False
    mode: str = "protected"
    model_variant: ModelVariant = "text_relation"
    coordinator_url: str | None = None
    token: str | None = None
    synthetic_attestation: Path | None = None
    install_only: bool = False  # receive releases, never join a round
    poll_seconds: float = 2.0
    close_snapshot: bool = False  # D0029: pin at closing, send at opening
    state_dir: Path | None = None  # where closing.json lives; needed with close_snapshot

    def __post_init__(self):
        if self.mode not in ("protected", "synthetic_plaintext"):
            raise ValueError("Unknown FL mode")
        if self.model_variant not in ("text_only", "text_relation"):
            raise ValueError("Unknown model variant")
        if self.poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        if self.close_snapshot and self.state_dir is None:
            raise ValueError("close_snapshot needs a state_dir")

    def __repr__(self):  # never print the token
        return "FLClientConfig(enabled=%r, mode=%r, model_variant=%r, install_only=%r, close_snapshot=%r)" % (
            self.enabled, self.mode, self.model_variant, self.install_only, self.close_snapshot)


class FLClient:
    def __init__(self, runtime: RecommenderRuntime, jobs: SellerJobExecutor, config: FLClientConfig):
        self.runtime = runtime
        self.jobs = jobs
        self.config = config
        self.installed: str | None = None  # model_version this client last installed
        self.joined: set[str] = set()  # round_ids sent or given up (not after a transient early failure)
        self.last_outcome: str | None = None  # short, non-sensitive status for logs and tests
        self._task: asyncio.Task | None = None
        self._http: httpx.Client | None = None
        self._transport: CoordinatorTransport | None = None
        self._attestation: attestation.Attestation | None = None
        self.pending: str | None = None  # close_snapshot: the pinned local_data_ref still to send
        self._sent: str | None = None  # close_snapshot: the round the pending snapshot went to

    async def start(self) -> None:
        if not self.config.enabled:
            return
        cfg = self.config
        if not (cfg.coordinator_url and cfg.token and (cfg.install_only or cfg.synthetic_attestation)):
            # OQ17/D0025: rounds run only on attested synthetic input. Protected rounds on real
            # data wait for the rest of G4, so the same attestation is required there for now.
            raise FeatureNotImplemented("C: FL needs a coordinator, a token and a synthetic input attestation")
        if not cfg.install_only:
            self._attestation = attestation.load_attestation(cfg.synthetic_attestation)
            if self._attestation.seller_id != self.runtime.seller_id:
                raise ValueError("the synthetic attestation is for another seller")
        if cfg.close_snapshot and not cfg.install_only:
            self.pending = self._load_closing()
        self._http = httpx.Client(base_url=cfg.coordinator_url, timeout=30.0)
        self._transport = CoordinatorTransport(self._http, cfg.token)
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        try:
            if self._task is not None:
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._task
        finally:
            self._task = None
            if self.config.close_snapshot and not self.config.install_only:
                try:
                    await asyncio.to_thread(self.close_day)
                except Exception as exc:  # closing must not fail the shutdown; nothing is pinned then
                    self.last_outcome = "error:close:%s" % type(exc).__name__
            if self._http is not None:
                self._http.close()
                self._http = None

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except Exception as exc:  # any failure, B's included: noted, and the next poll goes on
                self.last_outcome = "error:%s" % type(exc).__name__
                _log.warning("FL client poll failed: %s", type(exc).__name__)  # the type only, no payload
            await asyncio.sleep(self.config.poll_seconds)

    def tick(self) -> None:
        """One poll: install a newer release, then join this seller's open round once."""
        transport, variant = self._transport, self.config.model_variant
        latest = transport.latest()
        if latest is not None and latest["model_version"] != self.installed:
            rounds.install_latest(self.runtime, self.jobs, transport, variant)
            self.installed = latest["model_version"]
            self.last_outcome = "installed:%s" % self.installed
        if self.config.install_only:
            return  # never trains, never submits
        if self.config.close_snapshot:
            self._settle()
            if self.pending is None or self._sent is not None:
                return  # nothing to send, or waiting for the round it went to: not present
        config = transport.current_round()
        if config is None or config["round_id"] in self.joined:
            return
        round_id = config["round_id"]
        self.joined.add(round_id)  # one submission per round, never a second
        submitting = []
        try:
            if self.config.mode == "protected":
                # its key goes out before training: once it is sent, never join the same round twice
                ack = rounds.participate_protected(self.runtime, self.jobs, transport, variant, config=config,
                                                   check_input=self._check_input,
                                                   before_key=lambda: submitting.append(True),
                                                   poll_seconds=self.config.poll_seconds,
                                                   local_data_ref=self.pending)
            else:
                ack = rounds.participate(self.runtime, self.jobs, transport, variant, config=config,
                                         check_input=self._check_input, local_data_ref=self.pending,
                                         before_submit=lambda: submitting.append(True))
        except attestation.SyntheticInputRefused:
            self.last_outcome = "refused:not_attested_synthetic_input"
            _log.warning("FL client declined round: input differs from its attestation")  # no IDs, no digest
            return
        except TRANSIENT:
            if not submitting:  # nothing reached the coordinator: try this round again on the next poll
                self.joined.discard(round_id)
            raise
        self.last_outcome = "round:%s" % (ack["disposition"] if ack else "none")
        if self.config.close_snapshot and ack is not None:
            self._sent = config["round_id"]
            self._settle(ack)

    # --- close_snapshot (D0029) --------------------------------------------------

    def close_day(self) -> str:
        """Closing: pin the snapshot to send at the next opening. Only its reference is written."""
        ref = self.jobs.submit(self.runtime.get_local_data_ref).result()
        path = self._closing_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps({"local_data_ref": ref,
                                    "saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}),
                        encoding="utf-8")
        os.replace(temp, path)
        self.pending, self._sent = ref, None
        return ref

    def _closing_path(self) -> Path:
        return Path(self.config.state_dir) / "closing.json"

    def _load_closing(self) -> str | None:
        path = self._closing_path()
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        ref = data.get("local_data_ref") if isinstance(data, dict) else None
        if not isinstance(ref, str) or not ref:
            raise ValueError("closing.json holds no local_data_ref")
        return ref

    def _settle(self, ack: dict | None = None) -> None:
        """After a submission: a sum drops the pinned snapshot, a discarded round keeps it."""
        if self._sent is None:
            return
        if ack is None:
            try:
                ack = self._transport.result(self._sent)
            except CoordinatorRefused as exc:
                if exc.code not in ("NOT_FOUND", "ROUND_DISCARDED"):
                    raise
                ack = {"disposition": "round_discarded"}  # e.g. a coordinator restart forgot the round
        if ack["disposition"] == "aggregated_on_time":
            self._closing_path().unlink(missing_ok=True)
            self.pending, self._sent = None, None
        elif ack["disposition"] == "round_discarded":
            self._sent = None  # send the same snapshot to the next round

    def _check_input(self, local_data_ref: str) -> None:
        attestation.check_snapshot(self.runtime, local_data_ref, self._attestation)


def create_client(runtime: RecommenderRuntime, jobs: SellerJobExecutor, config: FLClientConfig) -> FLClient:
    return FLClient(runtime, jobs, config)
