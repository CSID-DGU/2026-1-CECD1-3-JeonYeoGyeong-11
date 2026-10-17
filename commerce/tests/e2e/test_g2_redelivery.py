"""g2: a purchase that B failed to take is redelivered and reflected exactly once.

A's merchant app over B's real SellerRuntime at CI size, one seller in process, as in
test_g2_flow. B fails in two ways while an order completes: before it stores the event
(down) and after it stored it but before A hears back (lost acknowledgement). A keeps the
event pending in its outbox; restarting the app redelivers it (interfaces.md §2). B's
ledger must then hold the event exactly once and A's outbox must show it delivered.
Generated synthetic values only.
"""
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from commerce.packages.recommender import scenario as sc
from commerce.packages.recommender.seller_runtime import SellerRuntime
from commerce.services.merchant_api import orders_db
from commerce.services.merchant_api.context import MerchantSettings, build_context
from commerce.services.merchant_api.main import create_app

SELLER = "g2-seller-redelivery"
ITEMS = [("g2r-item-1", "시험용 우유 1L", 2500), ("g2r-item-2", "시험용 식빵", 3500)]


class FlakyRuntime(SellerRuntime):
    """B's runtime with a switch for how ingest_purchase_event fails."""
    mode = "ok"

    def ingest_purchase_event(self, event):
        if FlakyRuntime.mode == "down":
            raise RuntimeError("B is down")
        super().ingest_purchase_event(event)
        if FlakyRuntime.mode == "lost_ack":
            raise RuntimeError("B stored the event but the acknowledgement was lost")


class Redelivery(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.settings = MerchantSettings(seller_id=SELLER, feature_db_path=root / "features.sqlite",
                                         model_dir=root / "models")
        self.text = sc.FakeText()
        FlakyRuntime.mode = "ok"
        self.addCleanup(setattr, FlakyRuntime, "mode", "ok")

    def start(self) -> TestClient:
        factory = lambda seller_id, features, models: FlakyRuntime(  # noqa: E731
            seller_id, features, models, text=self.text, architectures=sc.TINY_ARCHITECTURES)
        app = create_app(self.settings, context_factory=lambda s: build_context(s, runtime_factory=factory))
        client = TestClient(app)
        client.__enter__()
        return client

    def complete_order(self, client) -> str:
        order = client.post("/sellers/%s/orders" % SELLER, json={
            "customer_id_local": "g2r-cust", "idempotency_key": "g2r-%s" % uuid.uuid4().hex, "currency": "KRW",
            "items": [{"item_id_local": i, "quantity": 1, "unit_price_minor": p} for i, _t, p in ITEMS]})
        self.assertEqual(order.status_code, 201, order.text)
        state = order.json()
        for action in ("accept", "complete"):
            step = client.post("/sellers/%s/orders/%s/%s" % (SELLER, state["order_id"], action),
                               json={"expected_status_version": state["status_version"]})
            self.assertEqual(step.status_code, 200, step.text)  # A commits whatever B does
            state = step.json()
        self.assertEqual(state["status"], "completed")
        return state["order_id"]

    def outbox(self) -> dict:
        conn = orders_db.connect(self.settings.merchant_db_path)
        try:
            counts = orders_db.count_outbox(conn, SELLER)
        finally:
            conn.close()
        return {status: counts.get(("purchase_event", status), 0) for status in ("pending", "delivered", "quarantined")}

    def events_in_b(self, client, order_id: str) -> int:
        runtime = client.app.state.merchant.runtime
        return sum(1 for basket in runtime.store.snapshot().baskets if basket.basket_id_local == order_id)

    def wait_delivered(self) -> None:
        deadline = time.monotonic() + 60
        while self.outbox()["pending"] and time.monotonic() < deadline:
            time.sleep(0.2)  # the startup redelivery runs on a background thread

    def run_case(self, mode: str, stored_before_restart: int) -> None:
        client = self.start()
        for item_id, title, price in ITEMS:
            created = client.post("/sellers/%s/catalog-items" % SELLER, json={
                "item_id_local": item_id, "title_text": title, "display_price_minor": price})
            self.assertEqual(created.status_code, 201, created.text)
        FlakyRuntime.mode = mode
        order_id = self.complete_order(client)
        self.assertEqual(self.outbox(), {"pending": 1, "delivered": 0, "quarantined": 0})
        self.assertEqual(self.events_in_b(client, order_id), stored_before_restart)
        client.__exit__(None, None, None)

        FlakyRuntime.mode = "ok"
        client = self.start()  # restart: A redelivers what B never acknowledged
        self.addCleanup(client.__exit__, None, None, None)
        self.wait_delivered()
        self.assertEqual(self.outbox(), {"pending": 0, "delivered": 1, "quarantined": 0})
        self.assertEqual(self.events_in_b(client, order_id), 1)

        self.complete_order(client)  # a later delivery does not send the first event again
        self.assertEqual(self.events_in_b(client, order_id), 1)
        self.assertEqual(self.outbox(), {"pending": 0, "delivered": 2, "quarantined": 0})

    def test_b_down_during_completion_then_redelivered_once(self):
        self.run_case("down", stored_before_restart=0)

    def test_acknowledgement_lost_then_identical_redelivery_is_not_counted_twice(self):
        self.run_case("lost_ack", stored_before_restart=1)


if __name__ == "__main__":
    unittest.main()
