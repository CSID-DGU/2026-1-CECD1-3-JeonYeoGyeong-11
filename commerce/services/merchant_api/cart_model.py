"""What to add to this cart, picked by the FL model (the "같이 주문" tab on the POS and kiosk).

The model's request (recommendation_request.v1) names a customer, not a cart, so the cart is
turned into customers: the store's regulars who agreed to be learned from and for whom a menu in
the cart is typical (the share of their visits that held one). B's predict_local ranks the menus
for each of them. A menu's score is how much higher those people rank it than the store's other
consented regulars do (mean 1/rank, the cart's menus left out): the model's ranking is mostly the
same for everyone in a small store, and the difference is what this cart adds. The result is what
the model expects people who order this cart to take next, shown to any guest, member or not.
This is the GCI paper's "recommendation as a source": the same per-customer prediction, read
another way, through B's public API only.

D0036: the kiosk buyer is never identified -- the cart is the only input from them, and the
people asked are the store's POS regulars who agreed to be learned from. When B scores a cart
directly (recommendation_request.v2, D0037, OQ22) this indirection goes away.

Privacy: only consented members are asked, a pick is shown only when MIN_PEOPLE of the cart's
people have it in their top TOP, and nothing about who they are reaches the screen (only a count).
Fewer people, no model, a model that cannot answer, or nothing above the others: None, and the
screen keeps the counted pairs (pos_service.cart_suggestions). Each person's ranking and each
cart's answer are kept a minute.
"""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from typing import Any, Iterable, Optional

from commerce.services.merchant_api import orders_service

MIN_PEOPLE = 3  # never a pick that stands on one or two customers
MAX_PEOPLE = 12  # cart people and as many others; one predict_local each, about 10 ms apiece
MIN_LIFT = 0.001  # below this it is rounding noise: everyone asked ranked the menu alike
TOP = 5  # a menu backs a person's pick when it is in their model top five
_TTL = 60.0
_cache: dict[tuple, tuple[float, Optional[dict[str, Any]]]] = {}
_ranked: dict[tuple, tuple[float, Optional[tuple[str | None, list[str]]]]] = {}


class _NoModel(Exception):
    """The model cannot answer here (none installed, failed, or no store history)."""


def people_for(conn, seller_id: str, cart: list[str]) -> list[str]:
    """Consented members for whom the cart's menus are typical: the share of their paid visits
    that held one of them, highest first (then more such visits)."""
    marks = ",".join("?" * len(cart))
    found = conn.execute(
        "SELECT t.member_id, COUNT(DISTINCT CASE WHEN l.item_id_local IN (%s) THEN t.ticket_id END) AS hit, "
        "COUNT(DISTINCT t.ticket_id) AS visits FROM pos_tickets t "
        "JOIN pos_lines l ON l.seller_id = t.seller_id AND l.ticket_id = t.ticket_id "
        "JOIN pos_members m ON m.seller_id = t.seller_id AND m.member_id = t.member_id "
        "WHERE t.seller_id = ? AND t.status = 'paid' AND m.learning_consent = 1 AND l.voided_at IS NULL "
        "GROUP BY t.member_id HAVING hit > 0 "
        "ORDER BY CAST(hit AS REAL) / visits DESC, hit DESC, t.member_id LIMIT ?" % marks,
        (*cart, seller_id, MAX_PEOPLE)).fetchall()
    return [r["member_id"] for r in found]


def others_for(conn, seller_id: str, people: list[str]) -> list[str]:
    """The comparison group: other consented members who paid, most visits first."""
    marks = ",".join("?" * len(people)) or "''"
    found = conn.execute(
        "SELECT member_id FROM pos_members WHERE seller_id = ? AND learning_consent = 1 AND visits > 0 "
        "AND member_id NOT IN (%s) ORDER BY visits DESC, member_id LIMIT ?" % marks,
        (seller_id, *people, MAX_PEOPLE)).fetchall()
    return [r["member_id"] for r in found]


def suggest(conn, seller_id: str, cart: Iterable[str], on_sale: dict[str, dict], runtime,
            limit: int = 4, exclude: Iterable[str] = ()) -> Optional[dict[str, Any]]:
    """{"items": [menu + people, lift], "people": n, "model": version}, or None (see the module doc)."""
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


def _ranking(seller_id: str, member_id: str, candidates: list[str], runtime) -> Optional[tuple[str | None, list[str]]]:
    """(model_version, menus best first) for one member, or None when the model has no history for them."""
    key = (seller_id, member_id, tuple(candidates))
    hit = _ranked.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    try:
        rec = runtime.predict_local(orders_service.build_recommendation_request(
            seller_id, member_id, candidate_item_ids=candidates, top_n=len(candidates)))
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
    people = people_for(conn, seller_id, cart)
    if len(people) < MIN_PEOPLE:
        return None
    candidates = sorted(on_sale)
    mine = [r for r in (_ranking(seller_id, m, candidates, runtime) for m in people) if r]
    if len(mine) < MIN_PEOPLE:
        return None
    others = [r for r in (_ranking(seller_id, m, candidates, runtime) for m in others_for(conn, seller_id, people)) if r]
    score = _mean_inverse_rank([r[1] for r in mine], skip)
    usual = _mean_inverse_rank([r[1] for r in others], skip) if len(others) >= MIN_PEOPLE else {}
    backers: dict[str, int] = defaultdict(int)
    for _, ranked in mine:
        for item in [i for i in ranked if i not in skip][:TOP]:
            backers[item] += 1
    lift = {item: s - usual.get(item, 0.0) for item, s in score.items()}
    items = []
    for item, gain in sorted(lift.items(), key=lambda kv: (-kv[1], kv[0])):
        if gain < MIN_LIFT or backers[item] < MIN_PEOPLE or item not in on_sale:
            continue
        items.append(dict(on_sale[item], people=backers[item], lift=round(gain, 3)))
        if len(items) >= limit:
            break
    return {"items": items, "people": len(mine), "model": mine[0][0]} if items else None


def forget(seller_id: Optional[str] = None) -> None:
    for store in (_cache, _ranked):
        for key in [k for k in store if seller_id is None or k[0] == seller_id]:
            store.pop(key, None)


def bundles(conn, seller_id: str, runtime, *, anchors: int = 8, per: int = 3, limit: int = 8,
            most_per_menu: int = 2) -> list[dict[str, Any]]:
    """The owner's "AI가 권하는 조합" (GCI's product bundling): for the store's best sellers, the
    model's pick for a cart holding just that menu (suggest()). Each pair carries how many of the
    cart's people back it and how often the two were really paid together, so the screen shows
    the prediction next to the fact. A menu appears in at most `most_per_menu` pairs (rice goes
    with everything). Empty when the model cannot answer."""
    from commerce.services.merchant_api import pos_service as pos  # pos_service never imports this module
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
            out.append({"a": a, "b": b, "people": m["people"], "lift": m["lift"], "together": together})
    out.sort(key=lambda p: (-p["lift"], p["a"], p["b"]))
    return out[:limit]
