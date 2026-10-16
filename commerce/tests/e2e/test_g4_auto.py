"""g4: automatic cohort (D0029). Generated tensors only, no HTTP, injected clock.

Sellers become present by asking for a round; the first one opens a join window and the
round opens with everyone present when it closes, one seller or more. Nothing opens with
nobody present, on a base that already gave a sum, or inside the gap after a round.
Presence stays in memory: the ledger holds no seller ID.
"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from commerce.packages.fl_client.secure_mask import MaskingSession
from commerce.services.fl_coordinator.round_core import ModelRegistry
from commerce.services.fl_coordinator.scheduler import AutoCohort, AutoSettings
from commerce.services.fl_coordinator.service import Coordinator, RoundLedger, RoundSettings
from commerce.tests.e2e import dummy_round as dummy

STORES = tuple("seller-99010%d" % i for i in range(1, 7))  # six stores
AUTO = AutoSettings(join_seconds=60, presence_seconds=10, gap_seconds=60)


class _Clock:
    def __init__(self):
        self.now = datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def tick(self, seconds):
        self.now += timedelta(seconds=seconds)


class _AutoCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manifest = dummy.dummy_manifest()
        self.registry = ModelRegistry(self.root / "registry")
        self.registry.register("model-0", self.manifest, dummy.base_tensors(self.manifest))
        self.clock = _Clock()
        self.coordinator = Coordinator(self.registry, RoundLedger(self.root / "rounds"), now=self.clock)
        self.auto = AutoCohort(self.coordinator, RoundSettings(deadline_seconds=300), AUTO)

    def poll(self, stores):
        return {store: self.coordinator.current_config(store) for store in stores}

    def open_with(self, stores):
        """Stores poll through the join window, then one step opens the round."""
        self.poll(stores)
        self.assertEqual(self.auto.step(), "waiting:%d" % len(stores))
        for _ in range(6):
            self.clock.tick(10)
            self.poll(stores)
        return self.auto.step()

    def finish(self, stores):
        """Every listed store sends its key and a small masked delta (a zero one would keep the base)."""
        config = self.poll(stores[:1])[stores[0]]
        sessions = {s: MaskingSession(s, config["round_id"]) for s in stores}
        peers = None
        for store, session in sessions.items():
            peers = self.coordinator.register_key(store, config["round_id"], session.key_message())
        delta = {spec["name"]: np.full(spec["shape"], 0.001, np.float32) for spec in self.manifest["tensors"]}
        for store, session in sessions.items():
            envelope, payload = session.submit(peers, self.manifest, delta, {})
            self.coordinator.declare(store, config["round_id"], envelope)
            ack = self.coordinator.upload(store, config["round_id"], payload)
        return ack


class OpeningWithPresentStores(_AutoCase):
    def test_five_of_six_open_stores_make_the_cohort(self):
        self.assertEqual(self.open_with(STORES[:5]), "opened:5")
        config = self.poll(STORES)
        self.assertEqual([s for s in STORES if config[s] is not None], list(STORES[:5]))
        self.assertEqual(self.finish(STORES[:5])["disposition"], "aggregated_on_time")

    def test_two_open_stores_are_enough(self):
        self.assertEqual(self.open_with(STORES[:2]), "opened:2")
        self.assertEqual(self.finish(STORES[:2])["disposition"], "aggregated_on_time")

    def test_nobody_present_opens_nothing(self):
        for _ in range(10):
            self.assertEqual(self.auto.step(), "idle")
            self.clock.tick(30)
        self.assertEqual(list((self.root / "rounds").glob("*.json")), [])

    def test_a_store_that_stopped_polling_is_left_out(self):
        self.poll(STORES[:3])
        self.auto.step()
        for _ in range(6):
            self.clock.tick(10)
            self.poll(STORES[:2])  # the third closed
        self.assertEqual(self.auto.step(), "opened:2")

    def test_the_join_window_waits_for_late_openers(self):
        self.poll(STORES[:1])
        self.assertEqual(self.auto.step(), "waiting:1")
        self.clock.tick(30)
        self.poll(STORES[:4])
        self.assertEqual(self.auto.step(), "waiting:4")
        self.clock.tick(31)
        self.poll(STORES[:4])
        self.assertEqual(self.auto.step(), "opened:4")


class NotReopening(_AutoCase):
    def test_a_summed_base_waits_for_a_new_one_and_the_gap(self):
        self.assertEqual(self.open_with(STORES[:5]), "opened:5")
        self.finish(STORES[:5])
        self.assertEqual(self.auto.step(), "gap")
        self.clock.tick(61)
        self.poll(STORES[:5])
        self.assertEqual(self.auto.step(), "waiting:5")  # the sum made a new base, so it may open again
        # the summed base imported again under another name still counts as summed (D0026)
        self.registry.register("model-again", self.manifest, self.registry.tensors("model-0"))
        self.assertEqual(self.auto.step(), "summed")

    def test_a_running_round_is_left_alone(self):
        self.open_with(STORES[:3])
        self.clock.tick(10)
        self.poll(STORES)
        self.assertEqual(self.auto.step(), "running")

    def test_presence_never_reaches_the_ledger(self):
        self.open_with(STORES[:5])
        self.finish(STORES[:5])
        for path in (self.root / "rounds").glob("*.json"):
            text = path.read_text(encoding="utf-8")
            self.assertFalse(any(store in text for store in STORES))
            self.assertEqual(json.loads(text)["cohort_size"], 5)


if __name__ == "__main__":
    unittest.main()
