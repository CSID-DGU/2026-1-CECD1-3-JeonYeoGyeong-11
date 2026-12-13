"""What to add to this cart, scored by the FL model G (the "같이 주문" tab on the POS and kiosk,
the owner's "AI가 권하는 조합").

The cart is sent as it is: recommendation_request.v2 (`cart_item_ids`, D0037) to B's
predict_local, which routes by schema_version to the installed kiosk_cart base (architecture
version 3, model G, D0038·D0039; interfaces.md §4.2). No buyer is identified (D0036): the request
carries the seller, the cart and the on-sale candidates, nothing about a person, and B's answer
is a ranking of the candidates with `score_semantics` add_to_cart. The `model_variant` argument
does not pick the model for a v2 request and `mode=personalized` is NOT_FOUND, so neither is
given.

A pick is shown only when the model really scored the cart: a fallback answer (`no_shared_model`
while B has no kiosk_cart base yet, `unknown_cart_items`), a runtime that cannot answer, or no
runtime at all gives None, and the screen keeps the counted pairs (pos_service.cart_suggestions).
Each cart's answer is kept a minute.
"""
from __future__ import annotations

import logging
import time
from collections import Counter
from typing import Any, Iterable, Optional

from commerce.services.merchant_api import orders_service

_TTL = 60.0
_cache: dict[tuple, tuple[float, Optional[dict[str, Any]]]] = {}
_log = logging.getLogger(__name__)


def suggest(conn, seller_id: str, cart: Iterable[str], on_sale: dict[str, dict], runtime,
            limit: int = 4, exclude: Iterable[str] = ()) -> Optional[dict[str, Any]]:
    """{"items": [menu + score], "model": version}, or None when the model did not score the cart.

    `on_sale` maps menu id -> menu row (pos_service.menu, sold-out rows left out); the candidates
    are the on-sale menus that are not in the cart and not excluded. B must already know every
    candidate: one on-sale menu that has not reached B yet (no delivered event names it) makes B
    answer NOT_FOUND, and this store's carts fall back to the aggregate pairs until it is
    delivered."""
    cart = sorted({c for c in cart if c in on_sale})
    if not cart or runtime is None:
        return None
    skip = set(cart) | set(exclude)
    candidates = sorted(i for i in on_sale if i not in skip)
    if not candidates:
        return None
    key = (seller_id, tuple(cart), tuple(candidates), limit)
    hit = _cache.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    out = _ask(seller_id, cart, candidates, on_sale, runtime, limit)
    _cache[key] = (time.monotonic() + _TTL, out)
    return out


def _ask(seller_id, cart, candidates, on_sale, runtime, limit) -> Optional[dict[str, Any]]:
    request = orders_service.build_cart_recommendation_request(seller_id, cart, candidate_item_ids=candidates, top_n=limit)
    try:
        rec = runtime.predict_local(request)
    except Exception as exc:  # B stub, no runtime feature, or a failure: the screen keeps the counted pairs
        _log.info("cart model did not answer: %s", exc)
        return None
    if rec.get("fallback_reason") or rec.get("is_cold_start"):
        return None  # B's popularity fallback is not the model's pick (interfaces.md §4.2)
    items = [dict(on_sale[e["item_id_local"]], score=round(float(e["score"]), 4), ai=True)
             for e in rec.get("items", []) if e["item_id_local"] in on_sale and e["item_id_local"] in candidates][:limit]
    return {"items": items, "model": rec.get("model_version")} if items else None


def probe(conn, seller_id: str, runtime) -> dict[str, Any]:
    """{"ok": bool, "model": version or None}: does the model score a cart here? The cart is the
    store's best seller (or its first on-sale menu); nothing about a person is sent."""
    from commerce.services.merchant_api import pos_service as pos  # pos_service never imports this module
    on_sale = {m["item_id"]: m for m in pos.menu(conn, seller_id) if not m["sold_out"]}
    if len(on_sale) < 2 or runtime is None:
        return {"ok": False, "model": None}
    ranks = pos.popularity(conn, seller_id)
    anchor = min(on_sale, key=lambda i: (ranks.get(i, {}).get("rank", 10 ** 6), i))
    picked = suggest(conn, seller_id, [anchor], on_sale, runtime, limit=1)
    return {"ok": picked is not None, "model": (picked or {}).get("model")}


def bundles(conn, seller_id: str, runtime, *, anchors: int = 8, per: int = 3, limit: int = 8,
            most_per_menu: int = 2) -> list[dict[str, Any]]:
    """The owner's "AI가 권하는 조합" (GCI's product bundling): for the store's best sellers, the
    model's pick for a cart holding just that menu (suggest()). Each pair carries the model's
    score and how often the two were really paid together, so the screen shows the prediction
    next to the fact. A menu appears in at most `most_per_menu` pairs (rice goes with
    everything). Empty when the model cannot answer."""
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
            out.append({"a": a, "b": b, "score": m["score"], "together": together})
    out.sort(key=lambda p: (-p["score"], p["a"], p["b"]))
    return out[:limit]


def forget(seller_id: Optional[str] = None) -> None:
    for key in [k for k in _cache if seller_id is None or k[0] == seller_id]:
        _cache.pop(key, None)
