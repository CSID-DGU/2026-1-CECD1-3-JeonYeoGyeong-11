"""The owner's web (/seller/{seller_id}/...) for a restaurant: today, sales, menu, menu pairs (what
sells together, counted, and what the shared model expects to), the floor plan, federated
learning, settings. Nothing here is about a person: the store keeps orders, not customers (D0036).

Everything here reads this store's orders.sqlite and asks this store's B runtime; there is no
link to any other store and no central view.
"""
from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any, Optional

from fastapi import Body, Depends, FastAPI, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse

from commerce.packages.contracts.errors import ContractError
from commerce.services.merchant_api import (cart_picks, fulfillment, model_status, orders_service, personalization, pos_layout,
                                            pos_service as pos, sales, session, shop_db, social_db)
from commerce.services.merchant_api.routes_sns import ScreenDeps

SHARED_GROUPS = {
    "text_only": ["text_proj", "fusion", "position", "sequence", "query_proj", "scorer"],
    "text_relation": ["text_proj", "fusion", "position", "sequence", "query_proj", "scorer", "time_mlp", "relation_mlp", "relation_pool"],
    "kiosk_cart": ["text_proj", "position", "sequence", "query_proj", "scorer", "prior_w", "scaler"],  # model G (D0038)
}
VARIANT_LABELS = {"text_relation": "텍스트+관계", "text_only": "텍스트", "kiosk_cart": "장바구니(키오스크 모델 G)"}


def _today() -> str:
    return dt.datetime.now(pos.KST).date().isoformat()


def _hours_chart(hours: dict[int, int]) -> dict[str, Any]:
    series = [{"date": "%02d" % h, "label": "%d시" % h, "revenue": hours.get(h, 0), "orders": 0} for h in range(10, 23)]
    return sales.bar_chart(series, max((s["revenue"] for s in series), default=0), width=640, height=170)


def release_info(model_dir: Optional[Path]) -> list[dict[str, Any]]:
    out = []
    installed = model_status.installed_models(model_dir)
    for variant, version in installed["variants"].items():
        info = {"variant": variant, "label": VARIANT_LABELS.get(variant, variant), "version": version,
                "size_kb": None, "groups": SHARED_GROUPS[variant]}
        if version and model_dir:
            try:
                rel = json.loads((Path(model_dir) / "base" / variant / version / "release.json").read_text(encoding="utf-8"))
                info["size_kb"] = round(rel.get("weights_size_bytes", 0) / 1024)
            except (OSError, ValueError):
                pass
        out.append(info)
    return out


def register(app: FastAPI, d: ScreenDeps) -> None:
    T = d.seller_templates

    @app.get("/seller/{seller_id}/today")
    def owner_today(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        today = _today()
        yesterday = (dt.date.fromisoformat(today) - dt.timedelta(days=1)).isoformat()
        s_today, s_yday = pos.day_summary(conn, seller_id, today), pos.day_summary(conn, seller_id, yesterday)
        orders = orders_service.list_orders(conn, seller_id=seller_id)
        titles = {i["item_id_local"]: i["title_text"] for i in orders_service.list_catalog_for_display(conn, seller_id=seller_id)}
        stats = sales.summary(orders, titles, net=pos.order_net(conn, seller_id))
        floor = pos.floor(conn, seller_id)
        context = request.app.state.merchant
        probe = cart_picks.probe(conn, seller_id, context.runtime)  # a cart of the best seller; no person
        return T.TemplateResponse(request, "today.html", {
            "seller_id": seller_id, "active_tab": "today", "staff": staff, "today": s_today, "yesterday": s_yday,
            "stats": stats, "chart": sales.bar_chart(stats["series"], stats["peak"]), "hours": _hours_chart(s_today["hours"]),
            "floor": floor, "kitchen": len(pos.kitchen_queue(conn, seller_id)),
            "model_ok": probe["ok"], "model_version": probe["model"],
            "model_g": bool(model_status.installed_models(context.model_dir)["variants"].get("kiosk_cart")),
            "low_stock": [(titles.get(i, i), n) for i, n in fulfillment.stock_levels(conn, seller_id).items() if n is not None and n <= 3]})

    @app.get("/seller/{seller_id}/sales")
    def owner_sales(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller), day: Optional[str] = None):
        try:
            day = dt.date.fromisoformat(day).isoformat() if day else _today()
        except ValueError:
            day = _today()
        prev = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
        nxt = (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()
        return T.TemplateResponse(request, "sales.html", {
            "seller_id": seller_id, "active_tab": "sales", "staff": staff, "day": day, "prev": prev,
            "next": nxt if nxt <= _today() else None, "summary": pos.day_summary(conn, seller_id, day),
            "tickets": pos.paid_tickets(conn, seller_id, day), "hours": _hours_chart(pos.day_summary(conn, seller_id, day)["hours"])})

    @app.get("/seller/{seller_id}/menu")
    def owner_menu(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        items = pos.menu(conn, seller_id)
        inactive = [i for i in orders_service.list_catalog_for_display(conn, seller_id=seller_id) if i["listing_status"] != "active"]
        orders = orders_service.list_orders(conn, seller_id=seller_id)
        titles = {i["item_id_local"]: i["title_text"] for i in orders_service.list_catalog_for_display(conn, seller_id=seller_id)}
        sold = {t["item_id_local"]: t["quantity"] for t in sales.summary(orders, titles, net=pos.order_net(conn, seller_id))["top_items"]}
        counts: dict[str, int] = {}
        for o in orders:
            if o["status"] == "completed":
                for it in o["items"]:
                    counts[it["item_id_local"]] = counts.get(it["item_id_local"], 0) + it["quantity"]
        return T.TemplateResponse(request, "menu.html", {
            "seller_id": seller_id, "active_tab": "menu", "staff": staff, "items": items, "sections": pos.sections(items),
            "inactive": inactive, "counts": counts, "sold30": sold, "saved": request.query_params.get("saved"),
            "photos": shop_db.photos(conn, seller_id)})

    @app.post("/seller/{seller_id}/menu")
    def owner_menu_add(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller_form),
                       title_text: str = Form(...), display_price_minor: int = Form(...), section: str = Form("식사"),
                       description_text: str = Form("")):
        if display_price_minor < 0 or not title_text.strip():
            raise ContractError("INVALID_TYPE", "/display_price_minor")
        item_id = "menu-" + uuid.uuid4().hex[:8]
        orders_service.register_catalog_item(
            conn, seller_id=seller_id, item_id_local=item_id, title_text=title_text.strip(),
            description_text=description_text.strip() or None, category_path=["식당", section.strip()[:20] or "식사"],
            display_price_minor=display_price_minor, runtime=request.app.state.merchant.runtime)
        return RedirectResponse(f"/seller/{seller_id}/menu?saved=new#m-{item_id}", status_code=303)

    @app.post("/seller/{seller_id}/menu/{item_id_local}/soldout")
    def owner_soldout(seller_id: str, item_id_local: str, conn=Depends(d.get_conn), staff=Depends(d.require_seller_form),
                      sold_out: str = Form("1")):
        fulfillment.set_stock(conn, seller_id, item_id_local, 0 if sold_out == "1" else None)
        return RedirectResponse(f"/seller/{seller_id}/menu?saved=stock#m-{item_id_local}", status_code=303)

    @app.get("/seller/{seller_id}/pairs")
    def owner_pairs(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        """Menus that go together: counted from the store's paid checks, and the shared model's
        picks next to them. Orders only; there is no customer list (D0036)."""
        return T.TemplateResponse(request, "pairs.html", {
            "seller_id": seller_id, "active_tab": "pairs", "staff": staff, "pairs": pos.menu_pairs(conn, seller_id),
            "ai_pairs": cart_picks.bundles(conn, seller_id, request.app.state.merchant.runtime)})

    @app.get("/seller/{seller_id}/fl")
    def owner_fl(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        context = request.app.state.merchant
        kept = {
            "orders": conn.execute("SELECT COUNT(*) FROM orders WHERE seller_id = ?", (seller_id,)).fetchone()[0],
            "tickets": conn.execute("SELECT COUNT(*) FROM pos_tickets WHERE seller_id = ? AND status IN ('paid', 'refunded')", (seller_id,)).fetchone()[0],
            "payments": conn.execute("SELECT COUNT(*) FROM pos_payments WHERE seller_id = ?", (seller_id,)).fetchone()[0],
        }
        fl_cfg = getattr(getattr(context.fl_client, "config", None), "enabled", False)
        return T.TemplateResponse(request, "fl.html", {
            "seller_id": seller_id, "active_tab": "fl", "staff": staff, "releases": release_info(context.model_dir),
            "encoder": model_status.installed_models(context.model_dir)["encoder"], "kept": kept,
            "delivery": orders_service.delivery_summary(conn, seller_id=seller_id), "fl_enabled": bool(fl_cfg),
            "personalization": personalization.last_run(seller_id), "notice": request.query_params.get("p"),
            "closings": pos.closings(conn, seller_id, 7), "pending": pos.events_since_last_closing(conn, seller_id)})

    @app.get("/seller/{seller_id}/fl/round")
    def owner_fl_round(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        """A full-screen picture of one round for a demo screen: a concept drawing with this store's
        own counts only (no other store's data is on this PC)."""
        return T.TemplateResponse(request, "fl_round.html", {
            "seller_id": seller_id, "staff": staff, "pending": pos.events_since_last_closing(conn, seller_id),
            "releases": release_info(request.app.state.merchant.model_dir), "closings": pos.closings(conn, seller_id, 3)})

    @app.get("/seller/{seller_id}/settings")
    def owner_settings(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        return T.TemplateResponse(request, "settings.html", {
            "seller_id": seller_id, "active_tab": "settings", "staff": staff, "pos": pos.settings(conn, seller_id),
            "store": social_db.get_store_settings(conn, seller_id), "saved": request.query_params.get("saved"),
            "themes": pos.THEMES})

    @app.post("/seller/{seller_id}/settings")
    def owner_settings_save(seller_id: str, conn=Depends(d.get_conn), staff=Depends(d.require_seller_form),
                            open_hours: str = Form(""), store_intro: str = Form(""),
                            service_mode: str = Form("postpay"), takeout_enabled: str = Form(""), time_limit: int = Form(0),
                            theme: str = Form("olive"), kiosk_enabled: str = Form("")):
        pos.save_settings(conn, seller_id, open_hours=open_hours, service_mode=service_mode,
                          takeout_enabled=bool(takeout_enabled), time_limit=time_limit, theme=theme,
                          kiosk_enabled=bool(kiosk_enabled))
        current = social_db.get_store_settings(conn, seller_id)
        with conn:
            social_db.save_store_settings(conn, seller_id, current["group_discount_pct"], current["group_min_target"], store_intro)
        return RedirectResponse(f"/seller/{seller_id}/settings?saved=1", status_code=303)

    @app.get("/seller/{seller_id}/floor")
    def owner_floor(seller_id: str, request: Request, conn=Depends(d.get_conn), staff=Depends(d.require_seller)):
        busy = [r[0] for r in conn.execute("SELECT table_no FROM pos_tickets WHERE seller_id = ? AND status = 'open' "
                                           "AND table_no IS NOT NULL", (seller_id,))]
        return T.TemplateResponse(request, "floor_edit.html", {
            "seller_id": seller_id, "active_tab": "floor", "staff": staff, "plan": pos_layout.plan(conn, seller_id),
            "busy": busy, "shapes": pos_layout.TABLE_SHAPES, "fixtures": pos_layout.FIXTURES, "settings": pos.settings(conn, seller_id)})

    @app.post("/seller/{seller_id}/floor")
    def owner_floor_save(seller_id: str, request: Request, payload: dict = Body(...), conn=Depends(d.get_conn),
                         staff=Depends(d.require_seller)):
        if not session.check_csrf(request.cookies.get(session.seller_cookie(seller_id)), request.headers.get("x-csrf-token")):
            return JSONResponse({"error": "화면이 오래됐어요. 새로고침한 뒤 다시 저장해 주세요."}, status_code=403)
        try:
            plan = pos_layout.save(conn, seller_id, payload)
        except pos_layout.LayoutError as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        return JSONResponse({"ok": True, "plan": plan})
