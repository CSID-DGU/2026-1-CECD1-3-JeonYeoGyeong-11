"""g4: synthetic protected aggregation (D0026). Generated tensors only, no HTTP.

Five sellers mask their deltas pairwise; the coordinator sums only a complete cohort
and never holds a plaintext delta. Failure cases: a missing seller, duplicate or
changed submissions, a round or key list that does not match, an empty cohort,
a clip that would wrap the sum or does not follow the round config, a low-order or
padded key, a payload that does not match its hash, a late first submission, and reuse
of a spent key.
"""
import hashlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from commerce.packages.contracts import ids
from commerce.packages.contracts.errors import ContractError
from commerce.packages.fl_client.secure_mask import (
    FRAC_BITS, MaskingSession, check_contract, check_no_wrap, clip_for, decode_sum, encode, flatten,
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
    make_manifest = staticmethod(dummy.dummy_manifest)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.registry = ModelRegistry(Path(directory.name) / "registry")
        self.manifest = self.make_manifest()
        self.registry.register("model-0", self.manifest, dummy.base_tensors(self.manifest))
        self.clock = _Clock()

    def open(self, cohort=SELLERS, *, round_id="round-p1", clip=CLIP, min_clients=5, local_steps=None):
        config = dummy.round_config(self.manifest, "model-0", round_id=round_id, min_clients=min_clients,
                                    deadline=self.clock.now + timedelta(minutes=5))
        # D0026: a round's clip is 2 x local_steps x learning_rate of its config.
        config["local_steps"] = round(clip / (2 * config["learning_rate"])) if local_steps is None else local_steps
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
        self.assertAlmostEqual(rnd.metrics["loss_mean"], 3.5, places=2)  # four sellers: (2+3+4+5)/4 (D0032)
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


class AggregationOnModelG(Aggregation):
    """D0039: the same protected sum on model G's shared_model_manifest.v2 (kiosk_cart, 21 tensors)."""
    make_manifest = staticmethod(dummy.kiosk_manifest)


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

    def test_every_mask_is_the_documented_pair_stream_and_hides_every_seller(self):
        # D0026: per pair, X25519 -> HKDF-SHA256(salt=round_id, info=model and pair) -> one ChaCha20
        # stream over the delta and the metric slots. Recomputed here from the private keys, so a mask
        # that skipped the pair secret or restarted the stream for the metric slots would not match.
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        given = deltas(self.manifest)
        private = {s: sessions[s]._private for s in SELLERS}
        public = {k["seller_id"]: k["public_key"] for k in peers["keys"]}
        for seller in SELLERS:
            plain = encode(flatten(self.manifest, given[seller]), {"loss_mean": 1.0}, CLIP)
            masked = np.frombuffer(sessions[seller].submit(peers, self.manifest, given[seller],
                                                           {"loss_mean": 1.0})[1], "<u4").astype(np.uint32)
            expected = plain.copy()
            for peer in SELLERS:
                if peer == seller:
                    continue
                a, b = sorted((seller, peer))
                secret = private[seller].exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(public[peer])))
                key = HKDF(algorithm=hashes.SHA256(), length=32, salt=rnd.round_id.encode("utf-8"),
                           info=ids.canonical_json(["protected_mask.v1", "model-0", a, b])).derive(secret)
                stream = np.frombuffer(Cipher(algorithms.ChaCha20(key, bytes(16)), mode=None).encryptor()
                                       .update(bytes(4 * plain.size)), "<u4").astype(np.uint32)
                expected = expected + stream if seller == a else expected - stream
            self.assertTrue(np.array_equal(masked, expected), seller)
            self.assertEqual(int(np.sum(plain == masked)), 0, seller)

    def test_a_new_key_masks_the_same_delta_differently_in_the_same_round(self):
        given = deltas(self.manifest)[SELLERS[0]]
        payloads = []
        for _ in range(2):
            rnd = self.open()  # the same round_id, new keys
            sessions, peers = self.keys(rnd)
            payloads.append(np.frombuffer(sessions[SELLERS[0]].submit(peers, self.manifest, given, {})[1], "<u4"))
        self.assertEqual(int(np.sum(payloads[0] == payloads[1])), 0)

    def test_a_metric_mean_needs_three_sellers_behind_it(self):
        # D0032: like the round itself (D0029), a mean needs three; one or two would give a seller's value.
        vector = flatten(self.manifest, deltas(self.manifest)[SELLERS[0]])
        for with_loss in (1, 2, 3, 5):
            total = np.zeros(vector.size + 4, dtype=np.uint32)
            for i in range(5):
                loss = 2.0 + i if i < with_loss else None
                total = total + encode(vector, {"loss_mean": loss, "grad_norm_mean": None}, CLIP)
            _mean, metrics = decode_sum(total, 5, vector.size)
            self.assertEqual(metrics["loss_count"], with_loss)
            self.assertIsNone(metrics["grad_norm_mean"])
            if with_loss < 3:
                self.assertIsNone(metrics["loss_mean"], with_loss)
            else:
                self.assertAlmostEqual(metrics["loss_mean"], 2.0 + (with_loss - 1) / 2, places=2)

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

    def test_a_payload_that_does_not_match_its_hash_is_refused(self):
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        envelope, payload = sessions[SELLERS[0]].submit(peers, self.manifest, deltas(self.manifest)[SELLERS[0]], {})
        changed = bytearray(payload)
        changed[0] ^= 1  # same length, so only the hash can tell
        self.assertNotEqual(hashlib.sha256(bytes(changed)).hexdigest(), envelope["payload_sha256"])
        self.assertEqual(self.code(rnd.submit, SELLERS[0], envelope, bytes(changed)), "SCHEMA_INVALID")

    def test_a_first_submission_after_the_deadline_finds_the_round_discarded(self):
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        late = sessions[SELLERS[0]].submit(peers, self.manifest, deltas(self.manifest)[SELLERS[0]], {})
        self.clock.now += timedelta(minutes=6)
        self.assertEqual(self.code(rnd.submit, SELLERS[0], *late), "ROUND_DISCARDED")

    def test_a_release_that_cannot_be_registered_leaves_no_metrics(self):
        rnd = self.open()
        sessions, peers = self.keys(rnd)
        given = deltas(self.manifest)

        def refuse(*args, **kwargs):
            raise OSError("registry is read-only")
        self.registry.register = refuse
        for seller in SELLERS[:-1]:
            rnd.submit(seller, *sessions[seller].submit(peers, self.manifest, given[seller], {"loss_mean": 1.0}))
        last = sessions[SELLERS[-1]].submit(peers, self.manifest, given[SELLERS[-1]], {"loss_mean": 1.0})
        with self.assertRaises(OSError):
            rnd.submit(SELLERS[-1], *last)
        self.assertEqual((rnd.metrics, rnd.release), (None, None))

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

    def test_a_low_order_or_padded_key_is_refused_when_it_arrives(self):
        rnd = self.open()
        zero = dict(MaskingSession(SELLERS[0], rnd.round_id).key_message(), public_key="0" * 64)
        self.assertEqual(self.code(rnd.register_key, SELLERS[0], zero), "SCHEMA_INVALID")
        padded = MaskingSession(SELLERS[0], rnd.round_id).key_message()
        padded["public_key"] += "\n"  # would pass the pattern alone and dodge the duplicate check
        self.assertEqual(self.code(rnd.register_key, SELLERS[0], padded), "SCHEMA_INVALID")
        self.assertEqual(rnd.state, "keys")

    def _small_round(self, n):
        # D0029: three sellers are enough. With one, its mask is empty and the release minus the
        # base is its delta; with two, each learns the other's. Three also give a metric mean (D0032).
        given = deltas(self.manifest)
        rnd = self.open(SELLERS[:n], min_clients=1)
        sessions, peers = self.keys(rnd, SELLERS[:n])
        for seller in SELLERS[:n]:
            envelope, payload = sessions[seller].submit(peers, self.manifest, given[seller], {"loss_mean": 1.0})
            ack = rnd.submit(seller, envelope, payload)
        self.assertEqual(ack["disposition"], "aggregated_on_time")
        published, base = self.registry.tensors(rnd.release["model_version"]), dummy.base_tensors(self.manifest)
        for name in published:
            plain = base[name] + np.mean([given[s][name].astype(np.float64) for s in SELLERS[:n]], axis=0)
            self.assertLessEqual(float(np.abs(published[name] - plain).max()), 0.5 / 2 ** FRAC_BITS + 1e-6)
        self.assertEqual(rnd.metrics["loss_count"], n)
        self.assertAlmostEqual(rnd.metrics["loss_mean"], 1.0, places=2)

    def test_three_open_sellers_give_a_round(self):
        self._small_round(3)

    def test_one_or_two_sellers_never_open_a_round(self):
        for n in (1, 2):
            self.assertEqual(self.code(self.open, SELLERS[:n], min_clients=1), "SCHEMA_INVALID", n)

    def test_a_seller_masks_nothing_against_fewer_than_three_peers(self):
        rnd = self.open(SELLERS[:3], min_clients=1)
        sessions, peers = self.keys(rnd, SELLERS[:3])
        two = dict(peers, keys=[k for k in peers["keys"] if k["seller_id"] != SELLERS[2]])
        with self.assertRaises(ContractError) as caught:
            sessions[SELLERS[0]].submit(two, self.manifest, deltas(self.manifest)[SELLERS[0]], {})
        self.assertEqual(caught.exception.code, "SCHEMA_INVALID")

    def test_an_empty_cohort_or_a_wrapping_clip_is_refused(self):
        self.assertEqual(self.code(self.open, ()), "SCHEMA_INVALID")
        self.assertEqual(self.code(self.open, SELLERS[:2], min_clients=3), "SCHEMA_INVALID")  # min_clients holds
        self.assertEqual(self.code(self.open, SELLERS, round_id="round-p9", clip=500.0), "SCHEMA_INVALID")
        # The bound is on the quantized value: rint(c x 2^20) rounds up past 2^31 / 5 here.
        edge = 429496729.55 / 2 ** FRAC_BITS
        self.assertLess(5 * edge * 2 ** FRAC_BITS, 2 ** 31)
        with self.assertRaises(ContractError):
            check_no_wrap(5, edge)

    def test_the_clip_follows_the_round_config(self):
        # D0026: clip = 2 x local_steps x learning_rate; local_steps 0 (no cap) has no bound.
        self.assertEqual(self.code(self.open, local_steps=20), "SCHEMA_INVALID")
        self.assertEqual(self.code(self.open, local_steps=0), "SCHEMA_INVALID")
        self.assertEqual(self.open(local_steps=40).clip, CLIP)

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
