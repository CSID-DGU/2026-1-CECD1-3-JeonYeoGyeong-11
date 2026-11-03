"""The customer kiosk (/kiosk/{seller_id}/...) of a counter-service store.

A kiosk is a device of the store, not a person: a staff member opens the kiosk page once on
that screen (logged in), which marks the browser with a kiosk cookie, and from then on the
page works with nobody logged in. The cookie lets a browser do only what a guest at a kiosk
can do -- start its own order, fill it, give a phone number for points if it wants to, pay
it (simulated card / easy pay, like the POS) -- and nothing else of the POS (no refunds, no
other checks, no owner screens). JSON calls carry the CSRF token bound to that cookie.

A kiosk order is an ordinary counter order (pos_service, channel "kiosk"): paying it is the
purchase, settled through the same path as the POS, so B learns from it exactly as from any
other check. Guests who give a number are members with the same salted-hash identity as at
the POS; guests who do not are walk-ins (a fresh customer id per order). Both get
suggestions: members from B's model, walk-ins from what the store's checks ordered together
with what is in the cart (counted). An order nobody finished is closed after ten minutes.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import Body, Depends, FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from commerce.packages.contracts.errors import ContractError
from commerce.services.merchant_api import pos_service as pos, session, shop_db
from commerce.services.merchant_api.routes_pos import ERRORS, recommendations
from commerce.services.merchant_api.routes_sns import ScreenDeps

KIOSK_COOKIE_DAYS = 30
PAY_METHODS = {"card": "카드", "easy": "간편결제"}  # what a kiosk can take (no cash drawer, no staff)


def register(app: FastAPI, d: ScreenDeps, templates: Jinja2Templates) -> None:
    def kiosk_device(seller_id: str, request: Request) -> Optional[dict]:
        body = session.unsign(request.cookies.get(session.kiosk_cookie(seller_id)))
        if body and body.get("seller_id") == seller_id and body.get("role") == "kiosk":
            return body
        return None

    def staff(seller_id: str, request: Request) -> Optional[dict]:
        account = session.unsign(request.cookies.get(session.seller_cookie(seller_id)))
        if account and account.get("seller_id") == seller_id and account.get("role") == "seller":
            return account
        return None

    def csrf_for(seller_id: str, request: Request) -> Optional[str]:
        """The token of whichever session the browser has: the kiosk cookie, else the staff one."""
        if kiosk_device(seller_id, request):
            return session.csrf_token(request.cookies.get(session.kiosk_cookie(seller_id)))
        if staff(seller_id, request):
            return session.csrf_token(request.cookies.get(session.seller_cookie(seller_id)))
        return None

    def require_api(seller_id: str, request: Request) -> dict:
        who = kiosk_device(seller_id, request) or staff(seller_id, request)
        if who is None or not session.check_csrf(
                request.cookies.get(session.kiosk_cookie(seller_id) if who.get("role") == "kiosk" else session.seller_cookie(seller_id)),
                request.headers.get("x-csrf-token")):
            raise ContractError("FORBIDDEN", "/csrf_token")
        return who

    def own_order(conn, seller_id: str, ticket_id: str) -> dict[str, Any]:
        """Only a kiosk order (never a table check), so the kiosk cookie reaches nothing else."""
        v = pos.view(conn, seller_id, ticket_id)
        if v.get("channel") != "kiosk":
            raise ContractError("NOT_FOUND", "/ticket_id")
        return v

    def state(conn, request: Request, seller_id: str, ticket_id: str, extra: Optional[dict] = None) -> JSONResponse:
        v = own_order(conn, seller_id, ticket_id)
        cart = [l["item_id_local"] for l in v["lines"] if not l["voided_at"]]
        rec = recommendations(conn, seller_id, v["member_id"], request.app.state.merchant.runtime, set(cart), cart=cart)
        return JSONResponse({"order": v, "recommend": rec, **(extra or {})})

    def api(fn):
        try:
            return fn()
        except ContractError as exc:
            return JSONResponse({"error": ERRORS.get(exc.field_path, "처리하지 못했습니다 (%s)" % exc.code), "code": exc.code},
                                status_code=409 if exc.code in ("ILLEGAL_STATE_TRANSITION", "DUPLICATE_EVENT") else 422)

    # --- the screen ---------------------------------------------------------------------

    @app.get("/kiosk/{seller_id}/")
    def kiosk_screen(seller_id: str, request: Request, conn=Depends(d.get_conn)):
        device, person = kiosk_device(seller_id, request), staff(seller_id, request)
        if device is None and person is None:
            return RedirectResponse(f"/seller/{seller_id}/login?next=%2Fkiosk%2F{seller_id}%2F", status_code=303)
        cfg = pos.settings(conn, seller_id)
        pos.abandon_kiosk_orders(conn, seller_id)
        items = pos.menu(conn, seller_id)
        photos = shop_db.photos(conn, seller_id)
        token = None
        if device is None:  # a staff member opened it: this browser is the store's kiosk from now on
            token = session.sign({"seller_id": seller_id, "role": "kiosk", "by": person.get("username")},
                                 max_age_seconds=KIOSK_COOKIE_DAYS * 24 * 3600)  # as long as the cookie itself
        # the page's CSRF token must match the cookie the JSON calls will carry: the new kiosk cookie when one is set now
        csrf = session.csrf_token(token) if token else csrf_for(seller_id, request)
        response = templates.TemplateResponse(request, "kiosk.html", {
            "seller_id": seller_id, "settings": cfg, "menu": items, "sections": pos.sections(items), "photos": photos,
            "methods": PAY_METHODS, "enabled": cfg["kiosk_enabled"], "is_staff": person is not None,
            "csrf_token": csrf or ""})
        if token:
            response.set_cookie(session.kiosk_cookie(seller_id), token, max_age=KIOSK_COOKIE_DAYS * 24 * 3600,
                                httponly=True, samesite="lax")
        return response

    # --- JSON calls the screen makes -------------------------------------------------------

    @app.post("/kiosk/{seller_id}/api/orders")
    def kiosk_start(seller_id: str, request: Request, payload: dict = Body(default={}), conn=Depends(d.get_conn),
                    who=Depends(require_api)):
        def run():
            cfg = pos.settings(conn, seller_id)
            if not cfg["kiosk_enabled"]:
                raise ContractError("ILLEGAL_STATE_TRANSITION", "/kiosk")
            kind = "takeout" if payload.get("kind") == "takeout" and cfg["takeout_enabled"] else "dine_in"
            t = pos.open_ticket(conn, seller_id, table_no=None, kind=kind, channel="kiosk")
            return state(conn, request, seller_id, t["ticket_id"])
        return api(run)

    @app.get("/kiosk/{seller_id}/api/orders/{ticket_id}")
    def kiosk_order(seller_id: str, ticket_id: str, request: Request, conn=Depends(d.get_conn), who=Depends(require_api)):
        return api(lambda: state(conn, request, seller_id, ticket_id))

    def mutate(seller_id, ticket_id, request, conn, action, extra=None):
        def run():
            own_order(conn, seller_id, ticket_id)
            out = action()
            return state(conn, request, seller_id, ticket_id, extra(out) if extra else None)
        return api(run)

    @app.post("/kiosk/{seller_id}/api/orders/{ticket_id}/lines")
    def kiosk_add(seller_id: str, ticket_id: str, request: Request, payload: dict = Body(...), conn=Depends(d.get_conn),
                  who=Depends(require_api)):
        return mutate(seller_id, ticket_id, request, conn, lambda: pos.add_line(
            conn, seller_id, ticket_id, str(payload.get("item_id")), pos.whole_number(payload.get("quantity") or 1), payload.get("memo"),
            options=payload.get("options")))

    @app.post("/kiosk/{seller_id}/api/orders/{ticket_id}/lines/{line_id}")
    def kiosk_line(seller_id: str, ticket_id: str, line_id: str, request: Request, payload: dict = Body(...),
                   conn=Depends(d.get_conn), who=Depends(require_api)):
        return mutate(seller_id, ticket_id, request, conn,
                      lambda: pos.set_line_quantity(conn, seller_id, ticket_id, line_id, pos.whole_number(payload.get("quantity", 0))))

    @app.post("/kiosk/{seller_id}/api/orders/{ticket_id}/member")
    def kiosk_member(seller_id: str, ticket_id: str, request: Request, payload: dict = Body(default={}), conn=Depends(d.get_conn),
                     who=Depends(require_api)):
        if payload.get("phone"):
            return mutate(seller_id, ticket_id, request, conn, lambda: pos.attach_member(conn, seller_id, ticket_id, payload["phone"]),
                          lambda m: {"member_new": m["visits"] == 0, "consent": bool(m["learning_consent"])})
        return mutate(seller_id, ticket_id, request, conn, lambda: pos.detach_member(conn, seller_id, ticket_id))

    @app.post("/kiosk/{seller_id}/api/orders/{ticket_id}/consent")
    def kiosk_consent(seller_id: str, ticket_id: str, request: Request, payload: dict = Body(default={}), conn=Depends(d.get_conn),
                      device=Depends(require_api)):
        return mutate(seller_id, ticket_id, request, conn, lambda: pos.set_consent(conn, seller_id, ticket_id, bool(payload.get("agree"))),
                      lambda m: {"consent": m["consent"]})

    @app.post("/kiosk/{seller_id}/api/orders/{ticket_id}/pay")
    def kiosk_pay(seller_id: str, ticket_id: str, request: Request, payload: dict = Body(...), conn=Depends(d.get_conn),
                  who=Depends(require_api)):
        runtime = request.app.state.merchant.runtime

        def act():
            method = str(payload.get("method"))
            if method not in PAY_METHODS:
                raise ContractError("INVALID_ENUM_VALUE", "/method")
            return pos.pay(conn, seller_id, ticket_id, method=method, runtime=runtime)  # the whole bill at once
        return mutate(seller_id, ticket_id, request, conn, act, lambda v: {"paid": v["status"] == "paid", "call_no": v.get("call_no")})

    @app.post("/kiosk/{seller_id}/api/orders/{ticket_id}/cancel")
    def kiosk_cancel(seller_id: str, ticket_id: str, request: Request, conn=Depends(d.get_conn), who=Depends(require_api)):
        def run():
            v = own_order(conn, seller_id, ticket_id)
            if v["status"] == "open":
                pos.void_ticket(conn, seller_id, ticket_id, "키오스크 취소")
            return JSONResponse({"ok": True})
        return api(run)
