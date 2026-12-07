"""The kiosk model G (kiosk_g.py): structure, loss, cold batches, the client round, serving scores.
Synthetic ids only (stores 990101+, items 990001+, orders 990500+)."""
from dataclasses import replace
import math
import unittest
from unittest import mock

import numpy as np
import torch
import torch.nn.functional as F

from commerce.packages.recommender import kiosk_data as kd, kiosk_g as kg

SMALL = replace(kg.KioskConfig(), d_text=16)
ITEMS = tuple(str(990001 + k) for k in range(7))


def toy_orders(seed=0, n=60):
    rng = np.random.default_rng(seed)
    out = []
    for j in range(n):
        size = int(rng.integers(1, 5))
        items = sorted(set(rng.choice(ITEMS[:6], size=size).tolist()))
        out.append(kd.KioskOrder(str(990500 + j), tuple(items), 100 + int(rng.integers(0, 20)),
                                 int(rng.integers(0, 24))))
    return out


def z_of(items, d=16):
    g = np.random.default_rng(1)
    v = g.standard_normal((len(ITEMS), d)).astype(np.float32)
    return v[[ITEMS.index(i) for i in items]]


def setup_block(config=SMALL, orders=None):
    orders = orders or toy_orders()
    ts = kd.training_set(orders, storeco=config.storeco)
    scaler = kd.PositionScaler.fit(ts.position_raw)
    model = kg.build_model(config, seed=0, scaler=scaler)
    return model, kg.make_block(ts, z_of(ts.catalog, config.d_text), scaler, storeco=config.storeco), ts, scaler


def store_state(orders, scaler, cutoff=120):
    raw, sold = kd.position_raw([o for o in orders if o.day < cutoff], ITEMS)
    return kg.StoreState(ITEMS, z_of(ITEMS), scaler.apply(raw, sold), kd.StoreCounts(orders, ITEMS, cutoff, 14.0))


class Structure(unittest.TestCase):
    def test_registry_and_shared_state(self):
        self.assertEqual(kg.KIOSK_ARCHITECTURES[3].architecture_version, "kiosk.S2_G.v1")
        self.assertEqual(kg.KIOSK_ARCHITECTURES[3].d_text, 384)
        model = kg.build_model(SMALL)
        keys = list(model.state_dict())
        self.assertEqual(keys[0], "prior_w")
        self.assertEqual(keys[-2:], ["pos_scaler.mean", "pos_scaler.std"])
        groups = {k.split(".")[0] for k in keys}
        self.assertEqual(groups, {"prior_w", "position", "sequence", "query_proj", "scorer", "text_proj", "pos_scaler"})
        self.assertEqual(model.state_dict()["text_proj.weight"].shape, (128, 16 + 8))
        self.assertEqual(model.state_dict()["position.weight"].shape, (50, 128))
        self.assertEqual(model.prior_w.shape, (3,))
        self.assertEqual(kg.build_model(replace(SMALL, storeco=False)).prior_w.shape, (1,))
        names = kg.tensor_names(model)
        self.assertEqual(names["pos_scaler.mean"], "shared.pos_scaler_mean")
        self.assertEqual(names["prior_w"], "shared.prior_w")
        self.assertFalse(any(b.requires_grad for b in model.buffers()))
        # one seed, one initial network, whatever the scaler
        other = kg.build_model(SMALL, scaler=kd.PositionScaler(np.ones(8), np.full(8, 2.0)))
        self.assertTrue(all(torch.equal(v, other.state_dict()[k]) for k, v in model.state_dict().items()
                            if not k.startswith("pos_scaler")))

    def test_config_checks(self):
        for bad in ({"co_eps": 0.0}, {"co_eps": 1.0}, {"cold_combo": 1.0}, {"cold": -0.1}, {"co_beta": 4.0}):
            with self.assertRaises(ValueError):
                replace(SMALL, **bad)

    def test_v3_is_the_kiosk_cart_service_architecture(self):
        from commerce.packages.recommender import serving
        self.assertIs(serving.SERVICE_ARCHITECTURES[3], kg.KIOSK_ARCHITECTURES[3])
        self.assertEqual(serving.VARIANT_OF_ARCHITECTURE[3], kg.KIOSK_VARIANT)
        self.assertEqual(kg.KIOSK_VARIANT, "kiosk_cart")
        arch = serving.architecture_for("kiosk_cart")
        self.assertTrue(arch.kiosk)
        self.assertEqual((arch.version, serving.task_kind(arch.config)), (3, "add_to_cart"))
        self.assertEqual(serving.task_kind(serving.SERVICE_ARCHITECTURES[1]), "next_purchase")
        self.assertTrue(serving.preprocessing_for(arch.config).startswith(kd.KIOSK_FEATURES_VERSION + "+"))
        # a kiosk config never serves a next-purchase variant, nor the other way round
        with self.assertRaises(ValueError):
            serving.architecture_for("text_only", {1: kg.KIOSK_ARCHITECTURES[3]}, {1: "text_only"})
        with self.assertRaises(ValueError):
            serving.architecture_for("kiosk_cart", {3: serving.SERVICE_ARCHITECTURES[1]}, {3: "kiosk_cart"})
        model = serving.build_model(SMALL)
        self.assertIsInstance(model, kg.KioskG)
        tensors = serving.shared_tensors(model)
        self.assertEqual(list(tensors), list(kg.tensor_names(model).values()))
        other = serving.build_model(SMALL, seed=5)
        serving.load_shared(other, tensors)
        self.assertTrue(all(torch.equal(v, model.state_dict()[k]) for k, v in other.state_dict().items()))


class Network(unittest.TestCase):
    def setUp(self):
        self.model, self.block, self.ts, self.scaler = setup_block()

    def test_empty_cart_gives_zero_query(self):
        e = self.model.item_vectors(self.block.feats)
        q = self.model.encode(e, torch.tensor([[-1, -1, -1], [-1, 0, 1]]))
        self.assertTrue(torch.equal(q[0], torch.zeros(128)))
        self.assertGreater(float(q[1].abs().sum()), 0)

    def test_width_invariance(self):
        with torch.no_grad():
            e = self.model.item_vectors(self.block.feats)
            for cart in ([2], [0, 3], [1, 4, 2]):
                wide = torch.tensor([[-1] * (5 - len(cart)) + cart])
                narrow = torch.tensor([cart])
                torch.testing.assert_close(self.model.encode(e, wide), self.model.encode(e, narrow),
                                           rtol=0, atol=1e-6)

    def test_too_wide_cart_is_refused(self):
        e = self.model.item_vectors(self.block.feats)
        with self.assertRaises(ValueError):
            self.model.encode(e, torch.zeros((1, 51), dtype=torch.long))


class Loss(unittest.TestCase):
    def setUp(self):
        self.model, self.block, self.ts, self.scaler = setup_block()
        self.model.eval()

    def test_hand_computed_loss_on_three_items(self):
        model = kg.build_model(SMALL)
        with torch.no_grad():
            model.scorer.weight.zero_()  # neural part 0: z is the prior term alone
            model.prior_w.copy_(torch.tensor([1.0, 0.5, 2.0]))
        block = kg.Block(feats=torch.zeros(3, 24), ctx=torch.tensor([[-1, -1, 0]]),
                         answers=torch.tensor([[False, True, True]]), in_cart=torch.tensor([[True, False, False]]),
                         own_order=torch.tensor([[True, True, True]]), pop=torch.tensor([4.0, 3.0, 1.0]),
                         co=torch.tensor([[0.0, 0.2, 0.0]]), rec=torch.tensor([[0.0, 0.1, 0.05]]))
        loss = kg.cart_loss(model, block, torch.tensor([0])).detach()
        eps = 0.03
        z = [math.log(p - 1 + 0.5) + 0.5 * math.log(c + eps) + 2 * math.log(r + eps)
             for p, c, r in ((4, 0, 0), (3, 0.2, 0.1), (1, 0, 0.05))]
        # each answer against itself only: the cart and the other answer are masked
        want = (math.log1p(math.exp(-1e9 - z[1])) + math.log1p(math.exp(-1e9 - z[2]))) / 2
        self.assertAlmostEqual(float(loss), want, places=6)
        self.assertEqual(float(loss), 0.0)  # fully masked rows give 0, never NaN
        # with a third answerless candidate in the softmax
        block2 = kg.Block(feats=torch.zeros(3, 24), ctx=torch.tensor([[-1, -1, 0]]),
                          answers=torch.tensor([[False, True, False]]), in_cart=torch.tensor([[True, False, False]]),
                          own_order=torch.tensor([[True, True, False]]), pop=torch.tensor([4.0, 3.0, 1.0]),
                          co=torch.tensor([[0.0, 0.2, 0.0]]), rec=torch.tensor([[0.0, 0.1, 0.05]]))
        z3 = math.log(1 + 0.5) + 0.5 * math.log(eps) + 2 * math.log(0.05 + eps)
        want = math.log1p(math.exp(z3 - z[1]))
        self.assertAlmostEqual(float(kg.cart_loss(model, block2, torch.tensor([0])).detach()), want, places=5)

    def test_cold_batch_zeroes_position_and_drops_the_prior(self):
        idx = torch.arange(min(20, self.block.n))
        cold = kg.cart_loss(self.model, self.block, idx, cold=True)
        feats = self.block.feats.clone()
        feats[:, -8:] = 0
        e = self.model.item_vectors(feats)
        z = self.model.scores(self.model.encode(e, self.block.ctx[idx]), e)
        P, K = self.block.answers[idx], self.block.in_cart[idx]
        lse = torch.logsumexp(z.masked_fill(P | K, -1e9), 1, keepdim=True)
        want = (F.softplus(lse - z) * P).sum() / P.sum()
        torch.testing.assert_close(cold, want)
        changed = replace(self.block, pop=self.block.pop * 7, co=self.block.co + 1, rec=self.block.rec * 0)
        torch.testing.assert_close(kg.cart_loss(self.model, changed, idx, cold=True), cold)

    def test_cold_combo_masks_whole_examples(self):
        idx = torch.arange(min(20, self.block.n))
        hidden = kg.cart_loss(self.model, self.block, idx, combo_keep=torch.zeros(len(idx)))
        no_memory = replace(self.block, co=torch.zeros_like(self.block.co), rec=torch.zeros_like(self.block.rec))
        torch.testing.assert_close(hidden, kg.cart_loss(self.model, no_memory, idx))
        kept = kg.cart_loss(self.model, self.block, idx, combo_keep=torch.ones(len(idx)))
        torch.testing.assert_close(kept, kg.cart_loss(self.model, self.block, idx))
        keep = torch.tensor([1.0, 0.0] * (len(idx) // 2) + [1.0] * (len(idx) % 2))
        part = replace(self.block, co=self.block.co.clone(), rec=self.block.rec.clone())
        part.co[idx[keep == 0]] = 0
        part.rec[idx[keep == 0]] = 0
        torch.testing.assert_close(kg.cart_loss(self.model, self.block, idx, combo_keep=keep),
                                   kg.cart_loss(self.model, part, idx))

    def test_draw_order_cold_then_network_then_combo(self):
        self.model.train()
        idx = torch.arange(min(30, self.block.n))
        for seed in range(6):
            torch.manual_seed(seed)
            got = kg.g_loss(self.model, self.block, idx)
            torch.manual_seed(seed)
            cold = bool(torch.rand(()) < 0.5)
            want = kg.cart_loss(self.model, self.block, idx, cold=cold, cold_combo=0.6)
            torch.testing.assert_close(got, want)
        calls = []
        real = torch.rand
        with mock.patch("torch.rand", side_effect=lambda *a, **k: calls.append(a) or real(*a, **k)):
            torch.manual_seed(1)
            kg.cart_loss(self.model, self.block, idx, cold=False, cold_combo=0.6)
            kg.cart_loss(self.model, self.block, idx, cold=True, cold_combo=0.6)
            kg.cart_loss(self.model, replace(self.block), idx, cold=False, cold_combo=0.0)
        self.assertEqual(calls, [(len(idx),)])  # one combo draw, only in the non-cold batch with cold_combo


class Round(unittest.TestCase):
    def setUp(self):
        self.model, self.block, self.ts, self.scaler = setup_block()

    def test_optimizer_groups(self):
        opt, params = kg.optimizer(self.model, 1e-3)
        self.assertEqual(opt.param_groups[0]["weight_decay"], 0.01)
        self.assertEqual(opt.param_groups[1]["weight_decay"], 0.0)
        self.assertEqual(opt.param_groups[1]["params"], [self.model.prior_w])
        self.assertEqual(len(params), len(list(self.model.parameters())))

    def test_delta_steps_clip_and_fixed_scaler(self):
        start = kg.shared_state(self.model)
        real = torch.nn.utils.clip_grad_norm_
        with mock.patch("torch.nn.utils.clip_grad_norm_", side_effect=real) as clip:
            delta, log = kg.train_store(self.model, start, self.block, epochs=2, batch_size=16, lr=1e-3, seed=3)
        self.assertEqual(log.steps, math.ceil(self.block.n / 16) * 2)
        self.assertEqual(clip.call_count, log.steps)
        self.assertEqual(clip.call_args.args[1], 1.0)
        self.assertTrue(torch.equal(delta["pos_scaler.mean"], torch.zeros(8)))
        self.assertTrue(torch.equal(delta["pos_scaler.std"], torch.zeros(8)))
        for k, v in delta.items():
            self.assertEqual(v.device.type, "cpu")
            if not k.startswith("pos_scaler"):
                self.assertGreater(float(v.abs().max()), 0, k)
        again, _ = kg.train_store(self.model, start, self.block, epochs=2, batch_size=16, lr=1e-3, seed=3)
        self.assertTrue(all(torch.equal(again[k], delta[k]) for k in delta))  # deterministic per seed
        capped, log = kg.train_store(self.model, start, self.block, batch_size=16, seed=3, steps=3)
        self.assertEqual(log.steps, 3)

    def test_every_shared_group_gets_a_gradient(self):
        self.model.train()
        self.model.zero_grad()
        kg.cart_loss(self.model, self.block, torch.arange(self.block.n)).backward()
        for name, p in self.model.named_parameters():
            self.assertIsNotNone(p.grad, name)
            self.assertGreater(float(p.grad.abs().sum()), 0, name)

    def test_validation_loss(self):
        self.assertIsNone(kg.validation_loss(self.model, self.block.take([])))
        val = kg.validation_loss(self.model, self.block.take(range(10)))
        self.assertTrue(math.isfinite(val))
        self.assertEqual(val, kg.validation_loss(self.model, self.block.take(range(10))))


class Serving(unittest.TestCase):
    def setUp(self):
        self.orders = toy_orders()
        self.model, self.block, self.ts, self.scaler = setup_block(orders=self.orders)
        kg.train_store(self.model, kg.shared_state(self.model), self.block, seed=1)
        self.state = store_state(self.orders, self.scaler)

    def test_cart_rules(self):
        idx = kg.cart_indices(self.state, [ITEMS[2], "999999", ITEMS[2], ITEMS[0]], 50)
        self.assertEqual(idx, [2, 0])
        long = kg.cart_indices(self.state, list(ITEMS) * 10, 3)
        self.assertEqual(long, [4, 5, 6])  # the last 3 distinct known items
        cands, scores = kg.score_cart(self.model, self.state, [ITEMS[1]])
        self.assertNotIn(ITEMS[1], cands)
        self.assertEqual(len(cands), len(ITEMS) - 1)
        self.assertEqual(scores.dtype, np.float64)

    def test_training_code_scores_equal_serving_scores(self):
        carts = [[], [ITEMS[0]], [ITEMS[3], ITEMS[1]], [ITEMS[4], ITEMS[0], ITEMS[2]], list(ITEMS[:4]),
                 ["999999", ITEMS[5]]]
        many = kg.score_many(self.model, self.state, carts)
        for cart, got in zip(carts, many):
            _, one = kg.score_cart(self.model, self.state, cart)
            np.testing.assert_allclose(got, one, rtol=0, atol=1e-6)

    def test_store_without_orders_scores_by_name_and_cart(self):
        empty = kg.StoreState(ITEMS, z_of(ITEMS), np.zeros((len(ITEMS), 8), np.float32),
                              kd.StoreCounts([], ITEMS, 120, 14.0))
        cands, scores = kg.score_cart(self.model, empty, [ITEMS[0]])
        _, prior = kg.score_cart(self.model, empty, [ITEMS[0]], neural=False)
        self.assertEqual(len(set(prior.round(12))), 1)  # the prior is one constant
        self.assertGreater(len(set(scores.round(9))), 1)  # the network still orders the items
        _, nothing = kg.score_cart(self.model, empty, [])
        self.assertEqual(len(set(nothing.round(12))), 1)

    def test_ranking_ties_by_item_id(self):
        self.assertEqual(kg.ranking(["990003", "990001", "990002"], np.array([1.0, 1.0, 2.0])),
                         [("990002", 2.0), ("990001", 1.0), ("990003", 1.0)])

    def test_prior_matches_the_store_counts(self):
        cart = [ITEMS[0], ITEMS[1]]
        _, prior = kg.score_cart(self.model, self.state, cart, neural=False)
        w = self.model.prior_w.detach().double().numpy()
        cand = np.arange(2, len(ITEMS))
        f_co, f_rec = kd.storeco_features(self.state.counts, [0, 1], cand, 0.03)
        want = w[0] * np.log(self.state.counts.pop[cand] + 0.5) + w[1] * f_co + w[2] * f_rec
        np.testing.assert_allclose(prior, want, rtol=1e-12)


if __name__ == "__main__":
    unittest.main()
