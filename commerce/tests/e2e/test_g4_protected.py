"""g4: synthetic protected aggregation (D0026). Generated tensors only, no HTTP.

Five sellers mask their deltas pairwise; the coordinator sums only a complete cohort
and never holds a plaintext delta. Failure cases: a missing seller, duplicate or
changed submissions, a round or key list that does not match, a cohort below five,
a clip that would wrap the sum, and reuse of a spent key.
"""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from commerce.packages.contracts.errors import ContractError
from commerce.packages.fl_client.secure_mask import (
    FRAC_BITS, MaskingSession, check_contract, clip_for, decode_sum, encode, flatten,
)
from commerce.services.fl_coordinator.protected_round import ProtectedRound
from commerce.services.fl_coordinator.round_core import ModelRegistry
from commerce.tests.e2e import dummy_round as dummy

SELLERS = tuple("seller-99000%d" % i for i in range(1, 6))
CLIP = clip_for(40, 0.001)  # 0.08, model.md §6 starting values


class _Clock:
    def __init__(self):
        self.now = datetime(2026, 10, 10, 9, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


def deltas(manifest, seed=0, scale=0.01):
    rng = np.random.default_rng(seed)
    return {seller: {spec["name"]: rng.normal(0, scale, spec["shape"]).astype(np.float32)
                     for spec in manifest["tensors"]} for seller in SELLERS}


class _Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.registry = ModelRegistry(Path(directory.name) / "registry")
        self.manifest = dummy.dummy_manifest()
        self.registry.register("model-0", self.manifest, dummy.base_tensors(self.manifest))
        self.clock = _Clock()

    def open(self, cohort=SELLERS, *, round_id="round-p1", clip=CLIP, min_clients=5):
        config = dummy.round_config(self.manifest, "model-0", round_id=round_id, min_clients=min_clients,
                                    deadline=self.clock.now + timedelta(minutes=5))
        return ProtectedRound(self.registry, config, cohort, clip, now=self.clock)

    def keys(self, rnd, cohort=SELLERS):
        sessions = {s: MaskingSession(s, rnd.round_id) for s in cohort}
        peers = None
        for seller, session in sessions.items():
            peers = rnd.register_key(seller, session.key_message())
        return sessions, peers

    def code(self, call, *args, **kwargs):
        with self.assertRaises(ContractError) as caught:
            call(*args, **kwargs)
        return caught.exception.code


class Aggregation(_Case):
    def test_the_masked_sum_is_the_plain_mean_within_the_quantization_bound(self):
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        check_contract("protected_peers.v1", peers)
        given = deltas(self.manifest)
        metrics = {s: {"loss_mean": 1.0 + i, "grad_norm_mean": 0.5} for i, s in enumerate(SELLERS)}
        metrics[SELLERS[0]] = {"loss_mean": None, "grad_norm_mean": 0.5}  # no validation customers
        for seller in SELLERS:
            envelope, payload = sessions[seller].submit(peers, self.manifest, given[seller], metrics[seller])
            ack = rnd.submit(seller, envelope, payload)
        self.assertEqual(ack["disposition"], "aggregated_on_time")
        check_contract("round_submit_ack.v1", ack)
        self.assertEqual(self.registry.latest()["model_version"], rnd.release["model_version"])
        published = self.registry.tensors(rnd.release["model_version"])
        for name in published:
            plain = np.mean([given[s][name].astype(np.float64) for s in SELLERS], axis=0)
            self.assertLessEqual(float(np.abs(published[name] - plain).max()), 0.5 / 2 ** FRAC_BITS + 1e-7)
        self.assertEqual((rnd.metrics["loss_count"], rnd.metrics["grad_norm_count"]), (4, 5))
        self.assertIsNone(rnd.metrics["loss_mean"])  # four sellers: below the five a mean needs
        self.assertAlmostEqual(rnd.metrics["grad_norm_mean"], 0.5, places=2)

    def test_values_beyond_the_clip_are_clipped(self):
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        given = deltas(self.manifest)
        name = self.manifest["tensors"][0]["name"]
        given[SELLERS[0]][name].flat[0] = 10.0
        for seller in SELLERS:
            envelope, payload = sessions[seller].submit(peers, self.manifest, given[seller], {})
            rnd.submit(seller, envelope, payload)
        published = self.registry.tensors(rnd.release["model_version"])[name].flat[0]
        others = sum(float(given[s][name].flat[0]) for s in SELLERS[1:])
        self.assertAlmostEqual(float(published), (CLIP + others) / 5, places=5)


class NothingIndividualIsVisible(_Case):
    def test_a_masked_vector_says_nothing_about_its_delta_and_is_dropped_after_the_sum(self):
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        given = deltas(self.manifest)
        envelope, payload = sessions[SELLERS[0]].submit(peers, self.manifest, given[SELLERS[0]], {})
        self.assertNotIn("loss", repr(envelope))
        plain = encode(flatten(self.manifest, given[SELLERS[0]]), {}, CLIP)
        masked = np.frombuffer(payload, dtype="<u4")
        self.assertEqual(int(np.sum(plain == masked)), 0)
        # Read as a delta, a masked value is spread over the whole ring: a uniform value lands
        # inside [-clip, clip] with probability 2 x clip x 2^20 / 2^32 (about 4e-5 per element).
        signed = masked[:-4].astype(np.int64)
        signed[signed >= 2 ** 31] -= 2 ** 32
        inside = np.abs(signed / 2 ** FRAC_BITS) <= CLIP
        self.assertLessEqual(int(inside.sum()), 1)
        self.assertTrue(np.all(np.abs(flatten(self.manifest, given[SELLERS[0]])) <= CLIP))
        rnd.submit(SELLERS[0], envelope, payload)
        for seller in SELLERS[1:]:
            rnd.submit(seller, *sessions[seller].submit(peers, self.manifest, given[seller], {}))
        self.assertTrue(all(slot.masked is None for slot in rnd._slots.values()))
        self.assertEqual(rnd._keys, {})

    def test_a_metric_mean_needs_five_sellers_behind_it(self):
        # One seller's loss alone would be its own value; up to four stay hidden, five give the mean.
        vector = flatten(self.manifest, deltas(self.manifest)[SELLERS[0]])
        for with_loss in (1, 2, 4, 5):
            total = np.zeros(vector.size + 4, dtype=np.uint32)
            for i in range(5):
                loss = 2.0 + i if i < with_loss else None
                total = total + encode(vector, {"loss_mean": loss, "grad_norm_mean": None}, CLIP)
            _mean, metrics = decode_sum(total, 5, vector.size)
            self.assertEqual(metrics["loss_count"], with_loss)
            self.assertIsNone(metrics["grad_norm_mean"])
            if with_loss < 5:
                self.assertIsNone(metrics["loss_mean"], with_loss)
            else:
                self.assertAlmostEqual(metrics["loss_mean"], 4.0, places=2)

    def test_the_same_delta_masks_differently_in_another_round(self):
        given = deltas(self.manifest)[SELLERS[0]]
        payloads = []
        for round_id in ("round-p1", "round-p2"):
            rnd = self.open(round_id=round_id)
            sessions, peers = self.keys(rnd)
            payloads.append(np.frombuffer(sessions[SELLERS[0]].submit(peers, self.manifest, given, {})[1], "<u4"))
        self.assertEqual(int(np.sum(payloads[0] == payloads[1])), 0)


class Failures(_Case):
    def test_a_missing_seller_discards_the_round_without_a_partial_sum(self):
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        given = deltas(self.manifest)
        for seller in SELLERS[:4]:
            self.assertEqual(rnd.submit(seller, *sessions[seller].submit(peers, self.manifest, given[seller], {}))
                             ["disposition"], "accepted_on_time")
        self.clock.now += timedelta(minutes=6)
        self.assertEqual(rnd.result(SELLERS[0])["disposition"], "round_discarded")
        self.assertEqual((rnd.release, rnd.metrics), (None, None))
        self.assertEqual(self.registry.latest()["model_version"], "model-0")
        self.assertTrue(all(slot.masked is None for slot in rnd._slots.values()))
        late = sessions[SELLERS[4]].submit(peers, self.manifest, given[SELLERS[4]], {})
        self.assertEqual(self.code(rnd.submit, SELLERS[4], *late), "ROUND_DISCARDED")

    def test_keys_sent_again_after_the_sum_do_not_reopen_the_round(self):
        # Sellers restarting after the sum send their keys again: the same key gets the same
        # peers, another key is refused, and the aggregated round and its release stay put.
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        given = deltas(self.manifest)
        for seller in SELLERS:
            rnd.submit(seller, *sessions[seller].submit(peers, self.manifest, given[seller], {}))
        release = rnd.release["model_version"]
        for seller in SELLERS:
            self.assertEqual(rnd.register_key(seller, sessions[seller].key_message()), peers)
        other = MaskingSession(SELLERS[0], rnd.round_id).key_message()
        self.assertEqual(self.code(rnd.register_key, SELLERS[0], other), "DUPLICATE_ROUND_SUBMIT")
        self.clock.now += timedelta(minutes=6)
        self.assertEqual(rnd.state, "aggregated")
        self.assertEqual(rnd.result(SELLERS[0])["disposition"], "aggregated_on_time")
        self.assertEqual(self.registry.latest()["model_version"], release)

    def test_a_missing_key_discards_the_round_before_any_mask(self):
        rnd = self.open()
        for seller in SELLERS[:4]:
            self.assertIsNone(rnd.register_key(seller, MaskingSession(seller, rnd.round_id).key_message()))
        self.clock.now += timedelta(minutes=6)
        self.assertIsNone(rnd.peers())
        self.assertEqual(rnd.state, "discarded")

    def test_retries_are_idempotent_and_changes_are_refused(self):
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        given = deltas(self.manifest)
        seller = SELLERS[0]
        self.assertEqual(rnd.register_key(seller, sessions[seller].key_message()), peers)
        other = MaskingSession(seller, rnd.round_id).key_message()
        self.assertEqual(self.code(rnd.register_key, seller, other), "DUPLICATE_ROUND_SUBMIT")
        envelope, payload = sessions[seller].submit(peers, self.manifest, given[seller], {})
        self.assertEqual(sessions[seller].submit(peers, self.manifest, given[seller], {}), (envelope, payload))
        first = rnd.submit(seller, envelope, payload)
        self.assertEqual(rnd.submit(seller, envelope, payload), first)
        changed = bytearray(payload)
        changed[0] ^= 1
        self.assertEqual(self.code(rnd.submit, seller, envelope, bytes(changed)), "DUPLICATE_ROUND_SUBMIT")

    def test_a_round_peers_list_or_payload_that_does_not_match_is_refused(self):
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        given = deltas(self.manifest)
        envelope, payload = sessions[SELLERS[0]].submit(peers, self.manifest, given[SELLERS[0]], {})
        self.assertEqual(self.code(rnd.submit, SELLERS[0], dict(envelope, round_id="round-other"), payload),
                         "NOT_FOUND")
        self.assertEqual(self.code(rnd.submit, SELLERS[0], dict(envelope, peers_hash="0" * 64), payload),
                         "MANIFEST_MISMATCH")
        self.assertEqual(self.code(rnd.submit, SELLERS[1], envelope, payload), "FORBIDDEN")
        self.assertEqual(self.code(rnd.submit, "seller-990099", envelope, payload), "FORBIDDEN")
        self.assertEqual(self.code(rnd.submit, SELLERS[0], envelope, payload[:-4]), "SCHEMA_INVALID")

    def test_nothing_is_accepted_before_every_key_is_in(self):
        rnd = self.open()
        session = MaskingSession(SELLERS[0], rnd.round_id)
        rnd.register_key(SELLERS[0], session.key_message())
        envelope = {"schema_version": "protected_submission.v1", "transport_mode": "protected",
                    "round_id": rnd.round_id, "seller_id": SELLERS[0], "peers_hash": "0" * 64,
                    "payload_sha256": "0" * 64, "payload_nbytes": 20}
        self.assertEqual(self.code(rnd.submit, SELLERS[0], envelope, bytes(20)), "ILLEGAL_STATE_TRANSITION")

    def test_keys_come_from_the_cohort_once_each(self):
        rnd = self.open()
        outsider = MaskingSession("seller-990099", rnd.round_id).key_message()
        self.assertEqual(self.code(rnd.register_key, "seller-990099", outsider), "FORBIDDEN")
        copied = dict(MaskingSession(SELLERS[0], rnd.round_id).key_message())
        rnd.register_key(SELLERS[0], copied)
        self.assertEqual(self.code(rnd.register_key, SELLERS[1], dict(copied, seller_id=SELLERS[1])),
                         "DUPLICATE_ROUND_SUBMIT")
        self.assertEqual(self.code(rnd.register_key, SELLERS[2],
                                   dict(copied, seller_id=SELLERS[2], round_id="round-other")), "NOT_FOUND")

    def test_a_cohort_below_five_or_a_wrapping_clip_is_refused(self):
        self.assertEqual(self.code(self.open, SELLERS[:4]), "SCHEMA_INVALID")
        self.assertEqual(self.code(self.open, SELLERS, round_id="round-p9", clip=500.0), "SCHEMA_INVALID")

    def test_a_spent_key_masks_once_and_a_replaced_own_key_is_noticed(self):
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        given = deltas(self.manifest)
        session = sessions[SELLERS[0]]
        session.submit(peers, self.manifest, given[SELLERS[0]], {})
        self.assertIsNone(session._private)
        other = dict(peers, clip=CLIP / 2)
        self.assertEqual(self.code(session.submit, other, self.manifest, given[SELLERS[0]], {}),
                         "ILLEGAL_STATE_TRANSITION")
        fresh = MaskingSession(SELLERS[1], rnd.round_id)
        swapped = dict(peers, keys=[dict(k, public_key=fresh.public_key) if k["seller_id"] == SELLERS[1] else k
                                    for k in peers["keys"]])
        self.assertEqual(self.code(sessions[SELLERS[1]].submit, swapped, self.manifest, given[SELLERS[1]], {}),
                         "FORBIDDEN")


if __name__ == "__main__":
    unittest.main()
