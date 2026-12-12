"""What to add to this cart, picked by the FL model (the "같이 주문" tab on the POS and kiosk).

No buyer is identified (D0036; the membership feature is gone), and the model's request
(recommendation_request.v1) names a customer, not a cart. So the cart is turned into past
orders: this store's paid checks that held a menu of the cart, the ones closest to the cart
first. Every check is its own one-off customer for B (guest-<ticket>, pos_service), so B's
predict_local for one of them is the model's answer to "what comes after this basket". A
menu's score is how much higher the model ranks it after those orders than after the store's
other recent orders (mean 1/rank, the cart's menus left out): the model's ranking is mostly the
same for every basket in a small store, and the difference is what this cart adds. This reads
B's public API only. When B scores a cart directly (recommendation_request.v2, D0037; the
kiosk model G, D0038, decided in !107, wired into B's runtime by OQ24 !113) this indirection
goes away.

Nothing about a person is read or shown: the input is order baskets, and the screen gets a
count of orders. A pick is shown only when MIN_ORDERS of the cart's orders have it in their
model top TOP. Fewer orders, no model, a model that cannot answer, or nothing above the
others: None, and the screen keeps the counted pairs (pos_service.cart_suggestions). Each
order's ranking and each cart's answer are kept a minute.
"""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from typing import Any, Iterable, Optional

from commerce.services.merchant_api import orders_service

MIN_ORDERS = 3  # never a pick that stands on one or two past orders
MAX_ORDERS = 12  # the cart's orders and as many others; one predict_local each, about 10 ms apiece
MIN_LIFT = 0.001  # below this it is rounding noise: the model ranked the menu alike after every order
TOP = 5  # an order backs a pick when the menu is in the model's top five after it
_TTL = 60.0
_cache: dict[tuple, tuple[float, Optional[dict[str, Any]]]] = {}
_ranked: dict[tuple, tuple[float, Optional[tuple[str | None, list[str]]]]] = {}


class _NoModel(Exception):
    """The model cannot answer here (none installed, failed, or no store history)."""


def orders_for(conn, seller_id: str, cart: list[str]) -> tuple[list[str], list[str]]:
    """(the cart's orders, the comparison orders), each as the one-off customer ids B knows them by.

    The cart's orders are past paid checks holding a menu of the cart: most of the cart's menus
    first, then the fewest other menus (the basket closest to this cart), then the newest. The
    comparison orders are the newest checks holding none of them. Only one-off ids
    (`guest-<ticket>`, pos_service) are used, each once: an order under any other id (a buyer
    account of the legacy web, or a member id in a store database older than 2026-11-20 that the
    purge has not rewritten) would make B predict for a person, which D0036 rules out."""
    from commerce.services.merchant_api import pos_service as pos  # pos_service never imports this module
    wanted = set(cart)
    mine, others, seen = [], [], set()
    for basket in sorted(pos._completed_baskets(conn, seller_id), key=lambda b: b["at"], reverse=True):
        customer = basket["customer"]
        if not customer.startswith("guest-") or customer in seen:
            continue
        seen.add(customer)
        hit = len(wanted & set(basket["items"]))
        (mine if hit else others).append((-hit, len(basket["items"]) - hit, customer))
    mine.sort(key=lambda b: (b[0], b[1]))  # stable: newest first within equal closeness
    return [b[2] for b in mine[:MAX_ORDERS]], [b[2] for b in others[:MAX_ORDERS]]


def suggest(conn, seller_id: str, cart: Iterable[str], on_sale: dict[str, dict], runtime,
            limit: int = 4, exclude: Iterable[str] = ()) -> Optional[dict[str, Any]]:
    """{"items": [menu + orders, lift], "orders": n, "model": version}, or None (see the module doc)."""
    cart = sorted({c for c in cart if c in on_sale})
    if not cart or runtime is None:
        return None
    skip = set(cart) | set(exclude)
    key = (seller_id, tuple(cart), tuple(sorted(skip)), tuple(sorted(on_sale)), limit)
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    try:
        out = _ask(conn, seller_id, cart, on_sale, runtime, limit, skip)
    except _NoModel:
        out = None
    _cache[key] = (time.monotonic() + _TTL, out)
    return out


def _ranking(seller_id: str, customer: str, candidates: list[str], runtime) -> Optional[tuple[str | None, list[str]]]:
    """(model_version, menus best first) after one past order, or None when B has not got that order."""
    key = (seller_id, customer, tuple(candidates))
    hit = _ranked.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    try:
        rec = runtime.predict_local(orders_service.build_recommendation_request(
            seller_id, customer, candidate_item_ids=candidates, top_n=len(candidates)))
    except Exception:
        raise _NoModel()
    reason = rec.get("fallback_reason")
    if reason and reason != "no_customer_history":
        raise _NoModel()  # no shared model or no store history: not the model's pick
    out = None if reason else (rec.get("model_version"), [e["item_id_local"] for e in rec["items"]])
    _ranked[key] = (time.monotonic() + _TTL, out)
    return out


def _mean_inverse_rank(rankings: list[list[str]], skip: set[str]) -> dict[str, float]:
    total: dict[str, float] = defaultdict(float)
    for ranked in rankings:
        for rank, item in enumerate([i for i in ranked if i not in skip], start=1):
            total[item] += 1.0 / rank
    return {item: s / len(rankings) for item, s in total.items()} if rankings else {}


def _ask(conn, seller_id, cart, on_sale, runtime, limit, skip) -> Optional[dict[str, Any]]:
    cart_orders, other_orders = orders_for(conn, seller_id, cart)
    if len(cart_orders) < MIN_ORDERS:
        return None
    candidates = sorted(on_sale)
    mine = [r for r in (_ranking(seller_id, c, candidates, runtime) for c in cart_orders) if r]
    if len(mine) < MIN_ORDERS:
        return None
    others = [r for r in (_ranking(seller_id, c, candidates, runtime) for c in other_orders) if r]
    score = _mean_inverse_rank([r[1] for r in mine], skip)
    usual = _mean_inverse_rank([r[1] for r in others], skip) if len(others) >= MIN_ORDERS else {}
    backers: dict[str, int] = defaultdict(int)
    for _, ranked in mine:
        for item in [i for i in ranked if i not in skip][:TOP]:
            backers[item] += 1
    lift = {item: s - usual.get(item, 0.0) for item, s in score.items()}
    items = []
    for item, gain in sorted(lift.items(), key=lambda kv: (-kv[1], kv[0])):
        if gain < MIN_LIFT or backers[item] < MIN_ORDERS or item not in on_sale:
            continue
        items.append(dict(on_sale[item], orders=backers[item], lift=round(gain, 3)))
        if len(items) >= limit:
            break
    return {"items": items, "orders": len(mine), "model": mine[0][0]} if items else None


def forget(seller_id: Optional[str] = None) -> None:
    for store in (_cache, _ranked):
        for key in [k for k in store if seller_id is None or k[0] == seller_id]:
            store.pop(key, None)


def bundles(conn, seller_id: str, runtime, *, anchors: int = 8, per: int = 3, limit: int = 8,
            most_per_menu: int = 2) -> list[dict[str, Any]]:
    """The owner's "AI가 권하는 조합" (GCI's product bundling): for the store's best sellers, the
    model's pick for a cart holding just that menu (suggest()). Each pair carries how many of the
    cart's orders back it and how often the two were really paid together, so the screen shows
    the prediction next to the fact. A menu appears in at most `most_per_menu` pairs (rice goes
    with everything). Empty when the model cannot answer."""
    from commerce.services.merchant_api import pos_service as pos
    on_sale = {m["item_id"]: m for m in pos.menu(conn, seller_id) if not m["sold_out"]}
    ranks = pos.popularity(conn, seller_id)
    tops = [i for i, _ in sorted(ranks.items(), key=lambda kv: kv[1]["rank"]) if i in on_sale][:anchors]
    baskets = pos._completed_baskets(conn, seller_id)
    seen, used, out = set(), Counter(), []
    for anchor in tops:
        picked = suggest(conn, seller_id, [anchor], on_sale, runtime, limit=per)
        for m in (picked or {}).get("items", []):
            pair = frozenset((anchor, m["item_id"]))
            if pair in seen or used[anchor] >= most_per_menu or used[m["item_id"]] >= most_per_menu:
                continue
            seen.add(pair)
            used.update((anchor, m["item_id"]))
            a, b = on_sale[anchor]["title"], m["title"]
            together = sum(1 for basket in baskets if anchor in basket["items"] and m["item_id"] in basket["items"])
            out.append({"a": a, "b": b, "orders": m["orders"], "lift": m["lift"], "together": together})
    out.sort(key=lambda p: (-p["lift"], p["a"], p["b"]))
    return out[:limit]
