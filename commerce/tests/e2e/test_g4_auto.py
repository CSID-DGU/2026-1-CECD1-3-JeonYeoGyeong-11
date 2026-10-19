"""g4: automatic cohort (D0029). Generated tensors only, no HTTP, injected clock.

Sellers become present by asking for a round; the first one opens a join window and the
round opens with everyone present when it closes, three sellers or more; fewer keep waiting
for a third. Nothing opens with nobody present, on a base that already gave a sum, or inside
the gap after a round.
A failed send: the members that sent are retried once if there are five, never with fewer,
and the discarded round refuses what comes late. Presence stays in memory: the ledger
holds no seller ID.
"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from commerce.packages.contracts.errors import ContractError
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

    def finish(self, stores, *, masked=None):
        """Listed stores send their keys, then `masked` of them (default all) a small masked delta.

        A zero delta would keep the base, so the delta is small and nonzero. Returns the last
        ack, or the peers message when no masked vector is sent.
        """
        config = self.poll(stores[:1])[stores[0]]
        self.round_id = config["round_id"]
        sessions = {s: MaskingSession(s, config["round_id"]) for s in stores}
        peers = None
        for store, session in sessions.items():
            peers = self.coordinator.register_key(store, config["round_id"], session.key_message())
        self.sessions, self.peers = sessions, peers
        delta = {spec["name"]: np.full(spec["shape"], 0.001, np.float32) for spec in self.manifest["tensors"]}
        ack = peers
        if peers is None:  # a key is missing, so nobody can mask
            return None
        for store in (stores if masked is None else masked):
            envelope, payload = sessions[store].submit(peers, self.manifest, delta, {})
            self.coordinator.declare(store, config["round_id"], envelope)
            ack = self.coordinator.upload(store, config["round_id"], payload)
        return ack

    def miss_deadline(self):
        self.clock.tick(301)


class OpeningWithPresentStores(_AutoCase):
    def test_five_of_six_open_stores_make_the_cohort(self):
        self.assertEqual(self.open_with(STORES[:5]), "opened:5")
        config = self.poll(STORES)
        self.assertEqual([s for s in STORES if config[s] is not None], list(STORES[:5]))
        self.assertEqual(self.finish(STORES[:5])["disposition"], "aggregated_on_time")

    def test_three_open_stores_are_enough(self):
        self.assertEqual(self.open_with(STORES[:3]), "opened:3")
        self.assertEqual(self.finish(STORES[:3])["disposition"], "aggregated_on_time")

    def test_two_open_stores_wait_for_a_third(self):
        self.assertEqual(self.open_with(STORES[:2]), "short:2")
        self.assertFalse(self.coordinator.running())
        self.clock.tick(600)
        self.poll(STORES[:3])  # a third store opens later in the day
        self.assertEqual(self.auto.step(), "opened:3")

    def test_nobody_present_opens_nothing(self):
        for _ in range(10):
            self.assertEqual(self.auto.step(), "idle")
            self.clock.tick(30)
        self.assertEqual(list((self.root / "rounds").glob("*.json")), [])

    def test_a_store_that_stopped_polling_is_left_out(self):
        self.poll(STORES[:4])
        self.auto.step()
        for _ in range(6):
            self.clock.tick(10)
            self.poll(STORES[:3])  # the fourth closed
        self.assertEqual(self.auto.step(), "opened:3")

    def test_the_join_window_waits_for_late_openers(self):
        self.poll(STORES[:1])
        self.assertEqual(self.auto.step(), "waiting:1")
        self.clock.tick(30)
        self.poll(STORES[:4])
        self.assertEqual(self.auto.step(), "waiting:4")
        self.clock.tick(31)
        self.poll(STORES[:4])
        self.assertEqual(self.auto.step(), "opened:4")


class WindowCohort(_AutoCase):
    """D0034 (cohort_from="window"): every store seen in the join window is in the cohort, so a
    store that opened in the morning and closed counts with one that opened at night."""

    def setUp(self):
        super().setUp()
        self.auto = AutoCohort(self.coordinator, RoundSettings(deadline_seconds=300),
                               AutoSettings(join_seconds=60, presence_seconds=10, gap_seconds=60, cohort_from="window"))

    def test_a_store_seen_in_the_window_is_in_the_cohort_though_it_closed(self):
        self.poll(STORES[:4])
        self.assertEqual(self.auto.step(), "waiting:4")
        for _ in range(6):
            self.clock.tick(10)
            self.poll(STORES[:3])  # the fourth closed for the night
        self.assertEqual(self.auto.step(), "opened:4")
        self.assertIsNotNone(self.poll(STORES[3:4])[STORES[3]])  # it gets the round when it opens again

    def test_the_window_is_kept_while_nobody_is_online(self):
        self.poll(STORES[:2])
        self.assertEqual(self.auto.step(), "waiting:2")
        self.clock.tick(30)
        self.assertEqual(self.auto.step(), "waiting:2")  # both closed; the window does not restart
        self.clock.tick(31)
        self.poll(STORES[2:3])  # a third store opens after the window
        self.assertEqual(self.auto.step(), "opened:3")

    def test_present_stays_the_default(self):
        self.assertEqual(AutoSettings().cohort_from, "present")


class Settings(unittest.TestCase):
    def test_cohort_from_is_present_or_window(self):
        with self.assertRaises(ValueError):
            AutoSettings(cohort_from="seen")

    def test_auto_settings_take_finite_non_negative_seconds(self):
        for bad in (-1.0, float("inf"), float("nan")):
            for field in ("join_seconds", "presence_seconds", "gap_seconds"):
                with self.assertRaises(ValueError):
                    AutoSettings(**{field: bad})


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

    def test_steps_hash_each_base_once(self):
        # A's !88 note: the loop runs every few seconds, so the base digest is kept per version.
        calls, original = [], self.registry.tensors
        self.registry.tensors = lambda version: calls.append(version) or original(version)
        for _ in range(10):
            self.auto.step()
            self.clock.tick(1)
        self.assertEqual(calls, ["model-0"])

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


class FailedSend(_AutoCase):
    def test_one_of_six_never_sends_its_key_and_the_other_five_go_again(self):
        self.assertEqual(self.open_with(STORES), "opened:6")
        self.finish(STORES[:5])  # the sixth lost its connection before its key
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "retried:5")
        config = self.poll(STORES)
        self.assertEqual([s for s in STORES if config[s] is not None], list(STORES[:5]))
        self.assertEqual(self.finish(STORES[:5])["disposition"], "aggregated_on_time")
        states = sorted(e["state"] for e in map(lambda p: json.loads(p.read_bytes()), (self.root / "rounds").glob("*.json")))
        self.assertEqual(states, ["aggregated", "discarded"])

    def test_a_missing_masked_vector_counts_only_the_ones_that_sent_it(self):
        self.assertEqual(self.open_with(STORES), "opened:6")
        self.finish(STORES, masked=STORES[:4])  # every key, but two masked vectors never arrive
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "dropped:4")
        self.assertEqual(self.auto.step(), "gap")  # no retry with fewer than five

    def test_fewer_than_five_senders_get_no_retry(self):
        self.assertEqual(self.open_with(STORES[:5]), "opened:5")
        self.finish(STORES[:4])
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "dropped:4")
        self.assertFalse(self.coordinator.running())

    def test_a_base_gets_one_retry(self):
        self.open_with(STORES)
        self.finish(STORES[:5])
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "retried:5")
        self.finish(STORES[:5], masked=STORES[:4])  # the retry fails as well
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "dropped:4")
        self.assertEqual(self.auto.step(), "gap")

    def test_no_quick_retry_but_after_the_gap_the_stores_present_open_a_normal_round(self):
        # D0029: fewer than five senders get no retry right away. The base gave no sum, so after
        # the gap and a join window the stores present then open an ordinary round on it.
        base = self.registry.latest()["model_version"]
        self.assertEqual(self.open_with(STORES[:5]), "opened:5")
        self.finish(STORES[:4])
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "dropped:4")
        self.assertEqual(self.auto.step(), "gap")
        self.clock.tick(61)
        self.assertEqual(self.open_with(STORES[:3]), "opened:3")
        self.assertEqual(self.poll(STORES[:1])[STORES[0]]["model_version"], base)
        self.assertEqual(self.finish(STORES[:3])["disposition"], "aggregated_on_time")
        self.clock.tick(61)
        self.poll(STORES[:3])
        self.assertEqual(self.auto.step(), "waiting:3")  # on the new base; the summed one never opens again

    def test_the_discarded_round_refuses_a_late_masked_vector(self):
        self.open_with(STORES)
        self.finish(STORES, masked=STORES[:5])
        late_round = self.round_id
        delta = {spec["name"]: np.full(spec["shape"], 0.001, np.float32) for spec in self.manifest["tensors"]}
        envelope, payload = self.sessions[STORES[5]].submit(self.peers, self.manifest, delta, {})
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "retried:5")
        with self.assertRaises(ContractError) as caught:
            self.coordinator.declare(STORES[5], late_round, envelope)
            self.coordinator.upload(STORES[5], late_round, payload)
        self.assertEqual(caught.exception.code, "ROUND_DISCARDED")


if __name__ == "__main__":
    unittest.main()
