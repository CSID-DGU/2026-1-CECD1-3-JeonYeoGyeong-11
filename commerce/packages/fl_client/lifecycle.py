"""Seller FL client lifecycle: one round loop for synthetic_plaintext (D0025) and protected (D0026).

Both modes start only with a coordinator URL and a seller token. synthetic_plaintext also
needs a synthetic input attestation (D0025), always. Protected rounds take either the
attestation (the fl_demo runner's generated input) or real_data=True, which trains on the
seller's own ledger (D0030): masking (D0026) with three sellers or more (D0029) is what
protects it then, and plaintext never carries real data (D0020). install_only (a seller
outside every cohort, such as a new seller) needs neither: it only installs released models
and never submits. The loop polls the coordinator: it installs a newer release first, then
joins an open round of this seller's cohort; with an attestation it first checks that the
pinned snapshot is the attested synthetic input, and a failed check submits nothing. Every B
call goes through the injected seller jobs executor. Default config: disabled, protected.

OQ20 (decided A): when the runtime can tell (ports.TrainingReadiness) that the snapshot has
no training example, the client does not ask for a round, so it is left out like a closed
store and the centre learns nothing new. It asks once per snapshot.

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
from commerce.packages.contracts.types import VARIANT_ARCHITECTURE, ModelVariant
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
    real_data: bool = False  # D0030: protected rounds on the seller's own ledger, no attestation

    def __post_init__(self):
        if self.mode not in ("protected", "synthetic_plaintext"):
            raise ValueError("Unknown FL mode")
        if self.model_variant not in VARIANT_ARCHITECTURE:  # D0024, D0039
            raise ValueError("Unknown model variant")
        if self.poll_seconds <= 0:
            raise ValueError("poll_seconds must be positive")
        if self.close_snapshot and self.state_dir is None:
            raise ValueError("close_snapshot needs a state_dir")
        if self.real_data and self.mode != "protected":
            raise ValueError("real data is for protected rounds only (D0020, D0030)")
        if self.real_data and self.synthetic_attestation is not None:
            raise ValueError("real_data and a synthetic attestation exclude each other")

    def __repr__(self):  # never print the token
        return ("FLClientConfig(enabled=%r, mode=%r, model_variant=%r, install_only=%r, close_snapshot=%r, "
                "real_data=%r)" % (self.enabled, self.mode, self.model_variant, self.install_only,
                                   self.close_snapshot, self.real_data))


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
        self._ready: tuple[str, bool] | None = None  # OQ20: (local_data_ref, has training examples)
        # D0034: with a state_dir a protected round's key, then its masked bytes, survive an app
        # restart; without one they stay in memory, so a send lost on the network goes again (D0035)
        self._keys = None
        if config.mode == "protected":
            self._keys = (rounds.RoundKeyFile(Path(config.state_dir) / "protected_key.json")
                          if config.state_dir is not None else rounds.RoundKeyMemory())

    async def start(self) -> None:
        if not self.config.enabled:
            return
        cfg = self.config
        if not (cfg.coordinator_url and cfg.token
                and (cfg.install_only or cfg.synthetic_attestation or cfg.real_data)):
            # D0025: plaintext rounds run only on attested synthetic input; D0030: protected rounds
            # take the attestation or an explicit real_data=True.
            raise FeatureNotImplemented("C: FL needs a coordinator, a token and an attestation or real_data")
        if not cfg.install_only and not cfg.real_data:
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
        if self._nothing_to_train():
            self.last_outcome = "absent:no_training_example"
            return  # OQ20: not present, like a closed store
        config = transport.current_round()
        keys = self._keys
        if keys is not None and keys.round_id() not in (None, config and config["round_id"]):
            keys.clear()  # that round is over (summed or discarded): nothing of it is kept
        if config is None:
            return
        round_id = config["round_id"]
        if keys is not None and keys.submitted(round_id):
            self.joined.add(round_id)  # sent before a restart: never a second submission
        if round_id in self.joined:
            return  # a new process starts empty, so what the key file kept resumes its round there
        self.joined.add(round_id)  # one submission per round, never a second
        submitting = []
        try:
            if self.config.mode == "protected":
                # its key goes out before training: once it is sent, never join the same round twice
                ack = rounds.participate_protected(self.runtime, self.jobs, transport, variant, config=config,
                                                   check_input=self._check_input,
                                                   before_key=lambda: submitting.append(True),
                                                   poll_seconds=self.config.poll_seconds,
                                                   local_data_ref=self.pending, key_file=keys)
            else:
                ack = rounds.participate(self.runtime, self.jobs, transport, variant, config=config,
                                         check_input=self._check_input, local_data_ref=self.pending,
                                         before_submit=lambda: submitting.append(True))
        except attestation.SyntheticInputRefused:
            self.last_outcome = "refused:not_attested_synthetic_input"
            _log.warning("FL client declined round: input differs from its attestation")  # no IDs, no digest
            return
        except TRANSIENT:
            if not submitting or (keys is not None and keys.pending(round_id)):
                self.joined.discard(round_id)  # nothing went out, or the same key or bytes can go again (D0034, D0035)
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
        if ack["disposition"] in ("aggregated_on_time", "round_discarded") and self._keys is not None:
            self._keys.clear()  # D0034: the round is over, its key file goes with it
        if ack["disposition"] == "aggregated_on_time":
            self._closing_path().unlink(missing_ok=True)
            self.pending, self._sent = None, None
        elif ack["disposition"] == "round_discarded":
            self._sent = None  # send the same snapshot to the next round

    def _check_input(self, local_data_ref: str) -> None:
        if self.config.real_data:
            if self.config.mode != "protected":  # only a config forced past __post_init__ gets here
                raise ValueError("real_data trains only in protected rounds (D0020, D0030)")
            return  # D0030: the seller's own ledger; there is no generated input to compare with
        attestation.check_snapshot(self.runtime, local_data_ref, self._attestation)

    def _nothing_to_train(self) -> bool:
        """OQ20 (A): the runtime says this snapshot has no training example. Asked once per snapshot.

        A busy job slot (B training or personalizing) counts as having examples: the store takes part
        rather than failing every poll, and a round it joins waits for the slot like any other."""
        check = getattr(self.runtime, "has_training_examples", None)
        if check is None:
            return False  # a runtime without the check takes part as before
        try:
            ref = (self.pending if self.config.close_snapshot
                   else self.jobs.submit(self.runtime.get_local_data_ref).result())
            if self._ready is None or self._ready[0] != ref:
                variant = self.config.model_variant
                self._ready = (ref, bool(self.jobs.submit(lambda: check(ref, variant)).result()))
        except JobBusyError:
            return False
        return not self._ready[1]


def create_client(runtime: RecommenderRuntime, jobs: SellerJobExecutor, config: FLClientConfig) -> FLClient:
    return FLClient(runtime, jobs, config)
