"""g4: automatic cohort (D0029). Generated tensors only, no HTTP, injected clock.

Sellers become present by asking for a round; the first one opens a join window and the
round opens with everyone present when it closes, three sellers or more; fewer keep waiting
for a third. Nothing opens with nobody present, on a base that already gave a sum, or inside
the gap after a round.
A failed send (D0035): every stage waits T, then asks only the stores that have not sent,
three times T apart. A store still missing at the key stage is left out before the peers go
out, so no key is made again; one missing at the mask stage discards the round, and the
stores that sent open a new one with new keys, once per base and with three or more;
otherwise no round runs right away. Without T the round deadline alone discards. The discarded round
refuses what comes late. Presence stays in memory: the ledger holds no seller ID.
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
        self.assertEqual(self.auto.step(), "retried:4")  # D0035: four is enough, five is no longer asked
        config = self.poll(STORES)
        self.assertEqual([s for s in STORES if config[s] is not None], list(STORES[:4]))

    def test_three_senders_go_again_and_two_do_not(self):
        self.assertEqual(self.open_with(STORES[:4]), "opened:4")
        self.finish(STORES[:3])
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "retried:3")
        self.finish(STORES[:3], masked=STORES[:2])
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "dropped:2")  # below three no round runs (D0029)
        self.assertFalse(self.coordinator.running())

    def test_a_base_gets_one_reopen(self):
        # D0035 (!96 review): a second reopen on the same base would give one more difference
        # of sums, so the base waits for the gap and an ordinary round instead.
        self.open_with(STORES)
        self.finish(STORES[:5])
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "retried:5")
        self.finish(STORES[:5], masked=STORES[:4])  # the reopened round fails as well
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "dropped:4")
        self.assertEqual(self.auto.step(), "gap")

    def test_a_base_gets_one_reopen_across_a_restart(self):
        # !99 review F1: the reopen is marked in the ledger, so a coordinator started again on
        # the same directory does not reopen that base a second time.
        self.open_with(STORES)
        self.finish(STORES[:5])
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "retried:5")
        self.coordinator = Coordinator(self.registry, RoundLedger(self.root / "rounds"), now=self.clock)
        self.auto = AutoCohort(self.coordinator, RoundSettings(deadline_seconds=300), AUTO)
        self.assertEqual(self.open_with(STORES[:5]), "opened:5")  # the base gave no sum, so it opens again
        self.finish(STORES[:5], masked=STORES[:4])
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "dropped:4")
        entries = [json.loads(p.read_bytes()) for p in (self.root / "rounds").glob("*.json")]
        self.assertEqual(sum(1 for e in entries if e.get("reopen")), 1)
        self.assertFalse(any(store in json.dumps(e) for e in entries for store in STORES))  # no seller ID

    def test_too_few_senders_wait_and_after_the_gap_the_stores_present_open_a_normal_round(self):
        # Fewer than three senders get no new round right away. The base gave no sum, so after
        # the gap and a join window the stores present then open an ordinary round on it.
        base = self.registry.latest()["model_version"]
        self.assertEqual(self.open_with(STORES[:3]), "opened:3")
        self.finish(STORES[:2])
        self.miss_deadline()
        self.assertEqual(self.auto.step(), "dropped:2")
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


T = 60  # D0035 resend interval for these tests; a stage lasts at most 4T


class ResendRequests(_AutoCase):
    """D0035: per stage, wait T, then ask only the missing stores three times T apart."""

    def setUp(self):
        super().setUp()
        self.auto = AutoCohort(self.coordinator, RoundSettings(deadline_seconds=8 * T + 60, resend_seconds=T), AUTO)
        self.delta = {spec["name"]: np.full(spec["shape"], 0.001, np.float32) for spec in self.manifest["tensors"]}

    def keys(self, stores):
        config = self.poll(stores[:1])[stores[0]]
        self.round_id = config["round_id"]
        self.sessions = {s: MaskingSession(s, self.round_id) for s in stores}
        peers = None
        for store, session in self.sessions.items():
            peers = self.coordinator.register_key(store, self.round_id, session.key_message())
        return peers

    def mask(self, stores, peers):
        ack = None
        for store in stores:
            envelope, payload = self.sessions[store].submit(peers, self.manifest, self.delta, {})
            self.coordinator.declare(store, self.round_id, envelope)
            ack = self.coordinator.upload(store, self.round_id, payload)
        return ack

    def test_resend_requests_count_up_to_three_and_only_missing_stores_are_waited_for(self):
        self.assertEqual(self.open_with(STORES), "opened:6")
        self.assertIsNone(self.keys(STORES[:5]))
        resends = []
        for _ in range(3):
            self.clock.tick(T)
            resends.append(self.coordinator.resends())
        self.assertEqual(resends, [1, 2, 3])
        self.clock.tick(T - 1)
        self.assertIsNone(self.coordinator.peers(STORES[0], self.round_id))  # the third request is still open

    def test_a_key_still_missing_after_three_requests_leaves_that_store_out_without_new_keys(self):
        self.assertEqual(self.open_with(STORES), "opened:6")
        self.assertIsNone(self.keys(STORES[:5]))  # the sixth never sends its key
        self.clock.tick(4 * T)
        peers = self.coordinator.peers(STORES[0], self.round_id)
        self.assertEqual([k["seller_id"] for k in peers["keys"]], list(STORES[:5]))
        self.assertIsNone(self.poll(STORES[5:])[STORES[5]])  # left out: no round for it
        with self.assertRaises(ContractError) as caught:
            self.coordinator.register_key(STORES[5], self.round_id,
                                          MaskingSession(STORES[5], self.round_id).key_message())
        self.assertEqual(caught.exception.code, "FORBIDDEN")
        self.assertEqual(self.mask(STORES[:5], peers)["disposition"], "aggregated_on_time")
        states = sorted(e["state"] for e in map(lambda p: json.loads(p.read_bytes()), (self.root / "rounds").glob("*.json")))
        self.assertEqual(states, ["aggregated"])  # the same round, no new one

    def test_too_few_keys_after_three_requests_run_no_round(self):
        self.assertEqual(self.open_with(STORES[:4]), "opened:4")
        self.keys(STORES[:2])
        self.clock.tick(4 * T)
        self.assertFalse(self.coordinator.running())
        self.assertEqual(self.auto.step(), "dropped:2")

    def test_a_masked_vector_missing_after_three_requests_opens_a_new_round_with_new_keys(self):
        self.assertEqual(self.open_with(STORES), "opened:6")
        peers = self.keys(STORES)
        self.mask(STORES[:5], peers)
        first = self.round_id
        self.clock.tick(4 * T - 1)
        self.assertTrue(self.coordinator.running())  # still waiting for the sixth
        self.clock.tick(1)
        self.assertEqual(self.auto.step(), "retried:5")
        self.assertEqual(self.coordinator.round_state(first), "discarded")
        peers = self.keys(STORES[:5])
        self.assertNotEqual(self.round_id, first)
        self.assertEqual(self.mask(STORES[:5], peers)["disposition"], "aggregated_on_time")

    def test_the_mask_stage_gets_its_own_four_t_from_the_peers(self):
        self.assertEqual(self.open_with(STORES[:3]), "opened:3")
        self.keys(STORES[:2])
        self.clock.tick(3 * T)
        self.sessions[STORES[2]] = MaskingSession(STORES[2], self.round_id)
        peers = self.coordinator.register_key(STORES[2], self.round_id, self.sessions[STORES[2]].key_message())
        self.assertIsNotNone(peers)  # the last key came during the third request
        self.clock.tick(3 * T)  # 6T after opening, 3T after the peers
        self.assertTrue(self.coordinator.running())
        self.assertEqual(self.mask(STORES[:3], peers)["disposition"], "aggregated_on_time")

    def test_the_round_deadline_still_ends_a_round(self):
        self.auto = AutoCohort(self.coordinator, RoundSettings(deadline_seconds=2 * T, resend_seconds=T), AUTO)
        self.assertEqual(self.open_with(STORES[:4]), "opened:4")
        self.keys(STORES[:3])
        self.clock.tick(2 * T + 1)
        self.assertFalse(self.coordinator.running())
        self.assertEqual(self.auto.step(), "retried:3")

    def test_resend_seconds_must_be_a_positive_whole_number(self):
        for bad in (0, -1, 1.5, True):
            with self.assertRaises(ValueError):
                RoundSettings(resend_seconds=bad)


if __name__ == "__main__":
    unittest.main()
