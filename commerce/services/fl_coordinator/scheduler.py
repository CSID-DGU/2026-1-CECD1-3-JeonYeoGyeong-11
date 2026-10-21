"""Automatic cohort (D0029): open a protected round with the sellers that are present.

A seller is present while it keeps asking `/rounds/current` (Coordinator.present). The
first present seller opens a join window; when it closes, every seller present then is
the cohort, MIN_COHORT (three) or more. With cohort_from="window" (D0034) the cohort is
every seller that asked during the window, so a store that opened and closed early counts
with one that opens late; the window then stays open while every store is closed. With fewer it stays open until a third seller is
present; their pinned data waits and goes into that later round. The cohort is fixed from
then on (D0017). A base that already
gave a protected sum is never opened again (D0026), and a new round waits `gap_seconds`
after the last one stopped.

A failed send (D0035): when a round is discarded with some members missing (a masked vector
still missing after three resend requests, or the deadline), the members that did send go
again right away on the same base, in a new round with new keys, if there are MIN_COHORT
(three) of them, once per base; they train again with the new round_id's seed. The reopen is
marked in the ledger (no seller ID), so "once" holds across a coordinator restart. Fewer, or a
base that already had its reopen: no round runs right away and every store keeps its data
for a later one. The cap matters: masking the same or a fresh update under ever smaller
cohorts would let a late or "missing" vector give one store's update by difference (D0035,
!96 review). A discarded round dropped its masked vectors and refuses late ones, so two
cohorts never give two sums.

`step()` is one decision and returns a short outcome with counts only, never a seller ID,
so it can go to a log. The loop that calls it lives in main.py; tests call it with an
injected clock.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from commerce.packages.fl_client.secure_mask import MIN_COHORT
from commerce.services.fl_coordinator.service import Coordinator, RoundSettings


@dataclass(frozen=True)
class AutoSettings:
    join_seconds: float = 60.0  # how long the first present seller waits for the others
    presence_seconds: float = 10.0  # a seller polls every 2 s, so five missed polls mean it is gone
    gap_seconds: float = 60.0  # between the end of one round and the next join window
    cohort_from: str = "present"  # "window" (D0034): every seller seen in the join window

    def __post_init__(self):
        if not all(math.isfinite(s) and s >= 0 for s in (self.join_seconds, self.presence_seconds, self.gap_seconds)):
            raise ValueError("AutoSettings values must be finite and not negative")
        if self.cohort_from not in ("present", "window"):
            raise ValueError("cohort_from is present or window")


class AutoCohort:
    def __init__(self, coordinator: Coordinator, round_settings: RoundSettings = RoundSettings(),
                 settings: AutoSettings = AutoSettings()):
        self.coordinator, self.round_settings, self.settings = coordinator, round_settings, settings
        self._window: datetime | None = None  # when the join window opened
        self._handled: set[str] = set()  # failed round_ids already looked at

    def step(self) -> str:
        coordinator, settings = self.coordinator, self.settings
        if coordinator.running():
            return "running"
        retry = self._retry()
        if retry is not None:
            return retry
        now = coordinator.now()
        if coordinator.closed_at is not None and (now - coordinator.closed_at).total_seconds() < settings.gap_seconds:
            return "gap"
        if coordinator.registry.latest() is None or coordinator.base_summed():
            self._window = None
            return "summed"  # wait for a new base
        present = coordinator.present(settings.presence_seconds)
        window = settings.cohort_from == "window"
        if not present and (self._window is None or not window):
            self._window = None  # "window" keeps an open window while every store is closed (D0034)
            return "idle"
        if self._window is None:
            self._window = now
        if window:  # seen since the window opened; a seller present then had asked up to presence_seconds before
            present = coordinator.present_since(self._window - timedelta(seconds=settings.presence_seconds))
        if (now - self._window).total_seconds() < settings.join_seconds:
            return "waiting:%d" % len(present)
        if len(present) < MIN_COHORT:
            return "short:%d" % len(present)  # the window stays open for a third seller
        self._window = None
        coordinator.open_round(present, self.round_settings)
        return "opened:%d" % len(present)

    def _retry(self) -> str | None:
        failure = self.coordinator.last_failure()
        if failure is None or failure[0] in self._handled:
            return None
        round_id, sent = failure
        self._handled.add(round_id)
        base = self.coordinator.base_digest(self.coordinator.registry.latest()["model_version"])  # as D0026 compares
        if len(sent) < MIN_COHORT or self.coordinator.ledger.reopened(base):  # the ledger outlives a restart
            return "dropped:%d" % len(sent)
        self._window = None
        self.coordinator.open_round(sent, self.round_settings, reopen=True)
        return "retried:%d" % len(sent)
