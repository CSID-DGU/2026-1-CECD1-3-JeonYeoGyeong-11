"""One round (synthetic or protected) and one release install, over B's runtime and the seller job executor.

Every B call runs on the injected jobs executor (one worker per seller), so training
never overlaps another seller task and never blocks a request loop. FLClient.start
runs these in its synthetic_plaintext loop, with the attested-input check of D0025
passed as `check_input`; c1 also drives them directly with a generated-tensor runtime.
"""
from __future__ import annotations

import base64
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from commerce.packages.contracts.errors import ContractError
from commerce.packages.contracts.ports import RecommenderRuntime, SellerJobExecutor
from commerce.packages.contracts.types import ModelVariant, Payload
from commerce.packages.fl_client.submission import build_submission, check_round_matches, verify_release
from commerce.packages.fl_client.transport import CoordinatorTransport


def participate(runtime: RecommenderRuntime, jobs: SellerJobExecutor, transport: CoordinatorTransport,
                model_variant: ModelVariant, *, config: Payload | None = None,
                check_input: Callable[[str], None] | None = None,
                local_data_ref: str | None = None,
                before_submit: Callable[[], None] | None = None) -> Payload | None:
    """Train on the open round if this seller is in its cohort; return the ack, or None if there is none.

    `config` is the round already fetched by the caller (else it is fetched here).
    `check_input(local_data_ref)` runs before training and raises to stop the round for
    this seller; the same pinned snapshot is then the one trained on. `local_data_ref` is a
    snapshot pinned earlier (D0029: at closing); without it the current one is pinned here.
    `before_submit()` runs right before the upload starts, so a caller knows a later failure
    may have reached the coordinator.
    """
    if config is None:
        config = transport.current_round()
    if config is None:
        return None
    manifest = jobs.submit(lambda: runtime.get_shared_manifest(model_variant=model_variant)).result()
    check_round_matches(config, manifest)  # a different variant or base: do not train
    if local_data_ref is None:
        local_data_ref = jobs.submit(runtime.get_local_data_ref).result()
    if check_input is not None:
        jobs.submit(lambda: check_input(local_data_ref)).result()
    result = jobs.submit(lambda: runtime.train_round(local_data_ref, config, model_variant=model_variant)).result()
    submission, payload = build_submission(runtime.seller_id, manifest, config, result)
    if before_submit is not None:
        before_submit()
    return transport.submit(config["round_id"], submission, payload)


def participate_protected(runtime: RecommenderRuntime, jobs: SellerJobExecutor, transport: CoordinatorTransport,
                          model_variant: ModelVariant, *, config: Payload,
                          check_input: Callable[[str], None] | None = None,
                          before_key: Callable[[], None] | None = None, poll_seconds: float = 1.0,
                          sleep: Callable[[float], None] = time.sleep,
                          now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                          local_data_ref: str | None = None, key_file=None) -> Payload | None:
    """One protected round for this seller (D0026). Returns the ack, or None when nothing was submitted.

    The round's model and the input are checked first; then a fresh X25519 key is sent before
    training, so the other members are not kept waiting while this seller trains. Training is
    the same as a synthetic round. A seller that did not complete
    submits nothing (protected_submission.v1 carries no completed flag) and the round is
    discarded at its deadline. Once the peers message is out, the delta is clipped, quantized
    and masked; the private key is gone after that and only the masked bytes are sent.
    `local_data_ref` is as in participate().
    before_key runs just before the key goes out, so a caller knows from then on not to join again.
    key_file (a RoundKeyFile, D0034) keeps this round's key until the mask is made, so after an app
    restart the same key goes out again (the coordinator takes a repeated key) and the round can sum.
    The masked bytes are written to it before they go out, in the same write that drops the
    private key; from then on only those bytes are sent again. Training again is allowed only
    between the key and the mask: masking a second update with the same key would give the
    centre the difference of the two (!97 review).
    """
    from commerce.packages.fl_client.secure_mask import MaskingSession  # cryptography: protected rounds only
    round_id = config["round_id"]
    stored = key_file.masked(round_id) if key_file is not None else None
    if stored is not None:  # masked before a restart or a lost upload: send those bytes, nothing new
        ack = transport.submit(round_id, *stored)
        key_file.mark_submitted(round_id)
        return ack
    manifest = jobs.submit(lambda: runtime.get_shared_manifest(model_variant=model_variant)).result()
    check_round_matches(config, manifest)  # a different variant or base: do not train
    if local_data_ref is None:
        local_data_ref = jobs.submit(runtime.get_local_data_ref).result()
    if check_input is not None:
        jobs.submit(lambda: check_input(local_data_ref)).result()
    saved = key_file.load(round_id) if key_file is not None else None
    session = MaskingSession(runtime.seller_id, round_id, saved)
    if key_file is not None and saved is None:
        key_file.save(round_id, session.private_key_bytes())  # before it goes out
    if before_key is not None:
        before_key()
    peers = transport.send_key(round_id, session.key_message())
    result = jobs.submit(lambda: runtime.train_round(local_data_ref, config, model_variant=model_variant)).result()
    if not result.completed:
        if key_file is not None:
            key_file.mark_submitted(round_id)  # nothing to send in this round: do not try it again
        return None
    deadline = datetime.strptime(config["deadline"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    while peers is None:
        if now() > deadline:
            raise ContractError("ROUND_DISCARDED")  # a member never sent its key
        sleep(poll_seconds)
        peers = transport.peers(round_id)
    envelope, payload = session.submit(peers, manifest, result.shared_delta, result.metrics)
    if key_file is not None:
        key_file.save_masked(round_id, envelope, payload)  # before it goes out; the private key goes
    ack = transport.submit(round_id, envelope, payload)
    if key_file is not None:
        key_file.mark_submitted(round_id)  # the private key leaves the disk
    return ack


class RoundKeyFile:
    """`<state_dir>/protected_key.json` (D0034): this seller's key for one open protected round.

    Written before the key goes out; replaced by the masked bytes (protected_submission.v1 and
    payload, no private key) just before they go out; replaced by a "submitted" marker once the
    coordinator took them; removed when that round is no longer the current one. It never leaves
    the seller's host and holds one round's key at a time (D0026: a key serves one round). The
    file is created owner-only (0600) on POSIX; on Windows it follows the state_dir folder's ACL,
    so state_dir belongs under the store user's profile."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _read(self) -> dict | None:
        if not self.path.exists():
            return None
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("round_id"), str) else None

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.unlink(missing_ok=True)  # left by a crash between create and replace
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # owner-only from the start
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out)
        os.replace(temp, self.path)

    def round_id(self) -> str | None:
        data = self._read()
        return data["round_id"] if data else None

    def load(self, round_id: str) -> bytes | None:
        data = self._read()
        if not data or data["round_id"] != round_id or "private_key" not in data:
            return None
        return bytes.fromhex(data["private_key"])

    def masked(self, round_id: str) -> tuple[Payload, bytes] | None:
        """The masked bytes kept for `round_id`: (protected_submission.v1, payload), or None."""
        data = self._read()
        if not data or data["round_id"] != round_id or "payload" not in data:
            return None
        return data["envelope"], base64.b64decode(data["payload"])

    def pending(self, round_id: str) -> bool:
        """Whether something of `round_id` can still go out: its key, or its masked bytes."""
        return self.load(round_id) is not None or self.masked(round_id) is not None

    def submitted(self, round_id: str) -> bool:
        data = self._read()
        return bool(data and data["round_id"] == round_id and data.get("submitted"))

    def save(self, round_id: str, private_key: bytes) -> None:
        self._write({"round_id": round_id, "private_key": private_key.hex()})

    def save_masked(self, round_id: str, envelope: Payload, payload: bytes) -> None:
        self._write({"round_id": round_id, "envelope": envelope,
                     "payload": base64.b64encode(payload).decode("ascii")})

    def mark_submitted(self, round_id: str) -> None:
        self._write({"round_id": round_id, "submitted": True})

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


class RoundKeyMemory(RoundKeyFile):
    """RoundKeyFile without a state_dir (D0035): the key, then the masked bytes, live in memory and
    go with the process, so an upload lost on the network goes again with the very same bytes."""

    def __init__(self):
        self._data: dict | None = None

    def _read(self) -> dict | None:
        return dict(self._data) if self._data else None

    def _write(self, data: dict) -> None:
        self._data = dict(data)

    def clear(self) -> None:
        self._data = None


def install_latest(runtime: RecommenderRuntime, jobs: SellerJobExecutor, transport: CoordinatorTransport,
                   model_variant: ModelVariant) -> Payload | None:
    """latest -> manifest and weights verified -> B install_release. Works without any round history."""
    descriptor = transport.latest()
    if descriptor is None:
        return None
    version = descriptor["model_version"]
    manifest = transport.manifest(version)
    tensors = verify_release(descriptor, manifest, transport.weights(version))
    jobs.submit(lambda: runtime.install_release(descriptor, manifest, tensors, model_variant=model_variant)).result()
    return descriptor
