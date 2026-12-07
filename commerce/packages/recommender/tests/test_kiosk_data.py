"""Kiosk cart data of G (kiosk_data.py): hash rules, examples, pair memory, position features.
Synthetic ids only: stores 990101+, items 990001+, orders 990500+."""
from datetime import datetime, timedelta, timezone
import hashlib
import math
import unittest

import numpy as np

from commerce.packages.data_adapters.baskets import LocalBasket, LocalItem
from commerce.packages.recommender import kiosk_data as kd

A, B, C, D = "990001", "990002", "990003", "990004"


def order(oid, items, day, hour=12):
    return kd.KioskOrder(str(oid), tuple(sorted(items)), day, hour)


# o1 (A, B) day 10, o2 (A, B, C) day 12, o3 (A, C) day 12, o4 (A, C) day 13
TOY = [order(990501, [A, B], 10), order(990502, [A, B, C], 12), order(990503, [A, C], 12),
       order(990504, [A, C], 13)]


class HashRules(unittest.TestCase):
    def test_uniform_is_the_sha256_rule(self):
        want = int.from_bytes(hashlib.sha256(b"cart_order:0:990501:990001").digest()[:8], "big") / 2 ** 64
        self.assertEqual(kd.uniform("cart_order", 0, "990501:990001"), want)
        self.assertTrue(0 <= want < 1)

    def test_cart_order_is_fixed_by_the_order_id_only(self):
        items = [A, B, C, D]
        first = kd.cart_order("990501", items)
        self.assertEqual(first, kd.cart_order("990501", list(reversed(items))))
        self.assertEqual(sorted(first), items)
        want = tuple(sorted(items, key=lambda i: (kd.uniform("cart_order", 0, "990501:%s" % i), i)))
        self.assertEqual(first, want)

    def test_cart_length_range(self):
        for n in range(2, 8):
            ks = {kd.cart_length(str(990500 + j), n) for j in range(300)}
            self.assertEqual(ks, set(range(1, min(n - 1, 3) + 1)))
        with self.assertRaises(ValueError):
            kd.cart_length("990501", 1)
        u = kd.uniform("gci_s2_k", 0, "990777")
        self.assertEqual(kd.cart_length("990777", 6), 1 + min(int(u * 3), 2))


class Examples(unittest.TestCase):
    def test_one_example_per_multi_item_order_sorted_by_order_id(self):
        orders = [order(990510, [A, B, C], 3), order(990505, [A], 3), order(990507, [B, D], 1)]
        ex = kd.cart_examples(orders)
        self.assertEqual([e.order_id for e in ex], ["990507", "990510"])
        for e in ex:
            self.assertFalse(set(e.cart) & set(e.answers))
            self.assertEqual(sorted(e.cart + e.answers), list(e.items))
            self.assertEqual(e.cart + e.answers, kd.cart_order(e.order_id, e.items))

    def test_catalog_and_leave_one_order_out(self):
        ts = kd.training_set(TOY, storeco=False)
        self.assertEqual(ts.catalog, (A, C, B))  # pop A 4, C 3, B 2
        np.testing.assert_array_equal(ts.pop, [4, 3, 2])
        k = [e.order_id for e in ts.examples].index("990501")
        np.testing.assert_array_equal(ts.own_order[k], [True, False, True])  # o1 holds A and B
        f0 = np.log(np.maximum(ts.pop - ts.own_order[k], 0) + 0.5)
        np.testing.assert_allclose(f0, np.log([3.5, 3.5, 1.5]))
        self.assertTrue((ts.answers & ts.in_cart).sum() == 0)
        self.assertTrue(((ts.ctx >= 0).sum(1) == ts.in_cart.sum(1)).all())

    def test_readiness(self):
        self.assertFalse(kd.has_cart_examples([order(990501, [A], 1), order(990502, [B], 1)]))
        self.assertFalse(kd.has_cart_examples([]))
        self.assertTrue(kd.has_cart_examples([order(990501, [A], 1), order(990502, [A, B], 1)]))
        self.assertFalse(kd.has_cart_examples([order(990502, [A, B], 1)], catalog=[A]))

    def test_validation_split_is_fixed_and_never_empty(self):
        few = kd.cart_examples([order(990500 + j, [A, B], 1) for j in range(19)])
        self.assertEqual(kd.split_examples("990101", few), (list(range(19)), []))
        many = kd.cart_examples([order(990500 + j, [A, B], 1) for j in range(200)])
        train, val = kd.split_examples("990101", many)
        self.assertEqual((train, val), kd.split_examples("990101", many))
        self.assertTrue(val and train and not set(train) & set(val))
        self.assertEqual(sorted(train + val), list(range(200)))
        for k in val:
            self.assertTrue(kd.is_validation_order("990101", many[k].order_id))
        # a store whose qualifying orders would all be held out trains on all of them
        held = [e for e in many if kd.is_validation_order("990101", e.order_id)]
        while len(held) < 20:
            held = held + held
        self.assertEqual(kd.split_examples("990101", held[:20])[1], [])


class PairMemory(unittest.TestCase):
    def test_counts_and_recency(self):
        c = kd.StoreCounts(TOY, (A, B, C, D), 14, 14.0)
        i = {A: 0, B: 1, C: 2, D: 3}
        self.assertEqual(c.co[i[A], i[A]], 4)
        self.assertEqual(c.co[i[A], i[B]], 2)
        self.assertEqual(c.co[i[A], i[C]], 3)
        self.assertEqual(c.co[i[B], i[C]], 1)
        self.assertEqual(c.pop[i[D]], 0)
        w = {10: 0.5 ** (3 / 14), 12: 0.5 ** (1 / 14), 13: 1.0}
        self.assertAlmostEqual(c.co_w[i[A], i[B]], w[10] + w[12], places=12)
        self.assertAlmostEqual(c.pop_w[i[A]], w[10] + 2 * w[12] + w[13], places=12)
        early = kd.StoreCounts(TOY, (A, B, C, D), 12, 14.0)  # orders before day 12 only
        self.assertEqual(early.co[i[A], i[A]], 1)
        self.assertEqual(early.n_orders, 1)

    def test_features(self):
        c = kd.StoreCounts(TOY, (A, B, C, D), 14, 14.0)
        f_co, f_rec = kd.storeco_features(c, [0], [1, 2, 3, -1], 0.03)
        np.testing.assert_allclose(f_co, np.log([2 / 9 + 0.03, 3 / 9 + 0.03, 0.03, 0.03]), rtol=1e-12)
        self.assertEqual(f_rec[2], math.log(0.03))  # D was never bought with A
        f_co, f_rec = kd.storeco_features(c, [], [0, 1], 0.03)
        np.testing.assert_array_equal(f_co, [math.log(0.03)] * 2)
        np.testing.assert_array_equal(f_rec, [math.log(0.03)] * 2)
        two, _ = kd.storeco_features(c, [0, 1], [2], 0.03)  # cart A, B -> C: 3/9 + 1/7
        self.assertAlmostEqual(two[0], math.log(3 / 9 + 1 / 7 + 0.03), places=12)

    def test_causal_sums_see_only_earlier_days(self):
        orders = TOY + [order(990505, [B, C], 13), order(990506, [A, B], 15), order(990507, [B, C, D], 15)]
        ts = kd.training_set(orders)
        cat = ts.catalog
        for k, e in enumerate(ts.examples):
            counts = kd.StoreCounts(orders, cat, e.day, 14.0)
            cart = [cat.index(i) for i in e.cart]
            want_co = (counts.co[cart] / (counts.pop[cart] + 5)[:, None]).sum(0)
            want_rec = (counts.co_w[cart] / (counts.pop_w[cart] + 5)[:, None]).sum(0)
            np.testing.assert_allclose(ts.co[k], want_co, rtol=1e-6, atol=1e-7)
            np.testing.assert_allclose(ts.rec[k], want_rec, rtol=1e-6, atol=1e-7)
        self.assertEqual(ts.co.dtype, np.float32)
        # more orders on or after an example's day change nothing for it
        later = orders + [order(990508, [A, B, C, D], 15)]
        co2, rec2 = kd.causal_pair_sums(later, cat, ts.examples, 14.0)
        first = [k for k, e in enumerate(ts.examples) if e.day <= 15]
        np.testing.assert_array_equal(co2[first], ts.co[first])
        np.testing.assert_array_equal(rec2[first], ts.rec[first])


class Position(unittest.TestCase):
    def test_eight_features_by_hand(self):
        # o1 {A} 8h morning, o2 {A, B} 12h lunch, o3 {B} 12h lunch, o4 {A, B, C} 18h dinner
        orders = [order(990501, [A], 1, 8), order(990502, [A, B], 1, 12), order(990503, [B], 2, 12),
                  order(990504, [A, B, C], 2, 18)]
        raw, sold = kd.position_raw(orders, (A, B, C, D))
        self.assertEqual(raw.dtype, np.float32)
        np.testing.assert_array_equal(sold, [True, True, True, False])
        np.testing.assert_array_equal(raw[3], np.zeros(8))
        # pop_pct: n = 3, 3, 1 -> ranks 2.5, 2.5, 1 among 3 sold items
        np.testing.assert_allclose(raw[:3, 0], [2 / 3, 2 / 3, 1 / 6], rtol=1e-6)
        p = np.array([2, 3, 1, 2, 1]) / 9  # (orders per daypart + 1) / (4 + 5)
        idp_a = np.array([1, 1, 0, 1, 0])
        np.testing.assert_allclose(raw[0, 1:6], np.log(((idp_a + 10 * p) / 13) / p), rtol=1e-6)
        s = 2.5 / 5  # (2 solo orders + 0.5) / (4 + 1)
        logit = lambda x: math.log(x / (1 - x))
        self.assertAlmostEqual(float(raw[2, 6]), logit((0 + 10 * s) / 11) - logit(s), places=6)
        mu = 7 / 4
        self.assertAlmostEqual(float(raw[0, 7]), math.log(((6 + 10 * mu) / 13) / mu), places=6)
        self.assertAlmostEqual(float(raw[2, 7]), math.log(((3 + 10 * mu) / 11) / mu), places=6)

    def test_dayparts(self):
        self.assertEqual([kd.daypart(h) for h in (0, 10, 11, 13, 14, 16, 17, 20, 21, 23)],
                         [0, 0, 1, 1, 2, 2, 3, 3, 4, 4])

    def test_scaler(self):
        rows = np.array([[1, 2, 5, 0, 0, 0, 0, 0], [3, 2, 7, 0, 0, 0, 0, 0]], np.float32)
        sc = kd.PositionScaler.fit(rows)
        np.testing.assert_allclose(sc.mean[:3], [2, 2, 6])
        np.testing.assert_allclose(sc.std[:3], [1, 0, 1])
        out = sc.apply(rows, sold=np.array([True, False]))
        np.testing.assert_allclose(out[0, :3], [-1, 0, -1])  # the constant column is 0
        np.testing.assert_array_equal(out[1], np.zeros(8))  # unsold -> 0
        n, s, ss = kd.PositionScaler.sums(rows)
        np.testing.assert_allclose(np.sqrt(ss / n - (s / n) ** 2), sc.std)


class Converter(unittest.TestCase):
    def basket(self, bid, items, when, kind="absolute"):
        return LocalBasket("live", "990101", "platform_seller", "", bid, "x", kind, when, None,
                           tuple(LocalItem(i, 1) for i in sorted(items)))

    def test_kst_day_and_hour_and_dropped_lines(self):
        when = datetime(2026, 1, 1, 15, 30, tzinfo=timezone.utc)  # 00:30 on Jan 2 in Korea
        out = kd.orders_from_baskets([self.basket("990501", [A, B, D], when),
                                      self.basket("990502", [D], when + timedelta(hours=1))], known_items=[A, B])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0], kd.KioskOrder("990501", (A, B), datetime(2026, 1, 2).toordinal(), 0))

    def test_relative_time_is_refused(self):
        with self.assertRaises(ValueError):
            kd.orders_from_baskets([self.basket("990501", [A], 12.0, "relative_day")])


if __name__ == "__main__":
    unittest.main()
