"""POS screens (/pos/{seller_id}/...) for the store's staff, and the JSON calls the order screen makes.

The POS is a seller staff session like the owner web (same login), so each store's POS only
ever sees its own tables, menu and members. JSON calls carry the session's CSRF token in the
X-CSRF-Token header.
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Any, Optional

from fastapi import Body, Depends, FastAPI, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from commerce.packages.contracts.errors import ContractError
from commerce.services.merchant_api import cart_model, orders_service, personalization, pos_db, pos_service as pos, session, shop_db
from commerce.services.merchant_api.routes_sns import ScreenDeps

ERRORS = {
    "/stock": "품절이거나 재고가 부족한 메뉴입니다.", "/phone": "휴대폰 번호 11자리를 확인해 주세요.", "/amount": "받을 금액을 확인해 주세요.",
    "/received": "받은 현금이 결제 금액보다 적습니다.", "/points": "쓸 수 있는 포인트보다 많습니다.", "/status": "이미 결제가 끝난 주문입니다.",
    "/table_no": "그 테이블은 지금 다른 주문이 있습니다.", "/lines": "담긴 메뉴가 없습니다.", "/discount": "할인 금액을 확인해 주세요.",
    "/member": "포인트를 쓴 주문은 회원을 바꿀 수 없습니다.", "/open_tickets": "아직 결제하지 않은 테이블이 있습니다.",
    "/table": "지금 배치도에 없는 테이블입니다. 사장님 화면의 테이블 배치를 확인해 주세요.",
    "/number": "숫자를 확인해 주세요.",
    "/paid": "받은 금액과 맞지 않습니다. 다 받은 주문은 '결제 마무리'를 먼저 눌러 주세요. 그 뒤 취소는 결제 취소(환불)로 합니다.",
}


def _today() -> str:
    return dt.datetime.now(pos.KST).date().isoformat()


def recommendations(conn, seller_id: str, member_id: Optional[str], runtime, exclude: set[str] = frozenset(),
                    cart: Optional[list[str]] = None) -> dict[str, Any]:
    """What the screens suggest next to an order.

    - `items`: B's ranking for this member (up to four, sold-out and already-ordered menus
      skipped; A knows stock, B does not). Each carries the menu's rank by sales (`pop_rank`)
      so a pick that is not simply a best seller is visible as the model's own.
    - `usual`: what this member ordered most (counted).
    - `cart`: for anyone, member or not, what to add to the cart. The FL model's pick when it can
      answer (cart_model: the regulars who ordered these menus, their predictions summed;
      `cart_mode` "model", `cart_people` how many stand behind it), else what the store's past
      checks ordered together with the cart (counted, "together"); with an empty cart, the best
      sellers ("popular").
    """
    menu = {m["item_id"]: m for m in pos.menu(conn, seller_id)}
    ranks = pos.popularity(conn, seller_id)
    picks, label, model = [], None, None
    consent = bool(member_id) and bool((pos.member(conn, seller_id, member_id) or {}).get("consent"))
    if member_id and consent:  # the model is asked only about customers who agreed to be learned from
        rec = orders_service.get_recommendations_for_display(conn, seller_id=seller_id, customer_id_local=member_id,
                                                            top_n=10, runtime=runtime)
        label = orders_service.recommendation_label(rec)
        model = rec.get("model_version")
        for e in rec["items"]:
            m = menu.get(e["item_id_local"])
            if m is None or m["sold_out"] or e["item_id_local"] in exclude:
                continue
            picks.append(dict(m, pop_rank=ranks.get(e["item_id_local"], {}).get("rank")))
            if len(picks) >= 4:
                break
    usual = pos.usual_menu(conn, seller_id, member_id) if member_id else []
    cart_based = pos.cart_suggestions(conn, seller_id, cart or [], exclude=exclude)
    cart_mode, cart_people = ("together" if cart else "popular"), None
    picked = cart_model.suggest(conn, seller_id, cart or [], {i: m for i, m in menu.items() if not m["sold_out"]},
                                runtime, exclude=exclude) if cart else None
    if picked:  # the model's picks first; counted pairs fill the rest, each keeping its own mark
        chosen = {m["item_id"] for m in picked["items"]}
        cart_based = [dict(m, pop_rank=ranks.get(m["item_id"], {}).get("rank")) for m in picked["items"]] +                      [m for m in cart_based if m["item_id"] not in chosen][:max(0, 4 - len(chosen))]
        cart_mode, cart_people = "model", picked["people"]
    photos = shop_db.photos(conn, seller_id)
    for group in (picks, usual, cart_based):
        for m in group:
            m["photo"] = photos.get(m["item_id"], [None])[0]
    return {"items": picks, "label": label, "model": model, "personal": consent and label is None, "consent": consent,
            "usual": usual, "cart": cart_based, "cart_mode": cart_mode, "cart_people": cart_people,
            "menu_count": len(menu), "differs": sum(1 for p in picks if (p.get("pop_rank") or 99) > 5)}


def register(app: FastAPI, d: ScreenDeps, templates: Jinja2Templates) -> None:
    def require_api(seller_id: str, request: Request) -> dict:
        staff = d.require_seller(seller_id, request)
        if not session.check_csrf(request.cookies.get(session.seller_cookie(seller_id)), request.headers.get("x-csrf-token")):
            raise ContractError("FORBIDDEN", "/csrf_token")
        return staff

    def state(conn, request: Request, seller_id: str, ticket_id: str, extra: Optional[dict] = None) -> JSONResponse:
        v = pos.view(conn, seller_id, ticket_id)
        cart = [l["item_id_local"] for l in v["lines"] if not l["voided_at"]]
        rec = recommendations(conn, seller_id, v["member_id"], request.app.state.merchant.runtime, set(cart), cart=cart)
        return JSONResponse({"ticket": v, "recommend": rec, **(extra or {})})

    def api(fn):
        """Run fn and turn a ContractError into a JSON message the order screen shows."""
        try:
            return fn()
        except ContractError as exc:
            return JSONResponse({"error": ERRORS.get(exc.field_path, "처리하지 못했습니다 (%s)" % exc.code), "code": exc.code},
                                status_code=409 if exc.code in ("ILLEGAL_STATE_TRANSITION", "DUPLICATE_EVENT") else 422)

    # --- screens ------------------------------------------------------------------

    @app.get("/pos/{seller_id}/")
    def pos_floor(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        pos.abandon_kiosk_orders(conn, seller_id)
        photos = shop_db.photos(conn, seller_id)
        idle = [{"title": m["title"], "price": m["price"], "photo": ("/media/%s/%s" % (seller_id, photos[m["item_id"]][0])) if photos.get(m["item_id"]) else None}
                for m in pos.cart_suggestions(conn, seller_id, [], limit=3)]  # the customer display's idle picture
        return templates.TemplateResponse(request, "floor.html", {
            "seller_id": seller_id, "staff": staff, "screen": "floor", "floor": pos.floor(conn, seller_id), "idle_picks": idle,
            "kitchen": len(pos.kitchen_queue(conn, seller_id)), "today": pos.day_summary(conn, seller_id, _today())})

    @app.get("/pos/{seller_id}/tables/{table_no}")
    def pos_table(seller_id: str, table_no: int, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        t = pos.open_ticket(conn, seller_id, table_no=table_no)
        return RedirectResponse(f"/pos/{seller_id}/tickets/{t['ticket_id']}", status_code=303)

    @app.get("/pos/{seller_id}/takeout")
    def pos_takeout(seller_id: str, conn=Depends(d.get_conn), staff=Depends(d.require_seller), kind: str = "takeout"):
        t = pos.open_ticket(conn, seller_id, table_no=None, kind="dine_in" if kind == "dine_in" else "takeout", reuse_empty=True)
        return RedirectResponse(f"/pos/{seller_id}/tickets/{t['ticket_id']}", status_code=303)

    @app.get("/pos/{seller_id}/tickets/{ticket_id}")
    def pos_ticket(seller_id: str, ticket_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        v = pos.view(conn, seller_id, ticket_id)
        if v["status"] != "open":
            return RedirectResponse(f"/pos/{seller_id}/receipts/{ticket_id}", status_code=303)
        items = pos.menu(conn, seller_id)
        cart = [l["item_id_local"] for l in v["lines"] if not l["voided_at"]]
        rec = recommendations(conn, seller_id, v["member_id"], request.app.state.merchant.runtime, set(cart), cart=cart)
        return templates.TemplateResponse(request, "ticket.html", {
            "seller_id": seller_id, "staff": staff, "screen": "ticket", "ticket": v, "menu": items,
            "sections": pos.sections(items), "recommend": rec, "memos": pos.MEMOS, "photos": shop_db.photos(conn, seller_id),
            "table_choices": pos.table_choices(conn, seller_id), "settings": pos.settings(conn, seller_id),
            "methods": pos.METHODS})

    @app.get("/pos/{seller_id}/receipts/{ticket_id}")
    def pos_receipt(seller_id: str, ticket_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        return templates.TemplateResponse(request, "receipt.html", {
            "seller_id": seller_id, "staff": staff, "screen": "receipt", "ticket": pos.view(conn, seller_id, ticket_id),
            "store": staff.get("display_name") or seller_id})

    @app.get("/pos/{seller_id}/kitchen")
    def pos_kitchen(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        pos.abandon_kiosk_orders(conn, seller_id)
        return templates.TemplateResponse(request, "kitchen.html", {
            "seller_id": seller_id, "staff": staff, "screen": "kitchen", "queue": pos.kitchen_queue(conn, seller_id),
            "now": dt.datetime.now(dt.timezone.utc)})

    @app.get("/pos/{seller_id}/close")
    def pos_close_screen(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller),
                         day: Optional[str] = None):
        day = day or pos.closing_day(conn, seller_id)
        summary = pos.day_summary(conn, seller_id, day)
        learning = (summary["closed"] or {}).get("learning_json")
        return templates.TemplateResponse(request, "close.html", {
            "seller_id": seller_id, "staff": staff, "screen": "close", "summary": summary,
            "learning": json.loads(learning) if learning else None, "running": personalization.last_run(seller_id),
            "open_tables": conn.execute("SELECT COUNT(*) FROM pos_tickets WHERE seller_id = ? AND status = 'open'",
                                        (seller_id,)).fetchone()[0],
            "error": request.query_params.get("e"), "pending": pos.events_since_last_closing(conn, seller_id)})

    @app.post("/pos/{seller_id}/close")
    def pos_close(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller_form),
                  day: str = Form("")):
        """Closing the day is the store's end of a learning day (team decision, 2026-10-14): the
        totals are kept, and the store's PC retrains its own last layer from its records right after, on the
        background job runner. That layer never leaves the PC; a round trains the shared part
        separately and sends only that, one closing day at a time. The day is the one the screen showed (after midnight
        that is still the day the sales belong to)."""
        try:
            day = dt.date.fromisoformat(day).isoformat() if day else pos.closing_day(conn, seller_id)
        except ValueError:
            day = pos.closing_day(conn, seller_id)
        if day > _today():
            day = _today()
        try:
            pos.close_day(conn, seller_id, day)
        except ContractError:
            return RedirectResponse(f"/pos/{seller_id}/close?day={day}&e=open", status_code=303)
        context = request.app.state.merchant
        db_path, sid = context.merchant_db_path, seller_id

        def keep(record):  # on the job thread: its own connection
            from commerce.services.merchant_api import orders_db
            c = orders_db.connect(db_path, schemas=(pos_db.ensure_schema,))
            try:
                pos.record_learning(c, sid, day, record)
            finally:
                c.close()
        started = personalization.start(context, on_done=keep)
        return RedirectResponse(f"/pos/{seller_id}/close?day={day}&learn={started}", status_code=303)

    # --- JSON calls from the order screen ----------------------------------------------

    @app.get("/pos/{seller_id}/api/tickets/{ticket_id}")
    def api_ticket(seller_id: str, ticket_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        return state(conn, request, seller_id, ticket_id)

    def mutate(seller_id: str, ticket_id: str, request: Request, conn, action, extra=None):
        def run():
            out = action()
            return state(conn, request, seller_id, ticket_id, extra(out) if extra else None)
        return api(run)

    @app.post("/pos/{seller_id}/api/tickets/{ticket_id}/lines")
    def api_add(seller_id: str, ticket_id: str, request: Request, payload: dict = Body(...), conn=Depends(d.get_conn),
                staff=Depends(require_api)):
        return mutate(seller_id, ticket_id, request, conn, lambda: pos.add_line(
            conn, seller_id, ticket_id, str(payload.get("item_id")), pos.whole_number(payload.get("quantity") or 1), payload.get("memo"),
            options=payload.get("options")))

    @app.post("/pos/{seller_id}/api/tickets/{ticket_id}/lines/{line_id}")
    def api_line(seller_id: str, ticket_id: str, line_id: str, request: Request, payload: dict = Body(...),
                 conn=Depends(d.get_conn), staff=Depends(require_api)):
        def act():
            if "memo" in payload:
                pos.set_line_memo(conn, seller_id, ticket_id, line_id, payload.get("memo"))
            if "quantity" in payload:
                pos.set_line_quantity(conn, seller_id, ticket_id, line_id, pos.whole_number(payload["quantity"]))
        return mutate(seller_id, ticket_id, request, conn, act)

    @app.post("/pos/{seller_id}/api/tickets/{ticket_id}/send")
    def api_send(seller_id: str, ticket_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(require_api)):
        return mutate(seller_id, ticket_id, request, conn, lambda: pos.send_to_kitchen(conn, seller_id, ticket_id),
                      lambda n: {"sent": n})

    @app.post("/pos/{seller_id}/api/tickets/{ticket_id}/member")
    def api_member(seller_id: str, ticket_id: str, request: Request, payload: dict = Body(...), conn=Depends(d.get_conn),
                   staff=Depends(require_api)):
        if payload.get("phone"):
            return mutate(seller_id, ticket_id, request, conn, lambda: pos.attach_member(conn, seller_id, ticket_id, payload["phone"]),
                          lambda m: {"member_new": m["visits"] == 0, "consent": bool(m["learning_consent"])})
        return mutate(seller_id, ticket_id, request, conn, lambda: pos.detach_member(conn, seller_id, ticket_id))

    @app.post("/pos/{seller_id}/api/tickets/{ticket_id}/consent")
    def api_consent(seller_id: str, ticket_id: str, request: Request, payload: dict = Body(...), conn=Depends(d.get_conn),
                    staff=Depends(require_api)):
        return mutate(seller_id, ticket_id, request, conn, lambda: pos.set_consent(conn, seller_id, ticket_id, bool(payload.get("agree"))),
                      lambda m: {"consent": m["consent"]})

    @app.post("/pos/{seller_id}/api/tickets/{ticket_id}/details")
    def api_details(seller_id: str, ticket_id: str, request: Request, payload: dict = Body(...), conn=Depends(d.get_conn),
                    staff=Depends(require_api)):
        def act():
            if "guests" in payload:
                pos.set_guests(conn, seller_id, ticket_id, pos.whole_number(payload["guests"]))
            if "discount" in payload or "discount_percent" in payload:
                pos.set_discount(conn, seller_id, ticket_id, amount=pos.whole_number(payload.get("discount") or 0),
                                 percent=pos.whole_number(payload.get("discount_percent") or 0))
            if payload.get("table_no"):
                pos.move_table(conn, seller_id, ticket_id, pos.whole_number(payload["table_no"]))
        return mutate(seller_id, ticket_id, request, conn, act)

    @app.post("/pos/{seller_id}/api/tickets/{ticket_id}/void")
    def api_void(seller_id: str, ticket_id: str, request: Request, payload: dict = Body(default={}), conn=Depends(d.get_conn),
                 staff=Depends(require_api)):
        return mutate(seller_id, ticket_id, request, conn, lambda: pos.void_ticket(conn, seller_id, ticket_id, payload.get("reason", "")),
                      lambda _: {"redirect": f"/pos/{seller_id}/"})

    @app.post("/pos/{seller_id}/api/tickets/{ticket_id}/payments/cancel")
    def api_cancel_payments(seller_id: str, ticket_id: str, request: Request, conn=Depends(d.get_conn),
                            staff=Depends(require_api)):
        return mutate(seller_id, ticket_id, request, conn, lambda: pos.cancel_payments(conn, seller_id, ticket_id))

    @app.post("/pos/{seller_id}/api/tickets/{ticket_id}/pay")
    def api_pay(seller_id: str, ticket_id: str, request: Request, payload: dict = Body(...), conn=Depends(d.get_conn),
                staff=Depends(require_api)):
        runtime = request.app.state.merchant.runtime

        def act():
            amount = payload.get("amount")
            received = payload.get("received")
            return pos.pay(conn, seller_id, ticket_id, method=str(payload.get("method")),
                           amount=pos.whole_number(amount) if amount not in (None, "") else None,
                           received=pos.whole_number(received) if received not in (None, "") else None, runtime=runtime)

        def extra(v):
            out = {"change": v.get("change")}
            if v["status"] == "paid":
                out["redirect"] = f"/pos/{seller_id}/receipts/{ticket_id}"
            return out
        return mutate(seller_id, ticket_id, request, conn, act, extra)

    @app.post("/pos/{seller_id}/api/lines/{line_id}/served")
    def api_served(seller_id: str, line_id: str, conn=Depends(d.get_conn), staff=Depends(require_api)):
        return api(lambda: (pos.serve_line(conn, seller_id, line_id), JSONResponse({"ok": True}))[1])

    @app.post("/pos/{seller_id}/api/tickets/{ticket_id}/refund")
    def api_refund(seller_id: str, ticket_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(require_api)):
        return mutate(seller_id, ticket_id, request, conn, lambda: pos.refund(conn, seller_id, ticket_id))
