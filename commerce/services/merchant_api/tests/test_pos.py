"""The restaurant POS: table checks, kitchen, members by phone (never stored), split and cash
payments, settling into one A order that reaches B with only menu items and time, refunds,
day closing; each store's own floor plan (zones, table names, seats) and counter style; the POS
JSON calls (CSRF) and the owner's pages; the restaurant dataset."""
from __future__ import annotations

import dataclasses
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from commerce.packages.contracts.errors import ContractError
from commerce.services.merchant_api import fulfillment, orders_db, orders_service, pos_db, pos_layout, pos_service as pos, session
from commerce.services.merchant_api.context import MerchantSettings, build_context
from commerce.services.merchant_api.tests.fakes import FakeRecommenderRuntime, ScriptedRuntime

S = "rest-1"
MENU = [("m-kimchi", "김치찌개", 9000, "찌개"), ("m-rice", "공기밥", 1000, "사이드"), ("m-cola", "콜라", 2000, "음료")]


def _db(root: Path):
    conn = orders_db.connect(root / "orders.sqlite", schemas=(fulfillment.ensure_schema, pos_db.ensure_schema))
    for item, title, price, section in MENU:
        orders_service.register_catalog_item(conn, seller_id=S, item_id_local=item, title_text=title,
                                             category_path=["식당", section], display_price_minor=price)
    return conn


class PosServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = _db(Path(tmp.name))
        self.addCleanup(self.conn.close)
        self.runtime = FakeRecommenderRuntime(S)

    def _ticket(self, table=1):
        return pos.open_ticket(self.conn, S, table_no=table, guests=2)["ticket_id"]

    def test_a_table_has_one_open_check_and_lines_merge_until_sent(self):
        t = self._ticket(3)
        self.assertEqual(pos.open_ticket(self.conn, S, table_no=3)["ticket_id"], t)
        pos.add_line(self.conn, S, t, "m-kimchi")
        pos.add_line(self.conn, S, t, "m-kimchi")
        self.assertEqual(pos.send_to_kitchen(self.conn, S, t), 1)
        pos.add_line(self.conn, S, t, "m-kimchi")  # after sending, a new kitchen order
        lines = pos.view(self.conn, S, t)["lines"]
        self.assertEqual([(l["quantity"], l["state"]) for l in lines], [(2, "sent"), (1, "new")])
        with self.assertRaises(ContractError):
            pos.open_ticket(self.conn, S, table_no=99)

    def _plan(self, **rename):
        """The default hall with some tables renamed / dropped (value None) and a second zone."""
        p = pos_layout.plan(self.conn, S)
        items = []
        for i in p["items"]:
            if i["kind"] == "table" and i["name"] in rename:
                if rename[i["name"]] is None:
                    continue
                i = dict(i, name=rename[i["name"]])
            items.append(i)
        items.append({"no": None, "kind": "table", "zone": "룸", "name": "룸1", "seats": 10, "shape": "round", "x": 2, "y": 2, "w": 5, "h": 5})
        return {"zones": ["홀", "룸"], "items": items}

    def test_a_store_without_a_plan_gets_its_old_table_count_as_a_hall(self):
        p = pos_layout.plan(self.conn, S)
        tables = [i for i in p["items"] if i["kind"] == "table"]
        self.assertEqual(p["zones"], ["홀"])
        self.assertEqual([t["name"] for t in tables][:3], ["1", "2", "3"])
        self.assertEqual(len(tables), 12)
        self.assertEqual(pos.floor(self.conn, S)["table_count"], 12)

    def test_renaming_and_moving_tables_keeps_checks_and_old_receipts(self):
        paid = self._ticket(3)
        pos.add_line(self.conn, S, paid, "m-kimchi")
        pos.pay(self.conn, S, paid, method="card", runtime=self.runtime)
        live = self._ticket(5)
        pos.add_line(self.conn, S, live, "m-cola")
        pos_layout.save(self.conn, S, self._plan(**{"3": "A3", "5": "창가1", "12": None}))
        self.assertEqual(pos.view(self.conn, S, paid)["label"], "3번 테이블")  # the receipt keeps the name it was paid under
        self.assertEqual(pos.view(self.conn, S, live)["label"], "창가1")      # the open check follows the table
        floor = pos.floor(self.conn, S)
        self.assertEqual([z["name"] for z in floor["zones"]], ["홀", "룸"])
        self.assertEqual(floor["table_count"], 12)  # 12 - 1 dropped + 룸1
        room = pos_layout.tables(self.conn, S)[-1]
        self.assertEqual((room["name"], room["seats"], room["zone"]), ("룸1", 10, "룸"))
        t = pos.open_ticket(self.conn, S, table_no=room["no"], guests=8)
        self.assertEqual(pos.view(self.conn, S, t["ticket_id"])["label"], "룸1")
        with self.assertRaises(ContractError):
            pos.open_ticket(self.conn, S, table_no=12)  # dropped from the plan
        eleven = next(t["no"] for t in pos_layout.tables(self.conn, S) if t["name"] == "11")
        pos.move_table(self.conn, S, live, eleven)
        self.assertEqual(pos.view(self.conn, S, live)["label"], "11번 테이블")

    def test_a_plan_that_cannot_work_is_refused_with_a_reason(self):
        busy = self._ticket(2)
        with self.assertRaisesRegex(pos_layout.LayoutError, "아직 결제하지 않은"):
            pos_layout.save(self.conn, S, self._plan(**{"2": None}))
        pos.void_ticket(self.conn, S, busy)
        bad = self._plan(**{"4": "1"})
        with self.assertRaisesRegex(pos_layout.LayoutError, "두 번"):
            pos_layout.save(self.conn, S, bad)
        bad = self._plan()
        bad["items"][1] = dict(bad["items"][1], x=bad["items"][0]["x"], y=bad["items"][0]["y"])
        with self.assertRaisesRegex(pos_layout.LayoutError, "겹쳐"):
            pos_layout.save(self.conn, S, bad)
        bad = self._plan()
        bad["items"][0] = dict(bad["items"][0], x=pos_layout.COLS - 1)
        with self.assertRaisesRegex(pos_layout.LayoutError, "도면 밖"):
            pos_layout.save(self.conn, S, bad)
        self.assertEqual(len(pos_layout.tables(self.conn, S)), 12)  # nothing half-saved

    def test_counter_orders_get_the_days_call_numbers_and_prepay_sends_with_payment(self):
        pos.save_settings(self.conn, S, point_rate=5, open_hours="", service_mode="prepay", time_limit=0)
        a = pos.open_ticket(self.conn, S, table_no=None)["ticket_id"]
        b = pos.open_ticket(self.conn, S, table_no=None, kind="dine_in")["ticket_id"]
        self.assertEqual((pos.view(self.conn, S, a)["label"], pos.view(self.conn, S, b)["label"]), ("포장 1", "매장 2"))
        pos.add_line(self.conn, S, b, "m-kimchi")
        pos.pay(self.conn, S, b, method="card", runtime=self.runtime)
        self.assertEqual([t["label"] for t in pos.kitchen_queue(self.conn, S)], ["매장 2"])  # paid, still cooking
        self.assertEqual(pos.settings(self.conn, S)["service_mode"], "prepay")
        with self.assertRaises(ContractError):
            pos.save_settings(self.conn, S, point_rate=5, open_hours="", service_mode="buffet")

    def test_a_sent_line_is_voided_not_deleted_and_kitchen_sees_only_live_lines(self):
        t = self._ticket()
        pos.add_line(self.conn, S, t, "m-kimchi", 2)
        pos.send_to_kitchen(self.conn, S, t)
        line = pos.view(self.conn, S, t)["lines"][0]["line_id"]
        self.assertEqual(len(pos.kitchen_queue(self.conn, S)), 1)
        pos.set_line_quantity(self.conn, S, t, line, 0)
        v = pos.view(self.conn, S, t)
        self.assertEqual((v["lines"][0]["state"], v["total"]), ("void", 0))
        self.assertEqual(pos.kitchen_queue(self.conn, S), [])

    def test_sold_out_menu_cannot_be_added(self):
        fulfillment.set_stock(self.conn, S, "m-cola", 0)
        with self.assertRaises(ContractError):
            pos.add_line(self.conn, S, self._ticket(), "m-cola")

    def test_member_phone_is_only_a_salted_hash(self):
        t = self._ticket()
        m = pos.attach_member(self.conn, S, t, "010-1234-5678")
        self.assertEqual(m["last4"], "5678")
        dump = "\n".join(str(tuple(r)) for r in self.conn.execute("SELECT * FROM pos_members"))
        self.assertNotIn("01012345678", dump)
        self.assertEqual(pos.member_for_phone(self.conn, S, "01012345678")["member_id"], m["member_id"])
        with self.assertRaises(ContractError):
            pos.attach_member(self.conn, S, t, "02-123")

    def test_split_and_cash_settle_one_order_that_b_sees_without_payment_or_phone(self):
        t = self._ticket()
        pos.add_line(self.conn, S, t, "m-kimchi", 2)
        pos.add_line(self.conn, S, t, "m-rice", 2)
        m = pos.attach_member(self.conn, S, t, "01055556666")
        pos.set_consent(self.conn, S, t, True)
        v = pos.pay(self.conn, S, t, method="card", amount=10000, runtime=self.runtime)
        self.assertEqual((v["status"], v["due"]), ("open", 10000))
        with self.assertRaises(ContractError):
            pos.pay(self.conn, S, t, method="cash", received=5000, runtime=self.runtime)  # not enough cash
        v = pos.pay(self.conn, S, t, method="cash", received=20000, runtime=self.runtime)
        self.assertEqual((v["status"], v["change"], v["points_earned"]), ("paid", 10000, 1000))  # 5% of 20,000
        self.assertTrue(v["receipt_no"].endswith("-0001"))
        events = list(self.runtime.ingested_events.values())
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["customer_id_local"], m["member_id"])
        self.assertEqual(sorted((i["item_id_local"], i["quantity_observed"]) for i in events[0]["items"]),
                         [("m-kimchi", 2), ("m-rice", 2)])
        self.assertNotIn("5555", repr(events[0]))
        self.assertEqual(pos.member(self.conn, S, m["member_id"])["visits"], 1)

    def test_walk_ins_are_separate_customers_and_points_pay(self):
        a, b = self._ticket(1), self._ticket(2)
        for t in (a, b):
            pos.add_line(self.conn, S, t, "m-cola")
            pos.pay(self.conn, S, t, method="easy", runtime=self.runtime)
        ids = {e["customer_id_local"] for e in self.runtime.ingested_events.values()}
        self.assertEqual(len(ids), 2)
        self.assertTrue(all(i.startswith("guest-") for i in ids))
        t = self._ticket(3)
        pos.add_line(self.conn, S, t, "m-kimchi")
        pos.attach_member(self.conn, S, t, "01077778888")
        with self.assertRaises(ContractError):
            pos.pay(self.conn, S, t, method="points", amount=1000)  # no points yet

    def test_refund_takes_points_back_and_void_reaches_nobody(self):
        t = self._ticket()
        pos.add_line(self.conn, S, t, "m-kimchi")
        m = pos.attach_member(self.conn, S, t, "01011112222")
        pos.pay(self.conn, S, t, method="card", runtime=self.runtime)
        pos.refund(self.conn, S, t)
        self.assertEqual(pos.member(self.conn, S, m["member_id"])["points"], 0)
        self.assertEqual(pos.view(self.conn, S, t)["status"], "refunded")
        t2 = self._ticket(2)
        pos.add_line(self.conn, S, t2, "m-cola")
        pos.void_ticket(self.conn, S, t2)
        self.assertEqual(len(self.runtime.ingested_events), 1)

    def test_day_summary_and_closing_need_no_open_checks(self):
        t = self._ticket()
        pos.add_line(self.conn, S, t, "m-kimchi")
        open_t = self._ticket(2)
        pos.add_line(self.conn, S, open_t, "m-cola")
        pos.pay(self.conn, S, t, method="card", runtime=self.runtime)
        day = pos.business_date(pos.view(self.conn, S, t)["paid_at"])
        s = pos.day_summary(self.conn, S, day)
        self.assertEqual((s["revenue"], s["count"], s["by_method"]), (9000, 1, [("카드", 9000)]))
        with self.assertRaises(ContractError):
            pos.close_day(self.conn, S, day)
        pos.void_ticket(self.conn, S, open_t)
        self.assertEqual(pos.close_day(self.conn, S, day)["revenue"], 9000)


class PosScreensTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        conn = _db(root)
        conn.close()
        self.runtime = ScriptedRuntime(S)
        env = mock.patch.dict("os.environ", {})
        env.start()
        self.addCleanup(env.stop)
        from commerce.services.merchant_api.main import create_app
        settings = MerchantSettings(seller_id=S, feature_db_path=root / "features.sqlite", model_dir=root / "models",
                                    merchant_db_path=root / "orders.sqlite")
        self.client = TestClient(create_app(settings, context_factory=lambda s: build_context(s, runtime_factory=lambda *a: self.runtime)),
                                 follow_redirects=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        r = self.client.post(f"/seller/{S}/signup", data={"username": "owner", "display_name": "오이네 한식당", "password": "pw-1234",
                                                         "business_reg_no": "1234567890", "business_open_date": "20200101",
                                                         "business_rep_name": "홍길동"})
        self.assertEqual(r.status_code, 303, r.text)

    def _h(self):
        return {"X-CSRF-Token": session.csrf_token(self.client.cookies.get(session.seller_cookie(S)))}

    def test_pos_needs_login_and_comes_back_after_it(self):
        self.client.cookies.clear()
        r = self.client.get(f"/pos/{S}/")
        self.assertIn(f"/seller/{S}/login?next=%2Fpos%2F{S}%2F", r.headers["location"])
        r = self.client.post(f"/seller/{S}/login", data={"username": "owner", "password": "pw-1234", "next": f"/pos/{S}/"})
        self.assertEqual(r.headers["location"], f"/pos/{S}/")
        r = self.client.post(f"/seller/{S}/login", data={"username": "owner", "password": "pw-1234", "next": "https://evil.example/"})
        self.assertEqual(r.headers["location"], f"/seller/{S}/today")

    def test_full_table_flow_over_the_pos_api(self):
        floor = self.client.get(f"/pos/{S}/")
        self.assertEqual(floor.status_code, 200)
        self.assertIn("fp-table", floor.text)
        r = self.client.get(f"/pos/{S}/tables/4")
        ticket = r.headers["location"].rsplit("/", 1)[1]
        page = self.client.get(r.headers["location"])
        self.assertEqual(page.status_code, 200)
        self.assertIn("김치찌개", page.text)
        api = f"/pos/{S}/api/tickets/{ticket}"
        self.assertEqual(self.client.post(api + "/lines", json={"item_id": "m-kimchi"}).status_code, 403)  # no CSRF
        j = self.client.post(api + "/lines", json={"item_id": "m-kimchi", "quantity": 2}, headers=self._h()).json()
        self.assertEqual(j["ticket"]["total"], 18000)
        j = self.client.post(api + "/member", json={"phone": "01012345678"}, headers=self._h()).json()
        self.assertEqual(j["ticket"]["member"]["label"], "****-5678")
        self.assertTrue(j["member_new"])
        j = self.client.post(api + "/send", headers=self._h()).json()
        self.assertEqual(j["sent"], 1)
        self.assertIn("김치찌개", self.client.get(f"/pos/{S}/kitchen").text)
        bad = self.client.post(api + "/pay", json={"method": "cash", "received": 1000, "amount": 18000}, headers=self._h())
        self.assertEqual(bad.status_code, 422)
        self.assertIn("받은 현금", bad.json()["error"])
        j = self.client.post(api + "/pay", json={"method": "card"}, headers=self._h()).json()
        self.assertEqual(j["redirect"], f"/pos/{S}/receipts/{ticket}")
        receipt = self.client.get(j["redirect"]).text
        self.assertIn("영수증", receipt)
        self.assertIn("****-5678", receipt)
        self.assertEqual(len(self.runtime.ingested_events), 1)
        self.assertEqual(self.client.get(f"/pos/{S}/tickets/{ticket}").headers["location"], f"/pos/{S}/receipts/{ticket}")

    def test_counter_recommendation_skips_sold_out_and_ordered_menus(self):
        self.runtime.recommendation = {
            "schema_version": "recommendation.v1", "seller_id": S, "customer_id_local": "x", "as_of": "2026-10-06T00:00:00.000000Z",
            "model_version": "ic100-R_lm-r500", "score_semantics": "next_purchase", "horizon_days": None, "is_cold_start": False,
            "fallback_reason": None, "items": [{"item_id_local": i, "score": 1.0 - n / 10} for n, (i, *_) in enumerate(MENU)]}
        r = self.client.get(f"/pos/{S}/tables/1")
        ticket = r.headers["location"].rsplit("/", 1)[1]
        api = f"/pos/{S}/api/tickets/{ticket}"
        self.client.post(f"/seller/{S}/menu/m-rice/soldout", data={"sold_out": "1", "csrf_token": self._h()["X-CSRF-Token"]})
        self.client.post(api + "/member", json={"phone": "01099998888"}, headers=self._h())
        self.client.post(api + "/consent", json={"agree": True}, headers=self._h())  # the model sees only members who agreed
        j = self.client.post(api + "/lines", json={"item_id": "m-kimchi"}, headers=self._h()).json()
        self.assertEqual([m["item_id"] for m in j["recommend"]["items"]], ["m-cola"])
        self.assertTrue(j["recommend"]["personal"])

    def test_owner_pages_open_and_menu_add_points_to_new_menu_targets(self):
        for page in ("today", "sales", "menu", "guests", "fl", "settings"):
            r = self.client.get(f"/seller/{S}/{page}")
            self.assertEqual(r.status_code, 200, (page, r.text[:300]))
        self.assertNotIn("/buyer/", self.client.get(f"/seller/{S}/today").text)  # no link out to a buyer web or other store
        r = self.client.post(f"/seller/{S}/menu", data={"title_text": "들기름 막국수", "display_price_minor": "9000", "section": "식사",
                                                       "description_text": "메밀면", "csrf_token": self._h()["X-CSRF-Token"]})
        self.assertIn("/guests?item=menu-", r.headers["location"])
        self.assertIn("들기름 막국수", self.client.get(r.headers["location"]).text)
        r = self.client.post(f"/seller/{S}/settings", data={"point_rate": "3", "open_hours": "11~21", "service_mode": "prepay",
                                                           "time_limit": "90", "store_intro": "", "csrf_token": self._h()["X-CSRF-Token"]})
        self.assertEqual(r.status_code, 303)
        floor = self.client.get(f"/pos/{S}/").text
        self.assertIn("＋ 매장 주문", floor)   # prepay counter
        self.assertNotIn("＋ 포장 주문", floor)  # takeout box left unticked
        self.assertIn("90분 넘음", floor)

    def test_owner_draws_the_floor_and_the_pos_shows_it(self):
        self.assertEqual(self.client.get(f"/seller/{S}/floor").status_code, 200)
        plan = {"zones": ["1층", "2층"], "items": [
            {"no": None, "kind": "table", "zone": "1층", "name": "A1", "seats": 2, "shape": "round", "x": 0, "y": 0, "w": 2, "h": 2},
            {"no": None, "kind": "table", "zone": "2층", "name": "201", "seats": 6, "shape": "booth", "x": 4, "y": 4, "w": 4, "h": 2},
            {"no": None, "kind": "fixture", "zone": "1층", "name": "", "seats": 0, "shape": "kitchen", "x": 10, "y": 0, "w": 5, "h": 3}]}
        self.assertEqual(self.client.post(f"/seller/{S}/floor", json=plan).status_code, 403)  # no CSRF
        r = self.client.post(f"/seller/{S}/floor", json=plan, headers=self._h())
        self.assertEqual(r.status_code, 200, r.text)
        saved = r.json()["plan"]
        self.assertEqual(saved["zones"], ["1층", "2층"])
        self.assertEqual(sorted(i["name"] for i in saved["items"]), ["201", "A1", "주방"])
        floor = self.client.get(f"/pos/{S}/").text
        self.assertIn("2층", floor)
        self.assertIn(">A1<", floor)
        self.assertEqual(floor.count("fp-table"), 2)
        bad = dict(plan, items=plan["items"] + [dict(plan["items"][0], x=1)])
        r = self.client.post(f"/seller/{S}/floor", json=bad, headers=self._h())
        self.assertEqual(r.status_code, 422)
        self.assertIn("두 번", r.json()["error"])
        no = next(i["no"] for i in saved["items"] if i["name"] == "201")
        r = self.client.get(f"/pos/{S}/tables/{no}")
        self.assertIn("201", self.client.get(r.headers["location"]).text)


class KioskTest(unittest.TestCase):
    """The customer kiosk: a staff member opens it once, then it works on its own cookie and can
    only touch its own orders; paying one is a purchase like any other."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        _db(root).close()
        from commerce.services.merchant_api import main
        settings = MerchantSettings(seller_id=S, feature_db_path=root / "f.sqlite", model_dir=root / "m", merchant_db_path=root / "orders.sqlite")
        self.runtime = FakeRecommenderRuntime(S)
        self.client = TestClient(main.create_app(settings, context_factory=lambda s: build_context(s, runtime_factory=lambda *a: self.runtime)),
                                 follow_redirects=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        r = self.client.post(f"/seller/{S}/signup", data={"username": "owner", "display_name": "한라 분식", "password": "pw-1234",
                                                         "business_reg_no": "1234567890", "business_open_date": "20200101", "business_rep_name": "홍길동"})
        self.assertEqual(r.status_code, 303, r.text)
        conn = orders_db.connect(root / "orders.sqlite", schemas=(pos_db.ensure_schema,))
        pos.save_settings(conn, S, point_rate=5, open_hours="", service_mode="prepay", theme="teal", kiosk_enabled=True)
        conn.close()
        self.client.cookies.clear()

    def _login(self):
        self.client.post(f"/seller/{S}/login", data={"username": "owner", "password": "pw-1234"})

    def test_a_number_that_is_not_a_number_is_refused_not_a_crash(self):
        self._login()
        token = re.search(r'"csrf": "([^"]+)"', self.client.get(f"/kiosk/{S}/").text).group(1)
        h = {"X-CSRF-Token": token}
        order = self.client.post(f"/kiosk/{S}/api/orders", json={"kind": "takeout"}, headers=h).json()["order"]["ticket_id"]
        r = self.client.post(f"/kiosk/{S}/api/orders/{order}/lines", json={"item_id": "m-kimchi", "quantity": "abc"}, headers=h)
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["error"], "숫자를 확인해 주세요.")
        j = self.client.post(f"/kiosk/{S}/api/orders/{order}/lines", json={"item_id": "m-kimchi"}, headers=h).json()
        line = j["order"]["lines"][0]["line_id"]
        r = self.client.post(f"/kiosk/{S}/api/orders/{order}/lines/{line}", json={"quantity": None}, headers=h)
        self.assertEqual(r.status_code, 422)

    def test_kiosk_needs_a_staff_member_once_then_runs_on_its_own_cookie(self):
        r = self.client.get(f"/kiosk/{S}/")
        self.assertEqual(r.status_code, 303)  # nobody: to the login
        self._login()
        r = self.client.get(f"/kiosk/{S}/")
        self.assertEqual(r.status_code, 200)
        self.assertIn(session.kiosk_cookie(S), r.cookies)
        token = re.search(r'"csrf": "([^"]+)"', r.text).group(1)
        kiosk = self.client.cookies.get(session.kiosk_cookie(S))
        self.client.cookies.clear()
        self.client.cookies.set(session.kiosk_cookie(S), kiosk)  # staff logged out; the device keeps its cookie
        self.assertEqual(self.client.get(f"/kiosk/{S}/").status_code, 200)
        h = {"X-CSRF-Token": token}
        j = self.client.post(f"/kiosk/{S}/api/orders", json={"kind": "takeout"}, headers=h).json()
        order = j["order"]["ticket_id"]
        self.assertEqual((j["order"]["channel"], j["order"]["kind"], j["order"]["call_no"]), ("kiosk", "takeout", 1))
        self.assertEqual(self.client.post(f"/kiosk/{S}/api/orders/{order}/lines", json={"item_id": "m-kimchi"}).status_code, 403)  # no token
        j = self.client.post(f"/kiosk/{S}/api/orders/{order}/lines", json={"item_id": "m-kimchi", "quantity": 2, "memo": "덜 맵게"}, headers=h).json()
        self.assertEqual(j["order"]["total"], 18000)
        self.assertEqual(j["recommend"]["cart_mode"], "together")
        self.assertEqual(j["recommend"]["items"], [])  # the cart is the only input: no member picks
        self.assertFalse(j["recommend"]["consent"])
        # D0036: no personal data of the buyer at the kiosk -- no phone number, points or consent
        for path, body in (("member", {"phone": "01055556666"}), ("consent", {"agree": True})):
            self.assertEqual(self.client.post(f"/kiosk/{S}/api/orders/{order}/{path}", json=body, headers=h).status_code, 404)
        page = self.client.get(f"/kiosk/{S}/").text
        for absent in ('id="k-phone"', 'id="k-pad"', "v-points", "point_rate", "휴대폰 번호를 누르면"):  # the reader's drawn phone (class k-phone) stays
            self.assertNotIn(absent, page)
        conn = orders_db.connect(Path(self.client.app.state.merchant.merchant_db_path), schemas=(pos_db.ensure_schema,))
        with self.assertRaises(ContractError) as refused:  # not even through the service layer
            pos.attach_member(conn, S, order, "01055556666")
        self.assertEqual(refused.exception.code, "FORBIDDEN")
        conn.close()
        j = self.client.post(f"/kiosk/{S}/api/orders/{order}/pay", json={"method": "card"}, headers=h).json()
        self.assertTrue(j["paid"])
        self.assertEqual(j["call_no"], 1)
        self.assertEqual(len(self.runtime.ingested_events), 1)  # the purchase reached B
        order2 = self.client.post(f"/kiosk/{S}/api/orders", json={"kind": "takeout"}, headers=h).json()["order"]["ticket_id"]
        self.client.post(f"/kiosk/{S}/api/orders/{order2}/lines", json={"item_id": "m-rice"}, headers=h)
        self.client.post(f"/kiosk/{S}/api/orders/{order2}/pay", json={"method": "card"}, headers=h)
        ids = sorted(e["customer_id_local"] for e in self.runtime.ingested_events.values())
        # every kiosk sale is anonymous and unlinkable: a fresh guest id per order
        self.assertEqual(len(ids), 2)
        self.assertTrue(all(i.startswith("guest-") for i in ids) and ids[0] != ids[1], ids)
        self.assertEqual(self.client.post(f"/kiosk/{S}/api/orders/{order}/pay", json={"method": "cash"}, headers=h).status_code, 422)
        # the kiosk cookie reaches nothing of the POS
        self.assertEqual(self.client.get(f"/pos/{S}/").status_code, 303)
        self.assertIn(self.client.post(f"/pos/{S}/api/tickets/{order}/refund", headers=h).status_code, (303, 403))  # not a staff session

    def test_kiosk_sees_only_kiosk_orders_and_drops_abandoned_ones(self):
        self._login()
        r = self.client.get(f"/kiosk/{S}/")
        token = re.search(r'"csrf": "([^"]+)"', r.text).group(1)
        h = {"X-CSRF-Token": token}
        pos_ticket = self.client.get(f"/pos/{S}/tables/1").headers["location"].rsplit("/", 1)[1]
        self.assertEqual(self.client.get(f"/kiosk/{S}/api/orders/{pos_ticket}", headers=h).status_code, 422)  # a table check is not its order
        j = self.client.post(f"/kiosk/{S}/api/orders", json={"kind": "dine_in"}, headers=h).json()
        old = j["order"]["ticket_id"]
        conn = orders_db.connect(Path(self.client.app.state.merchant.merchant_db_path), schemas=(pos_db.ensure_schema,))
        conn.execute("UPDATE pos_tickets SET opened_at = '2026-01-01T00:00:00.000000Z' WHERE ticket_id = ?", (old,)); conn.commit()
        self.assertEqual(pos.abandon_kiosk_orders(conn, S), 1)
        self.assertEqual(pos.view(conn, S, old)["status"], "void")
        conn.close()
        self.assertEqual(self.client.get(f"/kiosk/{S}/").status_code, 200)

    def test_kiosk_is_off_until_the_owner_turns_it_on(self):
        self._login()
        self.client.post(f"/seller/{S}/settings", data={"point_rate": "5", "open_hours": "", "service_mode": "prepay", "theme": "navy",
                                                       "csrf_token": session.csrf_token(self.client.cookies.get(session.seller_cookie(S)))})
        r = self.client.get(f"/kiosk/{S}/")
        self.assertIn("키오스크가 꺼져 있습니다", r.text)
        self.assertIn('data-theme="navy"', r.text)
        token = re.search(r'"csrf": "([^"]+)"', r.text).group(1)
        self.assertEqual(self.client.post(f"/kiosk/{S}/api/orders", json={}, headers={"X-CSRF-Token": token}).status_code, 409)


class MenuOptionsTest(unittest.TestCase):
    """Option groups on a menu: picks move the line's price and its memo, defaults go unsaid,
    and a choice the menu does not offer is refused."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = _db(Path(tmp.name))
        self.addCleanup(self.conn.close)
        from commerce.services.merchant_api import pos_options
        pos.set_item_options(self.conn, S, "m-kimchi", pos_options.groups_for("bunsik", "떡볶이", "떡볶이"))

    def test_picks_change_price_and_memo(self):
        t = pos.open_ticket(self.conn, S, table_no=1)["ticket_id"]
        pos.add_line(self.conn, S, t, "m-kimchi", 2, options={"맵기": "매운맛", "추가": ["치즈"], "양": "곱빼기"})
        pos.add_line(self.conn, S, t, "m-kimchi", 1, "덜 짜게")  # defaults: 보통/없음/보통
        v = pos.view(self.conn, S, t)
        lines = [l for l in v["lines"] if l["item_id_local"] == "m-kimchi"]
        self.assertEqual([(l["unit_price"], l["quantity"], l["memo"]) for l in lines],
                         [(9000 + 1000 + 1000, 2, "매운맛 · 치즈 +1,000 · 곱빼기 +1,000"), (9000, 1, "덜 짜게")])
        self.assertEqual(v["subtotal"], 11000 * 2 + 9000)
        self.assertEqual(pos.menu(self.conn, S)[0]["options"][0]["name"], "맵기") if pos.menu(self.conn, S)[0]["item_id"] == "m-kimchi" else None
        # the staff's request edit keeps the option words in front; more of a sent line keeps its options and price
        line = lines[0]
        pos.set_line_memo(self.conn, S, t, line["line_id"], "빨리 부탁")
        pos.send_to_kitchen(self.conn, S, t)
        pos.set_line_quantity(self.conn, S, t, line["line_id"], 3)
        after = [l for l in pos.view(self.conn, S, t)["lines"] if l["item_id_local"] == "m-kimchi"]
        self.assertEqual([(l["unit_price"], l["quantity"], l["memo"]) for l in after][0], (11000, 2, "매운맛 · 치즈 +1,000 · 곱빼기 +1,000 · 빨리 부탁"))
        self.assertEqual([(l["unit_price"], l["quantity"], l["memo"]) for l in after][-1], (11000, 1, "매운맛 · 치즈 +1,000 · 곱빼기 +1,000 · 빨리 부탁"))
        with self.assertRaises(ContractError):
            pos.add_line(self.conn, S, t, "m-kimchi", 1, options={"맵기": "엄청"})
        with self.assertRaises(ContractError):
            pos.add_line(self.conn, S, t, "m-kimchi", 1, options={"없는 그룹": "x"})


class ReviewFixesTest(unittest.TestCase):
    """Edge cases the review turned up: a discount cannot strand a part-paid check, a refund gives
    the visit and the stock back, re-closing a day keeps what was learned, a kiosk order goes
    stale by its last activity, a floor counter order is not opened twice."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = _db(Path(tmp.name))
        self.addCleanup(self.conn.close)
        self.runtime = FakeRecommenderRuntime(S)

    def test_discount_cannot_swallow_a_part_payment(self):
        t = pos.open_ticket(self.conn, S, table_no=1)["ticket_id"]
        pos.add_line(self.conn, S, t, "m-kimchi")  # 9,000
        pos.pay(self.conn, S, t, method="card", amount=7000, runtime=self.runtime)
        with self.assertRaises(ContractError):
            pos.set_discount(self.conn, S, t, amount=2000)
        pos.set_discount(self.conn, S, t, amount=1000)
        self.assertEqual(pos.view(self.conn, S, t)["due"], 1000)

    def test_refund_returns_visit_and_stock(self):
        from commerce.services.merchant_api import fulfillment
        fulfillment.set_stock(self.conn, S, "m-kimchi", 5)
        t = pos.open_ticket(self.conn, S, table_no=1)["ticket_id"]
        pos.add_line(self.conn, S, t, "m-kimchi", 2)
        m = pos.attach_member(self.conn, S, t, "01055556666")
        pos.pay(self.conn, S, t, method="card", runtime=self.runtime)
        self.assertEqual((fulfillment.stock_levels(self.conn, S)["m-kimchi"], pos.member(self.conn, S, m["member_id"])["visits"]), (3, 1))
        pos.refund(self.conn, S, t)
        self.assertEqual((fulfillment.stock_levels(self.conn, S)["m-kimchi"], pos.member(self.conn, S, m["member_id"])["visits"]), (5, 0))

    def test_reclosing_keeps_the_learning_record(self):
        day = pos.business_date(pos._now())
        pos.close_day(self.conn, S, day)
        pos.record_learning(self.conn, S, day, {"state": "done"})
        pos.close_day(self.conn, S, day)
        self.assertEqual(pos.closings(self.conn, S)[0]["learning"], {"state": "done"})

    def test_kiosk_order_goes_stale_by_last_activity(self):
        t = pos.open_ticket(self.conn, S, table_no=None, channel="kiosk", at="2026-01-01T00:00:00.000000Z")["ticket_id"]
        pos.add_line(self.conn, S, t, "m-kimchi", at="2026-01-01T00:09:00.000000Z")
        self.assertEqual(pos.abandon_kiosk_orders(self.conn, S, now="2026-01-01T00:15:00.000000Z"), 0)
        self.assertEqual(pos.abandon_kiosk_orders(self.conn, S, now="2026-01-01T00:20:00.000000Z"), 1)

    def test_floor_counter_order_is_not_opened_twice(self):
        a = pos.open_ticket(self.conn, S, table_no=None, kind="takeout", reuse_empty=True)["ticket_id"]
        b = pos.open_ticket(self.conn, S, table_no=None, kind="takeout", reuse_empty=True)["ticket_id"]
        self.assertEqual(a, b)
        pos.add_line(self.conn, S, a, "m-kimchi")
        c = pos.open_ticket(self.conn, S, table_no=None, kind="takeout", reuse_empty=True)["ticket_id"]
        self.assertNotEqual(a, c)

    def test_unsent_lines_reach_the_kitchen_with_the_last_payment(self):
        t = pos.open_ticket(self.conn, S, table_no=1)["ticket_id"]
        pos.add_line(self.conn, S, t, "m-kimchi")
        pos.send_to_kitchen(self.conn, S, t)
        pos.pay(self.conn, S, t, method="card", amount=4000, runtime=self.runtime)
        pos.add_line(self.conn, S, t, "m-cola")
        pos.pay(self.conn, S, t, method="card", runtime=self.runtime)
        v = pos.view(self.conn, S, t)
        self.assertEqual(v["status"], "paid")
        self.assertTrue(all(l["sent_at"] for l in v["lines"]))


class StoreSuggestionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = _db(Path(tmp.name))
        self.addCleanup(self.conn.close)
        self.runtime = FakeRecommenderRuntime(S)
        for n in range(6):  # kimchi stew with rice six times, cola twice alone
            t = pos.open_ticket(self.conn, S, table_no=1)["ticket_id"]
            pos.add_line(self.conn, S, t, "m-kimchi"); pos.add_line(self.conn, S, t, "m-rice")
            if n < 2:
                pos.add_line(self.conn, S, t, "m-cola")
            pos.pay(self.conn, S, t, method="card", runtime=self.runtime)

    def test_popularity_ranks_and_cart_based_suggestions_are_counted_not_predicted(self):
        ranks = pos.popularity(self.conn, S)
        self.assertEqual((ranks["m-kimchi"]["rank"], ranks["m-cola"]["rank"]), (1, 3))
        with_kimchi = pos.cart_suggestions(self.conn, S, ["m-kimchi"])
        self.assertEqual(with_kimchi[0]["item_id"], "m-rice")
        self.assertEqual((with_kimchi[0]["times"], with_kimchi[0]["with_title"]), (6, "김치찌개"))
        empty = pos.cart_suggestions(self.conn, S, [])
        self.assertEqual([m["item_id"] for m in empty][:2], ["m-kimchi", "m-rice"])
        self.assertIsNone(empty[0]["with_title"])

    def test_closing_keeps_what_the_pc_learned_and_counts_the_next_day(self):
        self.assertEqual(pos.events_since_last_closing(self.conn, S), 6)
        day = pos.business_date(pos._now())
        pos.close_day(self.conn, S, day)
        self.assertEqual(pos.events_since_last_closing(self.conn, S), 0)
        pos.record_learning(self.conn, S, day, {"state": "done", "results": {"text_relation": {"status": "installed"}}})
        days = pos.closings(self.conn, S)
        self.assertEqual((days[0]["day"], days[0]["count"], days[0]["learning"]["results"]["text_relation"]["status"]), (day, 6, "installed"))


class LegacyGateTest(unittest.TestCase):
    def test_buyer_web_and_lab_are_off_when_asked(self):
        import importlib
        from commerce.services.merchant_api import main
        self.addCleanup(importlib.reload, main)  # runs after the env patch below is gone
        with mock.patch.dict("os.environ", {"LEGACY_BUYER_SCREENS": "0"}):
            main = importlib.reload(main)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        settings = MerchantSettings(seller_id=S, feature_db_path=root / "f.sqlite", model_dir=root / "m",
                                    merchant_db_path=root / "orders.sqlite")
        runtime = FakeRecommenderRuntime(S)
        with TestClient(main.create_app(settings, context_factory=lambda s: build_context(s, runtime_factory=lambda *a: runtime)),
                        follow_redirects=False) as c:
            self.assertEqual(c.get(f"/buyer/{S}/").status_code, 404)
            self.assertEqual(c.get(f"/seller/{S}/compare").status_code, 404)
            self.assertEqual(c.get("/").headers["location"], f"/seller/{S}/today")


class RestaurantDatasetTest(unittest.TestCase):
    def test_small_store_is_deterministic_and_complete(self):
        from commerce.services.merchant_api import platform_dataset, restaurant_dataset as rd
        store = dataclasses.replace(rd.STORES[0], members=10, per_day=(4, 6), history_days=12)
        exports = []
        for _ in range(2):
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            conn = orders_db.connect(Path(tmp.name) / "orders.sqlite")
            self.addCleanup(conn.close)
            rd.seed_store(conn, "merchant-1", store, salt_secret="test-only-secret")
            exports.append(platform_dataset.export_seller_input(conn, "merchant-1"))
        self.assertEqual(exports[0], exports[1])
        s = rd.summary(conn, "merchant-1")
        self.assertGreater(s["tickets_paid"], 30)
        self.assertGreater(s["member_events"], 0)
        self.assertEqual(rd.seed_store(conn, "merchant-1", store)["tickets"], 0)  # a re-run adds nothing
        names = {r[0] for r in conn.execute("SELECT customer_id_local FROM orders")}
        self.assertTrue(any(n.startswith("m-") for n in names) and any(n.startswith("guest-") for n in names))

    def test_each_store_has_its_own_floor_and_counter_style(self):
        from commerce.services.merchant_api import restaurant_dataset as rd
        for store in rd.STORES:  # every drawn plan is one the editor would accept
            pos_layout._validate(rd.PLANS[store.key]())
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conn = orders_db.connect(Path(tmp.name) / "orders.sqlite")
        self.addCleanup(conn.close)
        hansik = dataclasses.replace(rd.STORES[0], members=8, per_day=(4, 6), history_days=6)
        bunsik = dataclasses.replace(rd.STORES[2], members=8, per_day=(4, 6), history_days=6)
        rd.seed_store(conn, "merchant-1", hansik)
        rd.seed_store(conn, "merchant-3", bunsik)
        self.assertEqual(pos_layout.plan(conn, "merchant-1")["zones"], ["홀", "방"])
        seats = {t["no"]: t["seats"] for t in pos_layout.tables(conn, "merchant-1")}
        for no, guests in conn.execute("SELECT table_no, guests FROM pos_tickets WHERE seller_id = 'merchant-1' AND table_no IS NOT NULL"):
            self.assertLessEqual(guests, seats[no])  # a party sits at a table that seats it
        self.assertEqual(pos.settings(conn, "merchant-3")["service_mode"], "prepay")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM pos_tickets WHERE seller_id = 'merchant-3' AND table_no IS NOT NULL").fetchone()[0], 0)
        self.assertGreater(conn.execute("SELECT MAX(call_no) FROM pos_tickets WHERE seller_id = 'merchant-3'").fetchone()[0], 1)
        # D0036: the kiosk store's kiosk orders carry no member; its POS counter orders still may
        kiosk = conn.execute("SELECT COUNT(*), COUNT(member_id) FROM pos_tickets WHERE seller_id = 'merchant-3' AND channel = 'kiosk'").fetchone()
        self.assertGreater(kiosk[0], 0)
        self.assertEqual(kiosk[1], 0)


class AuditFixesTest(unittest.TestCase):
    """What the 2026-11 code audit found: a refused payment sends nothing, a failed settling can
    be finished, declined members stay away from the model, revenue is what was kept."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = _db(Path(tmp.name))
        self.addCleanup(self.conn.close)
        self.t = pos.open_ticket(self.conn, S, table_no=1)["ticket_id"]
        pos.add_line(self.conn, S, self.t, "m-kimchi", 1)  # 9,000

    def test_a_screen_number_is_a_whole_number_or_a_refusal(self):
        self.assertEqual(pos.whole_number("3"), 3)
        for bad in ("abc", None, [], float("inf")):
            with self.assertRaises(ContractError) as caught:
                pos.whole_number(bad)
            self.assertEqual(caught.exception.field_path, "/number")

    def test_a_refused_payment_sends_nothing_to_the_kitchen(self):
        with self.assertRaises(ContractError):
            pos.pay(self.conn, S, self.t, method="cash", received=1000)
        self.assertEqual(pos.kitchen_queue(self.conn, S), [])
        self.assertEqual(pos.view(self.conn, S, self.t)["unsent"], 1)
        pos.pay(self.conn, S, self.t, method="cash", received=10000)
        self.assertEqual(len(pos.kitchen_queue(self.conn, S)), 1)

    def test_a_failed_settling_survives_a_consent_change_and_the_bill_cannot_move(self):
        m = pos.attach_member(self.conn, S, self.t, "01011112222")
        pos.set_consent(self.conn, S, self.t, True)
        with mock.patch.object(pos.orders_service, "transition_order", side_effect=RuntimeError("died")):
            with self.assertRaises(RuntimeError):
                pos.pay(self.conn, S, self.t, method="card")
        pos.set_consent(self.conn, S, self.t, False)
        for change in (lambda: pos.add_line(self.conn, S, self.t, "m-cola", 1), lambda: pos.set_discount(self.conn, S, self.t, amount=1000)):
            with self.assertRaises(ContractError) as caught:
                change()
            self.assertEqual(caught.exception.field_path, "/paid")
        v = pos.pay(self.conn, S, self.t, method="card")  # finishes, charges nothing more
        self.assertEqual((v["status"], v["paid"], len(v["payments"])), ("paid", 9000, 1))
        order = self.conn.execute("SELECT customer_id_local FROM orders WHERE seller_id = ?", (S,)).fetchone()
        self.assertEqual(order[0], m["member_id"])  # the order as first made

    def test_the_new_menu_page_asks_the_model_only_about_members_who_agreed(self):
        from commerce.services.merchant_api.routes_owner import menu_targets
        yes = pos.attach_member(self.conn, S, self.t, "01011112222")
        pos.set_consent(self.conn, S, self.t, True)
        no = pos.attach_member(self.conn, S, self.t, "01033334444")
        pos.set_consent(self.conn, S, self.t, False)
        pos.detach_member(self.conn, S, self.t)
        asked = []

        class Runtime:
            def predict_local(self, request, **_):
                asked.append(request["customer_id_local"])
                return {"fallback_reason": "no_customer_history", "items": [{"item_id_local": "m-cola", "score": 1.0}]}
        members = pos.members_overview(self.conn, S)
        out = menu_targets(self.conn, S, "m-cola", Runtime(), members)
        self.assertEqual(asked, [yes["member_id"]])
        self.assertNotIn(no["member_id"], asked)
        self.assertIsNone(out["ai"])  # B's popularity order is not a prediction for this member

    def test_revenue_keeps_discounts_and_drops_refunds(self):
        from commerce.services.merchant_api import sales
        pos.set_discount(self.conn, S, self.t, amount=1000)
        pos.pay(self.conn, S, self.t, method="card")
        other = pos.open_ticket(self.conn, S, table_no=2)["ticket_id"]
        pos.add_line(self.conn, S, other, "m-cola", 1)
        pos.pay(self.conn, S, other, method="card")
        pos.refund(self.conn, S, other)
        orders = orders_service.list_orders(self.conn, seller_id=S)
        stats = sales.summary(orders, {}, net=pos.order_net(self.conn, S))
        self.assertEqual((stats["revenue_today"], stats["orders_today"]), (8000, 1))

    def test_a_refund_is_counted_on_the_day_the_money_went_back(self):
        pos.pay(self.conn, S, self.t, method="card", at="2026-10-01T03:00:00.000000Z")
        pos.refund(self.conn, S, self.t, at="2026-10-02T03:00:00.000000Z")
        self.assertEqual(pos.day_summary(self.conn, S, "2026-10-01")["refunds"], 0)
        day = pos.day_summary(self.conn, S, "2026-10-02")
        self.assertEqual((day["refunds"], day["refunded_amount"]), (1, 9000))

    def test_stock_limits_the_line_and_a_refund_does_not_reopen_a_sold_out_menu(self):
        fulfillment.set_stock(self.conn, S, "m-cola", 1)
        with self.assertRaises(ContractError):
            pos.add_line(self.conn, S, self.t, "m-cola", 2)
        pos.pay(self.conn, S, self.t, method="card")
        fulfillment.set_stock(self.conn, S, "m-kimchi", 0)  # the owner marks it sold out
        pos.refund(self.conn, S, self.t)
        self.assertTrue(next(m for m in pos.menu(self.conn, S) if m["item_id"] == "m-kimchi")["sold_out"])


class PartialPaymentTest(unittest.TestCase):
    """B review on !49: a check paid in part could fall to nothing due and stay open for good
    (pay, void and refund all refused). Now the change is refused, and a partial payment can be
    taken back so the check can be voided or paid again."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / "orders.sqlite"
        self.conn = _db(Path(tmp.name))
        self.addCleanup(self.conn.close)
        self.t = pos.open_ticket(self.conn, S, table_no=1)["ticket_id"]
        pos.add_line(self.conn, S, self.t, "m-kimchi", 1)  # 9,000
        pos.add_line(self.conn, S, self.t, "m-cola", 1)    # 2,000
        pos.send_to_kitchen(self.conn, S, self.t)
        pos.pay(self.conn, S, self.t, method="card", amount=5000)

    def _line(self, item):
        return next(l["line_id"] for l in pos.view(self.conn, S, self.t)["lines"] if l["item_id_local"] == item)

    def test_a_change_below_what_was_paid_is_refused_and_rolled_back(self):
        with self.assertRaises(ContractError) as caught:
            pos.set_line_quantity(self.conn, S, self.t, self._line("m-kimchi"), 0)  # would leave 2,000 against 5,000 paid
        self.assertEqual(caught.exception.field_path, "/paid")
        v = pos.view(self.conn, S, self.t)
        self.assertEqual((v["total"], v["paid"], v["due"], v["status"]), (11000, 5000, 6000, "open"))
        self.assertFalse(any(l["state"] == "void" for l in v["lines"]))
        pos.set_line_quantity(self.conn, S, self.t, self._line("m-cola"), 0)  # 9,000 against 5,000 is still fine
        self.assertEqual(pos.view(self.conn, S, self.t)["due"], 4000)

    def test_a_partial_payment_can_be_cancelled_then_the_check_voided(self):
        with self.assertRaises(ContractError):
            pos.void_ticket(self.conn, S, self.t)
        pos.cancel_payments(self.conn, S, self.t)
        v = pos.view(self.conn, S, self.t)
        self.assertEqual((v["paid"], v["due"], v["status"]), (0, 11000, "open"))
        pos.set_line_quantity(self.conn, S, self.t, self._line("m-kimchi"), 0)  # allowed again
        pos.void_ticket(self.conn, S, self.t)
        self.assertEqual(pos.view(self.conn, S, self.t)["status"], "void")
        with self.assertRaises(ContractError):
            pos.cancel_payments(self.conn, S, self.t)

    def test_a_cancel_cannot_slip_between_the_last_payment_and_the_settling(self):
        """B review M1: the last payment is committed, then the order is placed and the check settled.
        A cancel from another device in that gap is refused; the check ends paid in full."""
        import threading
        other = orders_db.connect(self.db_path, schemas=(fulfillment.ensure_schema, pos_db.ensure_schema))
        self.addCleanup(other.close)
        in_gap, go_on, outcome = threading.Event(), threading.Event(), {}
        real_settle = pos._settle

        def slow_settle(*a, **k):
            in_gap.set()
            go_on.wait(5)
            return real_settle(*a, **k)

        def last_payment():
            conn = orders_db.connect(self.db_path, schemas=(fulfillment.ensure_schema, pos_db.ensure_schema))
            try:
                outcome["view"] = pos.pay(conn, S, self.t, method="card")  # the remaining 6,000
            finally:
                conn.close()
        with mock.patch.object(pos, "_settle", slow_settle):
            worker = threading.Thread(target=last_payment)
            worker.start()
            self.assertTrue(in_gap.wait(5))
            with self.assertRaises(ContractError) as caught:
                pos.cancel_payments(other, S, self.t)  # the bill is covered: settling, not cancellable
            self.assertEqual(caught.exception.field_path, "/paid")
            go_on.set()
            worker.join(5)
        v = pos.view(self.conn, S, self.t)
        self.assertEqual((v["status"], v["paid"], v["total"]), ("paid", 11000, 11000))
        self.assertTrue(v["order_id"])

    def test_a_payment_worked_out_before_a_cancel_stays_a_partial_payment(self):
        """The cancel lands first; the other device's payment (its due read before) is then a part
        payment of an open check, never a paid check without money."""
        stale = pos.view(self.conn, S, self.t)  # due 6,000 as the other device saw it
        pos.cancel_payments(self.conn, S, self.t)
        v = pos.pay(self.conn, S, self.t, method="card", amount=stale["due"])
        self.assertEqual((v["status"], v["paid"], v["due"]), ("open", 6000, 5000))

    def test_a_payment_on_an_older_total_cannot_overpay(self):
        stale = pos.view(self.conn, S, self.t)  # 11,000 total, 6,000 due
        pos.set_line_quantity(self.conn, S, self.t, self._line("m-cola"), 0)  # now 9,000 total, 4,000 due
        with self.assertRaises(ContractError):
            pos.pay(self.conn, S, self.t, method="card", amount=stale["due"])
        self.assertEqual(pos.view(self.conn, S, self.t)["paid"], 5000)

    def test_a_failed_settling_is_finished_by_the_next_pay(self):
        """B review S1: the last payment is saved, then the settling fails (the order step here).
        The check is open with nothing due; pay() then settles it on the same order, charging nothing."""
        real = orders_service.transition_order
        calls = []

        def fail_on_complete(*a, **k):
            calls.append(k["action"])
            if k["action"] == "complete" and calls.count("complete") == 1:
                raise RuntimeError("store PC lost power")
            return real(*a, **k)
        with mock.patch.object(orders_service, "transition_order", fail_on_complete):
            with self.assertRaises(RuntimeError):
                pos.pay(self.conn, S, self.t, method="card")  # the remaining 6,000
            v = pos.view(self.conn, S, self.t)
            self.assertEqual((v["status"], v["paid"], v["due"]), ("open", 11000, 0))
            v = pos.pay(self.conn, S, self.t, method="card")  # "결제 마무리"
        self.assertEqual((v["status"], v["paid"], v["total"]), ("paid", 11000, 11000))
        self.assertEqual(len(v["payments"]), 2)  # nothing more was charged
        order = orders_db.fetch_order(self.conn, S, v["order_id"])
        self.assertEqual(order["status"], "completed")
        self.assertEqual(calls, ["accept", "complete", "complete"])  # the same order went on from accepted

    def test_points_spent_come_back(self):
        m = pos.attach_member(self.conn, S, self.t, "01012345678")
        with self.conn:
            self.conn.execute("UPDATE pos_members SET points = 3000 WHERE seller_id = ? AND member_id = ?", (S, m["member_id"]))
        pos.pay(self.conn, S, self.t, method="points", amount=1000)
        pos.cancel_payments(self.conn, S, self.t)
        self.assertEqual(pos.member(self.conn, S, m["member_id"])["points"], 3000)
        self.assertEqual(pos.view(self.conn, S, self.t)["points_used"], 0)


class CartModelTest(unittest.TestCase):
    """The "같이 주문" tab asks the FL model through the regulars who ordered the cart's menus
    (cart_model): only consented members, never a pick behind fewer than three of them, and the
    counted pairs when the model cannot answer."""

    class _Runtime(FakeRecommenderRuntime):
        def __init__(self, seller_id, ranking, fail=None):
            super().__init__(seller_id)
            self.ranking, self.fail, self.asked = ranking, fail, []

        def predict_local(self, request, *, model_variant="text_relation", mode="auto"):
            self.asked.append(request["customer_id_local"])
            if isinstance(self.fail, Exception):
                raise self.fail
            items = [i for i in self.ranking if i in request["candidate_item_ids"]]
            return {"model_version": "model-test", "fallback_reason": self.fail,
                    "items": [{"item_id_local": i, "score": 1.0 / (n + 1)} for n, i in enumerate(items)]}

    def setUp(self):
        from commerce.services.merchant_api import cart_model
        cart_model.forget()
        self.addCleanup(cart_model.forget)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = _db(Path(tmp.name))
        self.addCleanup(self.conn.close)
        from commerce.services.merchant_api import shop_db
        shop_db.ensure_schema(self.conn)  # the screens put menu photos next to each pick
        self.members = {}
        for n, consent in enumerate((True, True, True, True, False), start=1):  # four agreed, one did not
            t = pos.open_ticket(self.conn, S, table_no=n)["ticket_id"]
            m = pos.attach_member(self.conn, S, t, "0101234%04d" % n)
            pos.set_consent(self.conn, S, t, consent)
            pos.add_line(self.conn, S, t, "m-kimchi", 1)
            pos.pay(self.conn, S, t, method="card")
            self.members[m["member_id"]] = consent

    def _recs(self, runtime, cart=("m-kimchi",)):
        from commerce.services.merchant_api import routes_pos
        return routes_pos.recommendations(self.conn, S, None, runtime, set(cart), cart=list(cart))

    def test_a_walk_in_gets_the_models_pick_from_consented_regulars(self):
        runtime = self._Runtime(S, ["m-kimchi", "m-rice", "m-cola"])
        r = self._recs(runtime)
        self.assertEqual(r["cart_mode"], "model")
        self.assertEqual(r["cart_people"], 4)
        picks = [m for m in r["cart"] if m.get("people")]
        self.assertTrue(picks and all(m["item_id"] != "m-kimchi" for m in r["cart"]))  # the cart's own menu left out
        self.assertEqual(picks[0]["people"], 4)
        self.assertEqual(sorted(runtime.asked), sorted(k for k, v in self.members.items() if v))  # never the one who said no

    def test_a_menu_everyone_is_given_is_not_this_carts_pick(self):
        """Three more regulars who never had 김치찌개; the model puts 콜라 first for everyone, but
        공기밥 only for the 김치찌개 people. 공기밥 is the cart's pick, 콜라 is not."""
        for n in (6, 7, 8):
            t = pos.open_ticket(self.conn, S, table_no=n)["ticket_id"]
            pos.attach_member(self.conn, S, t, "0101234%04d" % n)
            pos.set_consent(self.conn, S, t, True)
            pos.add_line(self.conn, S, t, "m-cola", 1)
            pos.pay(self.conn, S, t, method="card")
        kimchi_people = {k for k, v in self.members.items() if v}

        class ByPerson(self._Runtime):
            def predict_local(inner, request, **kw):
                inner.ranking = ["m-cola", "m-rice"] if request["customer_id_local"] in kimchi_people else ["m-cola"]
                return super().predict_local(request, **kw)
        r = self._recs(ByPerson(S, []))
        picks = [m["item_id"] for m in r["cart"] if m.get("people")]
        self.assertEqual((r["cart_mode"], picks), ("model", ["m-rice"]))

    def test_the_owner_page_bundles_pair_a_best_seller_with_the_models_pick(self):
        from commerce.services.merchant_api import cart_model
        got = cart_model.bundles(self.conn, S, self._Runtime(S, ["m-kimchi", "m-rice", "m-cola"]))
        self.assertEqual([(p["a"], p["b"]) for p in got], [("김치찌개", "공기밥"), ("김치찌개", "콜라")])
        self.assertEqual((got[0]["people"], got[0]["together"]), (4, 0))  # predicted, never paid together yet
        self.assertEqual(cart_model.bundles(self.conn, S, None), [])  # no model: the section stays empty
        self.assertEqual(len(cart_model.bundles(self.conn, S, self._Runtime(S, ["m-rice", "m-cola"]), most_per_menu=1)), 1)

    def test_fewer_than_three_people_keep_the_counted_pairs(self):
        with self.conn:
            self.conn.execute("UPDATE pos_members SET learning_consent = 0 WHERE member_id IN (%s)"
                              % ",".join("?" * 2), [k for k, v in self.members.items() if v][:2])
        runtime = self._Runtime(S, ["m-rice", "m-cola"])
        r = self._recs(runtime)
        self.assertEqual(r["cart_mode"], "together")
        self.assertEqual(runtime.asked, [])  # two consented regulars: the model is not even asked

    def test_no_model_keeps_the_counted_pairs(self):
        for fail in (RuntimeError("no model on this PC"), "no_shared_model"):
            from commerce.services.merchant_api import cart_model
            cart_model.forget()
            r = self._recs(self._Runtime(S, ["m-rice"], fail=fail))
            self.assertEqual(r["cart_mode"], "together", fail)
        self.assertEqual(self._recs(None)["cart_mode"], "together")

    def test_an_empty_cart_is_still_the_best_sellers(self):
        r = self._recs(self._Runtime(S, ["m-rice"]), cart=())
        self.assertEqual(r["cart_mode"], "popular")

    def test_the_answer_is_kept_a_minute(self):
        runtime = self._Runtime(S, ["m-rice", "m-cola"])
        self._recs(runtime)
        first = len(runtime.asked)
        self._recs(runtime)
        self.assertEqual(len(runtime.asked), first)


if __name__ == "__main__":
    unittest.main()
