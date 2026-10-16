"""Automatic cohort (D0029): open a protected round with the sellers that are present.

A seller is present while it keeps asking `/rounds/current` (Coordinator.present). The
first present seller opens a join window; when it closes, every seller present then is
the cohort, one or more. The cohort is fixed from then on (D0017). A base that already
gave a protected sum is never opened again (D0026), and a new round waits `gap_seconds`
after the last one stopped.

`step()` is one decision and returns a short outcome with counts only, never a seller ID,
so it can go to a log. The loop that calls it lives in main.py; tests call it with an
injected clock.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from commerce.services.fl_coordinator.service import Coordinator, RoundSettings


@dataclass(frozen=True)
class AutoSettings:
    join_seconds: float = 60.0  # how long the first present seller waits for the others
    presence_seconds: float = 10.0  # a seller polls every 2 s, so five missed polls mean it is gone
    gap_seconds: float = 60.0  # between the end of one round and the next join window

    def __post_init__(self):
        if min(self.join_seconds, self.presence_seconds, self.gap_seconds) < 0:
            raise ValueError("AutoSettings values must not be negative")


class AutoCohort:
    def __init__(self, coordinator: Coordinator, round_settings: RoundSettings = RoundSettings(),
                 settings: AutoSettings = AutoSettings()):
        self.coordinator, self.round_settings, self.settings = coordinator, round_settings, settings
        self._window: datetime | None = None  # when the join window opened

    def step(self) -> str:
        coordinator, settings = self.coordinator, self.settings
        if coordinator.running():
            return "running"
        now = coordinator._now()
        if coordinator.closed_at is not None and (now - coordinator.closed_at).total_seconds() < settings.gap_seconds:
            return "gap"
        if coordinator.registry.latest() is None or coordinator.base_summed():
            self._window = None
            return "summed"  # wait for a new base
        present = coordinator.present(settings.presence_seconds)
        if not present:
            self._window = None
            return "idle"
        if self._window is None:
            self._window = now
        if (now - self._window).total_seconds() < settings.join_seconds:
            return "waiting:%d" % len(present)
        self._window = None
        coordinator.open_round(present, self.round_settings)
        return "opened:%d" % len(present)
