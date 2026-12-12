"""Local Python return types. These are not coordinator JSON messages."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, TypeAlias

import numpy as np
from numpy.typing import NDArray

ModelVariant: TypeAlias = Literal["text_only", "text_relation", "kiosk_cart"]
# D0024, D0038, D0039: what each service variant's shared_model_manifest must say. kiosk_cart
# (model G) needs shared_model_manifest.v2, the only version with task_kind add_to_cart.
VARIANT_ARCHITECTURE: dict[str, int] = {"text_only": 1, "text_relation": 2, "kiosk_cart": 3}
VARIANT_TASK_KIND: dict[str, str] = {"text_only": "next_purchase", "text_relation": "next_purchase",
                                     "kiosk_cart": "add_to_cart"}
ServingMode: TypeAlias = Literal["global", "personalized", "auto"]
TensorMap: TypeAlias = dict[str, NDArray[np.float32]]
Payload: TypeAlias = dict[str, Any]
UnavailableReason: TypeAlias = Literal[
    "model_not_ready", "personalization_not_ready", "insufficient_data",
    "validation_rejected", "base_mismatch",
]


@dataclass(frozen=True)
class TrainingResult:
    shared_delta: TensorMap
    metrics: dict[str, float | None]
    completed: bool


@dataclass(frozen=True)
class PersonalizationResult:
    status: Literal["installed", "skipped", "rejected"]
    reason: str | None
    base_model_version: str
    personalization_revision: str | None


@dataclass(frozen=True)
class ComparisonArm:
    arm_id: Literal["T-G", "R-G", "T-P", "R-P"]
    model_variant: ModelVariant
    mode: Literal["global", "personalized"]
    available: bool
    unavailable_reason: UnavailableReason | None
    base_model_version: str | None
    personalization_revision: str | None
    recommendation: Payload | None


@dataclass(frozen=True)
class ComparisonResult:
    comparison_id: str
    as_of: str
    feature_snapshot_id: str
    candidate_set_hash: str
    arms: tuple[ComparisonArm, ...]
