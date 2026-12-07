"""The kiosk cart model G (architecture_version 3, kiosk_cart) inside the seller runtime (OQ24, model.md §9).

A tiny synthetic store: the fake frozen encoder of test_seller_runtime, a shrunken G and
hand-made orders over items item-01..item-20 (no raw IDs). The serving and training paths
must equal kiosk_data/kiosk_g run directly on the same ledger (model-lab.md §6.8), the
buyer field must never matter, and a store without orders still gets G scores (D0038).
"""
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest import mock

import numpy as np
import torch

from commerce.packages.contracts.errors import ContractError
from commerce.packages.contracts.ids import manifest_hash, purchase_event_id
from commerce.packages.contracts.ports import TrainingReadiness
from commerce.packages.data_adapters.baskets import basket_from_event
from commerce.packages.data_adapters.text import EmptyProductText, catalog_item_text
from commerce.packages.data_adapters.validation import check_payload
from commerce.packages.recommender import kiosk_data as kd, kiosk_g as kg, seller_runtime
from commerce.packages.recommender.seller_runtime import (
    FALLBACK_MODEL_VERSION, KIOSK, SellerRuntime, planned_steps, round_train_seed,
)
from commerce.packages.recommender.serving import build_model, canonical_npz, load_shared, shared_tensors
from commerce.packages.recommender.tests.test_seller_runtime import (
    D_TEXT, SELLER, TINY, FakeText, event, iso, item, request,
)

TINY_G = replace(kg.KioskConfig(), d_text=D_TEXT, d_model=16, n_heads=2, d_ffn=32, max_items=6)
ARCHS = {**TINY, 3: TINY_G}
N_MENU = 20
START = datetime(2026, 9, 1, 3, 0, tzinfo=timezone.utc)  # 12:00 KST
AS_OF = START + timedelta(days=30)
SCALER = kd.PositionScaler(np.linspace(-0.5, 0.5, kd.N_POSITION), np.linspace(0.5, 2.0, kd.N_POSITION))


def menu(i: int) -> str:
    return "item-%02d" % i


def v2_event(basket: str, when: datetime, items) -> dict:
    return {"schema_version": "purchase_event.v2", "seller_id": SELLER, "source": "live",
            "seller_partition": "platform_seller", "basket_id_local": basket,
            "purchase_event_id": purchase_event_id(SELLER, "live", basket),
            "time": {"kind": "absolute", "value": iso(when)}, "order_rank": None,
            "items": [{"item_id_local": menu(i), "quantity_observed": 1} for i in sorted(set(items))]}


def orders(n=60, seed=0, customers=("guest-990001", "guest-990002", "guest-990003")) -> list[dict]:
    """Store orders over 25 days: items 1 and 2 often together, half v1 (a guest buyer), half v2."""
    rng = random.Random(seed)
    out = []
    for k in range(n):
        when = START + timedelta(days=k * 25 // n, hours=rng.randrange(0, 10))
        items = rng.sample(range(1, 13), rng.randrange(1, 4))
        if k % 3 == 0:
            items += [1, 2]
        basket = "o-%03d" % k
        if k % 2:
            out.append(event(customers[k % len(customers)], basket, when, items))
        else:
            out.append(v2_event(basket, when, items))
    return out


def without_text(item_id: str):
    """The runtime finds no product text for item_id (an item it can list but never encode)."""
    real = seller_runtime.catalog_item_text

    def text(payload):
        if payload["item_id_local"] == item_id:
            raise EmptyProductText("no text")
        return real(payload)
    return mock.patch.object(seller_runtime, "catalog_item_text", text)


def cart_request(cart, as_of=AS_OF, candidates=None, top_n=None, seller=SELLER) -> dict:
    return {"schema_version": "recommendation_request.v2", "seller_id": seller, "as_of": iso(as_of),
            "cart_item_ids": [menu(i) if isinstance(i, int) else i for i in cart],
            "candidate_item_ids": candidates, "top_n": top_n}


def kiosk_release(runtime: SellerRuntime, version: str, seed=0) -> tuple:
    manifest = runtime.get_shared_manifest(model_variant=KIOSK)
    tensors = shared_tensors(kg.build_model(TINY_G, seed=seed, scaler=SCALER))
    # a trained-looking prior: w0, w1, w2 not all 1
    tensors["shared.prior_w"] = np.array([0.7, 1.3, 0.4], dtype=np.float32)
    data = canonical_npz(tensors, [t["name"] for t in manifest["tensors"]])
    release = {"schema_version": "model_release.v1", "model_version": version,
               "manifest_hash": manifest["manifest_hash"], "weights_sha256": hashlib.sha256(data).hexdigest(),
               "weights_size_bytes": len(data)}
    return release, manifest, tensors


def kiosk_round(runtime: SellerRuntime, **overrides) -> dict:
    manifest = runtime.get_shared_manifest(model_variant=KIOSK)
    config = {"schema_version": "round_config.v1", "round_id": "round-0001",
              "model_version": runtime._handles[KIOSK].model_version, "manifest_hash": manifest["manifest_hash"],
              "architecture_version": 3, "min_clients": 1, "deadline": "2026-10-10T00:00:00Z",
              "local_steps": 5, "max_local_epochs": 2, "n_neg": 1, "batch_size": 8, "learning_rate": 0.01,
              "seed": 7}
    config.update(overrides)
    return config


def direct_state(events, as_of, tensors, text, installed=None) -> tuple[kg.KioskG, kg.StoreState]:
    """The lab path: kiosk_data and kiosk_g on the same ledger, without the runtime. Position rows
    count the days before the install day (installed, as_of by default), store counts the days
    before as_of's KST day (kiosk_lab.evaluate: position fixed at train_end, counts per day)."""
    model = build_model(TINY_G)
    load_shared(model, tensors)
    items = tuple(menu(i) for i in range(1, N_MENU + 1))
    cutoff = kd.kst_time(as_of).date().toordinal()
    install_day = kd.kst_time(installed or as_of).date().toordinal()
    ledger = kd.orders_from_ledger([basket_from_event(e) for e in events], items)
    raw, sold = kd.position_raw([o for o in ledger if o.day < install_day], items)
    z = text.encode([catalog_item_text(item(i)) for i in range(1, N_MENU + 1)])
    counts = kd.StoreCounts([o for o in ledger if o.day < cutoff], items, cutoff, TINY_G.co_half_life)
    return model, kg.StoreState(items, z, model.scaler().apply(raw, sold), counts)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.text = FakeText()
        self.now = AS_OF  # the runtime's clock: install day and warm-up
        self.runtime = self.open()

    def tearDown(self):
        self.runtime.close()
        self.tmp.cleanup()

    def open(self, root=None, **kwargs) -> SellerRuntime:
        root = root or self.root
        kwargs.setdefault("clock", lambda: self.now)
        return SellerRuntime(SELLER, root / "features.sqlite", root / "models", text=self.text,
                             architectures=ARCHS, **kwargs)

    def fill(self, runtime=None, events=None):
        runtime = runtime or self.runtime
        for i in range(1, N_MENU + 1):
            runtime.upsert_catalog_item(item(i), i)
        for e in (orders() if events is None else events):
            runtime.ingest_purchase_event(e)

    def install(self, runtime=None, version="kiosk-1", seed=0):
        runtime = runtime or self.runtime
        release, manifest, tensors = kiosk_release(runtime, version, seed)
        runtime.install_release(release, manifest, tensors, model_variant=KIOSK)
        return release, manifest, tensors


class Serving(Base):
    def test_the_manifest_is_v3_add_to_cart(self):
        manifest = self.runtime.get_shared_manifest(model_variant=KIOSK)
        check_payload("shared_model_manifest.v2", manifest)  # D0039: kiosk_cart travels as v2 only
        self.assertEqual((manifest["schema_version"], manifest["architecture_version"], manifest["task_kind"]),
                         ("shared_model_manifest.v2", 3, "add_to_cart"))
        for variant in ("text_only", "text_relation"):  # the HAREX bases stay v1
            v1 = self.runtime.get_shared_manifest(model_variant=variant)
            check_payload("shared_model_manifest.v1", v1)
            self.assertEqual((v1["schema_version"], v1["task_kind"]), ("shared_model_manifest.v1", "next_purchase"))
        self.assertTrue(manifest["preprocessing_version"].startswith(kd.KIOSK_FEATURES_VERSION + "+"))
        names = [t["name"] for t in manifest["tensors"]]
        self.assertIn("shared.prior_w", names)
        self.assertEqual(names[-2:], ["shared.pos_scaler_mean", "shared.pos_scaler_std"])
        self.assertNotEqual(manifest["manifest_hash"],
                            self.runtime.get_shared_manifest(model_variant="text_relation")["manifest_hash"])

    def test_a_cart_is_scored_by_g_exactly_as_score_cart(self):
        events = orders()
        # an order on as_of's own KST day must not count yet (the nightly refresh)
        events.append(v2_event("o-today", AS_OF - timedelta(hours=1), [1, 2, 3]))
        self.fill(events=events)
        _, _, tensors = self.install()
        cart = [1, 5]
        served = self.runtime.predict_local(cart_request(cart, top_n=50))
        check_payload("recommendation.v2", served)
        self.assertEqual((served["is_cold_start"], served["fallback_reason"]), (False, None))
        self.assertEqual((served["model_version"], served["score_semantics"]), ("kiosk-1", "add_to_cart"))
        self.assertEqual(served["cart_item_ids"], [menu(1), menu(5)])
        model, state = direct_state(events, AS_OF, tensors, self.text)
        items, scores = kg.score_cart(model, state, [menu(i) for i in cart])
        expected = kg.ranking(items, scores)
        self.assertEqual([i["item_id_local"] for i in served["items"]], [i for i, _ in expected])
        np.testing.assert_allclose([i["score"] for i in served["items"]], [s for _, s in expected],
                                   rtol=0, atol=1e-9)
        cutoff = kd.kst_time(AS_OF).date().toordinal()
        self.assertEqual(self.runtime.kiosk_state(self.runtime.store.snapshot(), AS_OF).counts.n_orders,
                         sum(1 for e in events if kd.kst_time(basket_from_event(e).time_value).date().toordinal()
                             < cutoff))
        self.assertEqual(state.counts.n_orders, len(events) - 1)

    def test_the_last_max_items_of_a_long_cart_are_read(self):
        self.fill()
        _, _, tensors = self.install()
        cart = list(range(1, 11))  # 10 > max_items 6
        served = self.runtime.predict_local(cart_request(cart, top_n=50))
        model, state = direct_state(orders(), AS_OF, tensors, self.text)
        items, scores = kg.score_cart(model, state, [menu(i) for i in cart])
        self.assertEqual(len(kg.cart_indices(state, [menu(i) for i in cart], TINY_G.max_items)), 6)
        by_item = dict(zip(items, scores))
        self.assertEqual({i["item_id_local"] for i in served["items"]}, {menu(i) for i in range(11, N_MENU + 1)})
        for row in served["items"]:
            self.assertAlmostEqual(row["score"], by_item[row["item_id_local"]], places=9)

    def test_a_store_without_orders_still_gets_g_scores(self):
        self.fill(events=[])
        self.install()
        served = self.runtime.predict_local(cart_request([3]))
        self.assertEqual((served["is_cold_start"], served["fallback_reason"]), (False, None))
        self.assertEqual(served["model_version"], "kiosk-1")
        self.assertEqual(len(served["items"]), 10)
        self.assertNotIn(menu(3), [i["item_id_local"] for i in served["items"]])

    def test_fallbacks_and_their_order(self):
        self.fill()
        # no kiosk base: no_shared_model, local popularity before as_of, the cart left out
        served = self.runtime.predict_local(cart_request([1, "item-99"], top_n=3))
        self.assertEqual((served["is_cold_start"], served["fallback_reason"]), (True, "no_shared_model"))
        self.assertEqual(served["model_version"], FALLBACK_MODEL_VERSION)
        self.assertNotIn(menu(1), [i["item_id_local"] for i in served["items"]])
        scores = [i["score"] for i in served["items"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.install()
        # every cart item unknown (not in the catalog) or inactive: unknown_cart_items, base named
        self.runtime.upsert_catalog_item(item(7, status="inactive"), 100)
        for cart in (["item-99"], [7], ["item-98", 7]):
            served = self.runtime.predict_local(cart_request(cart))
            self.assertEqual((served["is_cold_start"], served["fallback_reason"]), (True, "unknown_cart_items"))
            self.assertEqual(served["model_version"], "kiosk-1")
            self.assertNotIn(menu(7), [i["item_id_local"] for i in served["items"]])
        # one known item is enough: G scores and the unknown ID is ignored
        served = self.runtime.predict_local(cart_request(["item-99", 4]))
        self.assertEqual((served["is_cold_start"], served["fallback_reason"]), (False, None))
        self.assertEqual(served["cart_item_ids"], ["item-99", menu(4)])

    def test_a_cart_item_without_text_is_unknown_to_g(self):
        self.fill()
        self.install()
        with without_text(menu(9)):  # active, but no text to encode
            served = self.runtime.predict_local(cart_request([9]))
        self.assertEqual(served["fallback_reason"], "unknown_cart_items")

    def test_explicit_candidates_follow_the_v1_rules(self):
        self.fill()
        self.install()
        self.runtime.upsert_catalog_item(item(8, status="inactive"), 100)
        served = self.runtime.predict_local(cart_request([1], candidates=[menu(2), menu(8), menu(3)]))
        self.assertEqual(sorted(i["item_id_local"] for i in served["items"]), [menu(2), menu(3)])
        with self.assertRaises(ContractError) as caught:
            self.runtime.predict_local(cart_request([1], candidates=["item-99"]))
        self.assertEqual(caught.exception.code, "NOT_FOUND")
        served = self.runtime.predict_local(cart_request([1], candidates=[]))
        self.assertEqual(served["items"], [])

    def test_request_checks(self):
        self.fill()
        self.install()
        with self.assertRaises(ContractError) as caught:
            self.runtime.predict_local(cart_request([1], seller="seller-other"))
        self.assertEqual(caught.exception.code, "FORBIDDEN")
        with self.assertRaises(ContractError) as caught:  # personalization is off for kiosk_cart
            self.runtime.predict_local(cart_request([1]), mode="personalized")
        self.assertEqual(caught.exception.code, "NOT_FOUND")
        with self.assertRaises(ContractError):  # the cart is never a candidate (validator, D0036)
            self.runtime.predict_local(cart_request([1], candidates=[menu(1)]))
        with self.assertRaises(ValueError):
            self.runtime.predict_local(request("cust-01", AS_OF), model_variant=KIOSK)
        with self.assertRaises(ValueError):
            self.runtime.personalize_local(self.runtime.get_local_data_ref(), {}, model_variant=KIOSK)
        # the variant argument does not route a v2 cart
        served = self.runtime.predict_local(cart_request([1]), model_variant="text_only")
        self.assertEqual(served["model_version"], "kiosk-1")

    def test_the_buyer_field_is_never_read(self):
        """The same orders with other buyers (or none, v2) give the same counts and scores."""
        self.fill()
        self.install()
        other = Path(self.tmp.name) / "other"
        runtime = self.open(other)
        try:
            self.fill(runtime, events=orders(customers=("guest-990777",)))
            self.install(runtime)
            mine = self.runtime.kiosk_state(self.runtime.store.snapshot(), AS_OF)
            theirs = runtime.kiosk_state(runtime.store.snapshot(), AS_OF)
            np.testing.assert_array_equal(mine.counts.co, theirs.counts.co)
            np.testing.assert_array_equal(mine.counts.co_w, theirs.counts.co_w)
            np.testing.assert_array_equal(mine.position, theirs.position)
            self.assertEqual(self.runtime.predict_local(cart_request([1, 3]))["items"],
                             runtime.predict_local(cart_request([1, 3]))["items"])
        finally:
            runtime.close()

        class NoBuyer:
            def __init__(self, basket):
                self._b = basket

            def __getattr__(self, name):
                if name == "customer_id_local":
                    raise AssertionError("G read the buyer field")
                return getattr(self._b, name)

        baskets = [basket_from_event(e) for e in orders()]
        self.assertEqual(kd.orders_from_ledger([NoBuyer(b) for b in baskets]), kd.orders_from_ledger(baskets))

    def test_a_replay_basket_sharing_a_live_basket_id_is_its_own_order(self):
        """The ledger is unique per (source, basket_id_local): one ID under two sources must not
        break G's paths (orders_from_baskets refuses an order ID twice)."""
        live = v2_event("o-001", START, [1, 2])
        replay = dict(event("guest-990001", "o-001", START + timedelta(hours=1), [3, 4]), source="dunnhumby",
                      seller_partition="simulated_independent_store")
        replay["purchase_event_id"] = purchase_event_id(SELLER, "dunnhumby", "o-001")
        got = kd.orders_from_ledger([basket_from_event(live), basket_from_event(replay)])
        self.assertEqual([(o.order_id, o.items) for o in got],
                         [("o-001", (menu(1), menu(2))), ("dunnhumby:o-001", (menu(3), menu(4)))])
        with self.assertRaisesRegex(ValueError, "twice"):
            kd.orders_from_ledger([basket_from_event(live), basket_from_event(live)])

    def test_counts_refresh_when_the_day_changes(self):
        self.fill()
        self.install()
        snap = self.runtime.store.snapshot()
        first = self.runtime.kiosk_state(snap, AS_OF).counts
        self.runtime.ingest_purchase_event(v2_event("o-late", AS_OF - timedelta(hours=2), [1, 4]))
        snap = self.runtime.store.snapshot()
        self.assertIs(self.runtime.kiosk_state(snap, AS_OF + timedelta(minutes=5)).counts, first)  # same day
        nxt = self.runtime.kiosk_state(snap, AS_OF + timedelta(days=1)).counts
        self.assertEqual(nxt.n_orders, first.n_orders + 1)

    def test_warm_up_counts_today(self):
        self.runtime.close()
        self.runtime = self.open(clock=lambda: AS_OF)
        self.fill()
        self.install()
        self.runtime.warm_up()
        day = kd.kst_time(AS_OF).date().toordinal()
        self.assertEqual(self.runtime._kiosk_counts_cache[0][:2], ("kiosk-1", day))
        self.assertEqual(self.runtime._kiosk_position[0][:2], ("kiosk-1", day))
        self.assertNotIn("warm.kiosk", self.runtime.load_errors)

    def test_a_kiosk_warm_up_failure_does_not_stop_the_next_purchase_warm_up(self):
        self.fill()
        self.install()
        with mock.patch.object(SellerRuntime, "kiosk_state", side_effect=ValueError("boom")), \
                mock.patch.object(SellerRuntime, "_catalog", wraps=self.runtime._catalog) as catalog:
            self.runtime.warm_up()
        self.assertEqual(self.runtime.load_errors["warm.kiosk"], "ValueError: boom")
        self.assertTrue(catalog.called)  # the rest of the warm-up still ran
        self.runtime.warm_up()
        self.assertNotIn("warm.kiosk", self.runtime.load_errors)

    def test_position_rows_are_counted_at_install_and_counts_every_day(self):
        """D0038, model.md §9: position features are counted again only at training and at release
        install; store popularity and pair memory every KST day."""
        events = orders()
        self.fill(events=events)
        installed = AS_OF
        _, _, tensors = self.install()
        later = AS_OF + timedelta(days=5)
        new = [v2_event("o-new-%d" % k, AS_OF + timedelta(days=1 + k % 3, hours=k % 5), [1 + k % 4, 7, 9])
               for k in range(12)]
        for e in new:
            self.runtime.ingest_purchase_event(e)
        state = self.runtime.kiosk_state(self.runtime.store.snapshot(), later)
        _, direct = direct_state(events + new, later, tensors, self.text, installed=installed)
        np.testing.assert_array_equal(state.position, direct.position)
        self.assertEqual(state.counts.n_orders, direct.counts.n_orders)
        self.assertEqual(direct.counts.n_orders, len(events) + len(new))
        _, recount = direct_state(events + new, later, tensors, self.text, installed=later)
        self.assertFalse(np.array_equal(direct.position, recount.position))  # the new orders would move them
        served = self.runtime.predict_local(cart_request([1], as_of=later, top_n=50))
        model, _ = direct_state(events + new, later, tensors, self.text, installed=installed)
        items, scores = kg.score_cart(model, direct, [menu(1)])
        self.assertEqual([i["item_id_local"] for i in served["items"]], [i for i, _ in kg.ranking(items, scores)])
        # a restart keeps the install day
        self.runtime.close()
        self.now = later
        self.runtime = self.open()
        np.testing.assert_array_equal(
            self.runtime.kiosk_state(self.runtime.store.snapshot(), later).position, direct.position)
        # a new base counts them again, as of its own install
        self.install(version="kiosk-2", seed=1)
        np.testing.assert_array_equal(
            self.runtime.kiosk_state(self.runtime.store.snapshot(), later).position, recount.position)
        self.assertEqual(json.loads((self.root / "models" / "base" / KIOSK / "INSTALLED.json").read_text(encoding="utf-8")),
                         {"model_version": "kiosk-2", "kst_day": kd.kst_time(later).date().toordinal()})

    def test_v1_serving_ignores_v2_orders_and_keeps_working(self):
        self.fill()
        snap = self.runtime.store.snapshot()
        self.assertTrue(any(b.customer_id_local is None for b in snap.baskets))
        served = self.runtime.predict_local(request("guest-990001", AS_OF), model_variant="text_only")
        self.assertEqual(served["schema_version"], "recommendation.v1")


class Release(Base):
    def test_install_restart_and_variant_check(self):
        self.fill()
        release, manifest, tensors = self.install()
        before = self.runtime.predict_local(cart_request([1]))
        self.runtime.close()
        self.runtime = self.open()
        self.assertEqual(self.runtime.predict_local(cart_request([1])), before)
        exported = self.runtime.export_shared_state(model_variant=KIOSK)
        self.assertEqual(set(exported), set(tensors))
        with self.assertRaises(ContractError):
            self.runtime.install_release(release, manifest, tensors, model_variant="text_relation")
        # the v1 bases are untouched by a kiosk release
        self.assertIsNone(self.runtime._handles["text_relation"])

    def test_the_manifest_version_must_fit_the_variant(self):
        """D0039: kiosk_cart installs only a shared_model_manifest.v2; text_only/text_relation
        install only v1 (B builds them so). Another version is VERSION_MISMATCH, nothing changes."""
        release, manifest, tensors = kiosk_release(self.runtime, "kiosk-1")

        def rehash(m, **fields):
            out = {k: v for k, v in dict(m, **fields).items() if k != "manifest_hash"}
            out["manifest_hash"] = manifest_hash(out)
            return out

        as_v1 = rehash(manifest, schema_version="shared_model_manifest.v1")
        with self.assertRaises(ContractError) as caught:  # v1 has no add_to_cart
            self.runtime.install_release(dict(release, manifest_hash=as_v1["manifest_hash"]), as_v1, tensors,
                                         model_variant=KIOSK)
        self.assertEqual(caught.exception.code, "INVALID_ENUM_VALUE")
        nine = rehash(manifest, schema_version="shared_model_manifest.v9")
        with self.assertRaises(ContractError) as caught:
            self.runtime.install_release(dict(release, manifest_hash=nine["manifest_hash"]), nine, tensors,
                                         model_variant=KIOSK)
        self.assertEqual(caught.exception.code, "VERSION_MISMATCH")
        self.assertIsNone(self.runtime._handles[KIOSK])
        # a next-purchase base in a v2 manifest: v2 allows only add_to_cart, so the schema refuses it
        from commerce.packages.recommender.tests.test_seller_runtime import release_for
        r_release, r_manifest, r_tensors = release_for(self.runtime, "text_relation", "base-1")
        r_v2 = rehash(r_manifest, schema_version="shared_model_manifest.v2")
        with self.assertRaises(ContractError) as caught:
            self.runtime.install_release(dict(r_release, manifest_hash=r_v2["manifest_hash"]), r_v2, r_tensors,
                                         model_variant="text_relation")
        self.assertEqual(caught.exception.code, "INVALID_ENUM_VALUE")
        self.assertIsNone(self.runtime._handles["text_relation"])
        self.runtime.install_release(release, manifest, tensors, model_variant=KIOSK)
        self.assertEqual(self.runtime._handles[KIOSK].manifest["schema_version"], "shared_model_manifest.v2")

    def test_a_kiosk_lab_run_becomes_an_installable_release(self):
        from commerce.evaluation.release_bundle import bundle
        from commerce.packages.recommender.install import install_release_dir
        from commerce.packages.recommender.z_cache import preprocessing_version
        run = self.root / "run"
        run.mkdir()
        state = kg.shared_state(kg.build_model(TINY_G, seed=3, scaler=SCALER))
        weights = {"architecture": "kiosk.S2_G.v1", "arm": "G", "config": asdict(replace(TINY_G, n_heads=1)),
                   "final_round_shared": state}
        torch.save(weights, run / "kiosk_weights.pt")
        record = {"encoder": {"text_artifact_hash": FakeText.text_artifact_hash,
                              "preprocessing_version": preprocessing_version()},
                  "data": {"source": "synthetic generator (ids >= 990000)"}, "training": {"rounds": 2},
                  "settings": {"seed": 0}, "labels": ["비보호 FL 시뮬레이션"]}
        (run / "record.json").write_text(json.dumps(record), encoding="utf-8")
        out = self.root / "release"
        # same tensor shapes, other settings: refused
        with self.assertRaisesRegex(SystemExit, "n_heads"):
            bundle(run, out, "kiosk-lab-1", FakeText.text_artifact_hash, architectures=ARCHS)
        weights["config"] = asdict(TINY_G)
        torch.save(weights, run / "kiosk_weights.pt")
        # never into the Git release folder (AGENTS.md C)
        from commerce.evaluation.release_bundle import GIT_RELEASES
        with self.assertRaisesRegex(SystemExit, "local install only"):
            bundle(run, GIT_RELEASES / "kiosk-lab-1", "kiosk-lab-1", FakeText.text_artifact_hash, architectures=ARCHS)
        self.assertFalse((GIT_RELEASES / "kiosk-lab-1").exists())
        result = bundle(run, out, "kiosk-lab-1", FakeText.text_artifact_hash, architectures=ARCHS)
        self.assertEqual(result["provenance"]["service_variant"], "kiosk_cart")
        written = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        check_payload("shared_model_manifest.v2", written)
        self.assertEqual((written["schema_version"], written["task_kind"]), ("shared_model_manifest.v2", "add_to_cart"))
        self.assertIn("local install only", result["provenance"]["use"])
        model_dir = self.root / "models"
        self.assertEqual(install_release_dir(model_dir, out, KIOSK, text=self.text, architectures=ARCHS),
                         "kiosk-lab-1")
        self.runtime.close()
        self.runtime = self.open()
        self.fill()
        served = self.runtime.predict_local(cart_request([2]))
        self.assertEqual((served["model_version"], served["fallback_reason"]), ("kiosk-lab-1", None))
        np.testing.assert_array_equal(self.runtime.export_shared_state(model_variant=KIOSK)["shared.pos_scaler_std"],
                                      np.asarray(SCALER.std, dtype=np.float32))


class Training(Base):
    def test_a_round_matches_train_store_and_leaves_the_scaler(self):
        self.fill()
        _, _, tensors = self.install()
        exported = self.runtime.export_shared_state(model_variant=KIOSK)
        ref = self.runtime.get_local_data_ref()
        config = kiosk_round(self.runtime)
        result = self.runtime.train_round(ref, config, model_variant=KIOSK)
        self.assertTrue(result.completed)
        manifest = self.runtime.get_shared_manifest(model_variant=KIOSK)
        self.assertEqual(list(result.shared_delta), [t["name"] for t in manifest["tensors"]])
        for spec in manifest["tensors"]:
            delta = result.shared_delta[spec["name"]]
            self.assertEqual((list(delta.shape), delta.dtype), (spec["shape"], np.float32))
            self.assertTrue(np.isfinite(delta).all())
        for name in ("shared.pos_scaler_mean", "shared.pos_scaler_std"):
            self.assertFalse(result.shared_delta[name].any(), name)
        self.assertTrue(result.shared_delta["shared.prior_w"].any())
        # the serving base did not move
        for name, array in self.runtime.export_shared_state(model_variant=KIOSK).items():
            np.testing.assert_array_equal(array, exported[name])
        # the lab path on the same ledger gives the same delta
        events = orders()
        texts = [catalog_item_text(item(i)) for i in range(1, N_MENU + 1)]
        all_items = tuple(menu(i) for i in range(1, N_MENU + 1))
        z_of = dict(zip(all_items, self.text.encode(texts)))
        ts = kd.training_set(kd.orders_from_ledger([basket_from_event(e) for e in events], all_items),
                             max_cart=TINY_G.max_cart, half_life=TINY_G.co_half_life)
        train_idx, val_idx = kd.split_examples(SELLER, ts.examples)
        self.assertTrue(val_idx, "60 orders hold some out")
        model = build_model(TINY_G)
        load_shared(model, tensors)
        block = kg.make_block(ts, kd.text_matrix(ts.catalog, z_of, D_TEXT), model.scaler())
        steps = planned_steps(len(train_idx), config)
        self.assertEqual(steps, 5)
        delta, log = kg.train_store(model, kg.shared_state(model), block.take(train_idx), batch_size=8, lr=0.01,
                                    seed=round_train_seed(SELLER, 7, "round-0001"), steps=steps)
        names = kg.tensor_names(model)
        for key, name in names.items():
            np.testing.assert_allclose(result.shared_delta[name], delta[key].numpy(), rtol=0, atol=1e-6)
        val = kg.validation_loss(model, block.take(val_idx), batch_size=8)
        self.assertAlmostEqual(result.metrics["loss_mean"], val, places=6)
        self.assertAlmostEqual(result.metrics["grad_norm_mean"], float(np.mean(log.grad_norms)), places=6)

    def test_readiness_answers_by_cart_examples(self):
        self.assertIsInstance(self.runtime, TrainingReadiness)
        self.fill(events=[])
        ref = self.runtime.get_local_data_ref()
        self.assertFalse(self.runtime.has_training_examples(ref, KIOSK))
        self.assertTrue(self.runtime.has_training_examples(ref, "text_relation"))  # as before the check
        self.runtime.ingest_purchase_event(v2_event("o-1", START, [1]))
        self.runtime.ingest_purchase_event(v2_event("o-2", START, [2]))
        self.assertFalse(self.runtime.has_training_examples(self.runtime.get_local_data_ref(), KIOSK))
        self.runtime.ingest_purchase_event(v2_event("o-3", START, [1, 3]))
        with without_text(menu(3)):  # no text: its line does not count
            self.assertFalse(self.runtime.has_training_examples(self.runtime.get_local_data_ref(), KIOSK))
        self.runtime.ingest_purchase_event(event("guest-990001", "o-4", START, [1, 2]))
        self.assertTrue(self.runtime.has_training_examples(self.runtime.get_local_data_ref(), KIOSK))
        self.assertFalse(self.runtime.has_training_examples(ref, KIOSK))  # the old snapshot is pinned

    def test_no_examples_or_no_steps_is_an_incomplete_zero_delta(self):
        self.fill(events=[v2_event("o-1", START, [1])])
        self.install()
        result = self.runtime.train_round(self.runtime.get_local_data_ref(), kiosk_round(self.runtime),
                                          model_variant=KIOSK)
        self.assertFalse(result.completed)
        self.assertFalse(any(a.any() for a in result.shared_delta.values()))
        self.assertEqual(result.metrics, {"loss_mean": None, "grad_norm_mean": None})
        for e in orders():
            self.runtime.ingest_purchase_event(e)
        result = self.runtime.train_round(self.runtime.get_local_data_ref(), kiosk_round(self.runtime, local_steps=0),
                                          model_variant=KIOSK)
        self.assertFalse(result.completed)

    def test_a_round_must_name_the_installed_base(self):
        self.fill()
        self.install()
        ref = self.runtime.get_local_data_ref()
        for bad, code in (({"model_version": "kiosk-0"}, "NOT_FOUND"),
                          ({"architecture_version": 2}, "MANIFEST_MISMATCH"),
                          ({"manifest_hash": "0" * 64}, "MANIFEST_MISMATCH")):
            with self.assertRaises(ContractError) as caught:
                self.runtime.train_round(ref, kiosk_round(self.runtime, **bad), model_variant=KIOSK)
            self.assertEqual(caught.exception.code, code)


if __name__ == "__main__":
    unittest.main()
