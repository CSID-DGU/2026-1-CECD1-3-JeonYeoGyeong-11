"""One round (synthetic or protected) and one release install, over B's runtime and the seller job executor.

Every B call runs on the injected jobs executor (one worker per seller), so training
never overlaps another seller task and never blocks a request loop. FLClient.start
runs these in its synthetic_plaintext loop, with the attested-input check of D0025
passed as `check_input`; c1 also drives them directly with a generated-tensor runtime.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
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
                          local_data_ref: str | None = None) -> Payload | None:
    """One protected round for this seller (D0026). Returns the ack, or None when nothing was submitted.

    The round's model and the input are checked first; then a fresh X25519 key is sent before
    training, so the other members are not kept waiting while this seller trains. Training is
    the same as a synthetic round. A seller that did not complete
    submits nothing (protected_submission.v1 carries no completed flag) and the round is
    discarded at its deadline. Once the peers message is out, the delta is clipped, quantized
    and masked; the private key is gone after that and only the masked bytes are sent.
    `local_data_ref` is as in participate().
    before_key runs just before the key goes out, so a caller knows from then on not to join again.
    """
    from commerce.packages.fl_client.secure_mask import MaskingSession  # cryptography: protected rounds only
    round_id = config["round_id"]
    manifest = jobs.submit(lambda: runtime.get_shared_manifest(model_variant=model_variant)).result()
    check_round_matches(config, manifest)  # a different variant or base: do not train
    if local_data_ref is None:
        local_data_ref = jobs.submit(runtime.get_local_data_ref).result()
    if check_input is not None:
        jobs.submit(lambda: check_input(local_data_ref)).result()
    session = MaskingSession(runtime.seller_id, round_id)
    if before_key is not None:
        before_key()
    peers = transport.send_key(round_id, session.key_message())
    result = jobs.submit(lambda: runtime.train_round(local_data_ref, config, model_variant=model_variant)).result()
    if not result.completed:
        return None
    deadline = datetime.strptime(config["deadline"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    while peers is None:
        if now() > deadline:
            raise ContractError("ROUND_DISCARDED")  # a member never sent its key
        sleep(poll_seconds)
        peers = transport.peers(round_id)
    envelope, payload = session.submit(peers, manifest, result.shared_delta, result.metrics)
    return transport.submit(round_id, envelope, payload)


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
