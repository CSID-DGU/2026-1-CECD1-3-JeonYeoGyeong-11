"""The kiosk lab runner (evaluation/kiosk_lab.py): cohort, discarded rounds, output and its separation
from releases. Synthetic stores only (ids >= 990000), hash stand-in name vectors, CPU."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

import torch

from commerce.evaluation import kiosk_lab
from commerce.evaluation.release_bundle import bundle
from commerce.packages.recommender import kiosk_data as kd, kiosk_g as kg

SMALL = replace(kg.KioskConfig(), d_text=16)


class Lab(unittest.TestCase):
    def setUp(self):
        self.stores = kiosk_lab.synthetic_stores(3, seed=0, days=20)
        self.train_end = (kiosk_lab.SYNTH_BASE.toordinal() + 15)
        self.encode = kiosk_lab.hash_encoder(16)

    def test_synthetic_ids_are_outside_raw_ranges(self):
        for store, info in self.stores.items():
            self.assertGreaterEqual(int(store.split("-")[-1]), 990000)
            self.assertTrue(all(int(i.split("-")[-1]) >= 990000 for i in info["items"]))
            self.assertTrue(all(int(o.order_id.split("-")[-1]) >= 990500 for o in info["orders"]))

    def test_a_store_without_cart_examples_is_not_in_the_cohort(self):
        lone = "syn-s-990199"
        self.stores[lone] = {"items": ("syn-p-990901",), "texts": {"syn-p-990901": "tea"},
                             "orders": [kd.KioskOrder("syn-o-990999", ("syn-p-990901",), self.train_end - 1, 9)]}
        blocks, scaler, cohort = kiosk_lab.build_blocks(self.stores, self.train_end, self.encode, SMALL, "cpu")
        self.assertNotIn(lone, cohort)
        self.assertEqual(sorted(blocks), cohort)
        self.assertEqual(len(cohort), 3)

    def test_a_discarded_round_leaves_the_global_state(self):
        blocks, scaler, _ = kiosk_lab.build_blocks(self.stores, self.train_end, self.encode, SMALL, "cpu")
        model = kg.build_model(SMALL, scaler=scaler)
        start = kg.shared_state(model)
        first = sorted(blocks)[0]
        blocks[first] = blocks[first].take([])  # a member that cannot complete
        glob, discarded, history = kiosk_lab.run_rounds(model, blocks, 2, batch_size=32,
                                                        seed_of=lambda s, r: 0, log=None)
        self.assertEqual(discarded, 2)
        self.assertTrue(all(torch.equal(glob[k], v) for k, v in start.items()))
        self.assertEqual([h["kept"] for h in history], [False, False])

    def test_round_mean_is_uniform(self):
        blocks, scaler, _ = kiosk_lab.build_blocks(self.stores, self.train_end, self.encode, SMALL, "cpu")
        model = kg.build_model(SMALL, scaler=scaler)
        start = kg.shared_state(model)
        deltas = [kg.train_store(model, start, blocks[s], batch_size=32, seed=kiosk_lab.client_seed(s, 0, 0))[0]
                  for s in sorted(blocks)]
        glob, _, _ = kiosk_lab.run_rounds(model, blocks, 1, batch_size=32, log=None, start_state=start,
                                          seed_of=lambda s, r: kiosk_lab.client_seed(s, 0, r))
        for k in start:
            want = start[k] + torch.stack([d[k] for d in deltas]).double().mean(0).float()
            torch.testing.assert_close(glob[k], want, rtol=0, atol=1e-7)

    def test_eval_queries_follow_the_research_cart_lengths(self):
        items = ("syn-p-990001", "syn-p-990002", "syn-p-990003", "syn-p-990004", "syn-p-990005")
        orders = [kd.KioskOrder("syn-o-990902", items[:4], 1, 12),
                  kd.KioskOrder("syn-o-990901", items[:2], 1, 12),
                  kd.KioskOrder("syn-o-990903", ("syn-p-990001", "syn-p-990999"), 1, 12),  # one item off the menu
                  kd.KioskOrder("syn-o-990904", items, 1, 12)]
        queries = kiosk_lab.eval_queries(orders, items)
        self.assertEqual([q[0] for q in queries],
                         ["syn-o-990901:k1", "syn-o-990902:k1", "syn-o-990902:k2", "syn-o-990902:k3",
                          "syn-o-990904:k1", "syn-o-990904:k2", "syn-o-990904:k3"])
        by_order = {o.order_id: o for o in orders}
        for qid, cart, answers in queries:
            order_id, k = qid.split(":k")
            seq = kd.cart_order(order_id, by_order[order_id].items)
            self.assertEqual(cart, seq[:int(k)])
            self.assertEqual(answers, seq[int(k):])

    def test_arm_f_is_labelled_apart_from_v3(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = kiosk_lab.main(["--data", "synthetic", "--stores", "2", "--rounds", "1", "--encoder", "hash",
                                  "--arm", "F", "--device", "cpu", "--threads", "1", "--quiet", "--out-dir", tmp])
            record = json.loads((Path(out) / "record.json").read_text(encoding="utf-8"))
            saved = torch.load(Path(out) / "kiosk_weights.pt", weights_only=True)
            for meta in (record, saved):
                self.assertEqual(meta["architecture"], "kiosk.S2_F.lab")
                self.assertFalse(meta["config"]["storeco"])
            self.assertNotIn("kiosk.S2_F.lab", [c.architecture_version for c in kg.KIOSK_ARCHITECTURES.values()])
            self.assertEqual(tuple(saved["final_round_shared"]["prior_w"].shape), (1,))

    def test_run_writes_labelled_record_and_no_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = kiosk_lab.main(["--data", "synthetic", "--stores", "3", "--rounds", "1", "--encoder", "hash",
                                  "--device", "cpu", "--threads", "1", "--quiet", "--out-dir", tmp])
            self.assertEqual(sorted(p.name for p in Path(out).iterdir()), ["kiosk_weights.pt", "record.json"])
            record = json.loads((Path(out) / "record.json").read_text(encoding="utf-8"))
            self.assertIn("비보호 FL 시뮬레이션", record["mode"])
            self.assertIn("pilot / exploratory", record["labels"])
            self.assertEqual(record["architecture"], "kiosk.S2_G.v1")
            self.assertEqual(set(record["metrics"]), {"G", "store popularity", "prior only (no network)"})
            saved = torch.load(Path(out) / "kiosk_weights.pt", weights_only=True)
            self.assertEqual(saved["architecture"], "kiosk.S2_G.v1")
            self.assertTrue(saved["config"]["storeco"])
            self.assertEqual(tuple(saved["final_round_shared"]["prior_w"].shape), (3,))
            self.assertIn("pos_scaler.mean", saved["final_round_shared"])
            # release_bundle reads only the D0022 variants' shared_weights.pt: no v3 release from here
            with self.assertRaises((FileNotFoundError, SystemExit, KeyError)):
                bundle(Path(out), Path(tmp) / "release", "x", "0" * 64)
            self.assertFalse((Path(tmp) / "release").exists())


if __name__ == "__main__":
    unittest.main()
