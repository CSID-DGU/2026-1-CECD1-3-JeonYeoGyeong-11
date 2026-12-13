"""A restaurant POS on top of A's order path.

The counter works like a real POS: pick a table (or takeout), take the order, send it to the
kitchen, add more later, settle the bill in one or several payments (card, cash with change,
easy pay, transfer), print a receipt.
Settling a ticket is the moment the purchase happens: the ticket's lines become one ordinary
A order that is accepted and completed at once, so the purchase_event reaches B through the
same outbox as every other order (interfaces.md §2). Nothing else about the ticket goes to B.

No buyer is ever identified (D0036; the membership feature was removed after the 2026-11-17
meeting): the POS and the kiosk take no phone number, keep no member, points or consent. A's
own order table still needs a customer_id_local, so every check gets its own one-off id
(guest-<ticket>); the purchase goes to B as purchase_event.v2, which has no buyer field at all
(D0037), so B learns from the basket and can never link two visits.

Refunds: a refunded ticket keeps its completed order, because purchase_event has no
retraction (a team decision if one is wanted); the screen says so.
"""
from __future__ import annotations

import datetime as dt
import json
import uuid
from collections import Counter, defaultdict
from typing import Any, Iterable, Optional

from commerce.packages.contracts.errors import ContractError
from commerce.services.merchant_api import fulfillment, orders_db, orders_service, pos_layout, pos_options
from commerce.services.merchant_api.pos_db import row, rows

KST = dt.timezone(dt.timedelta(hours=9))
METHODS = {"card": "카드", "cash": "현금", "easy": "간편결제", "transfer": "계좌이체"}
OLD_METHOD_LABEL = "기타(이전 기록)"  # a payment method no longer offered, kept in an older store database
KINDS = {"dine_in": "매장", "takeout": "포장"}
SERVICE_MODES = {"postpay": "후불 (식사 후 결제)", "prepay": "선불 (주문할 때 결제)"}
CHANNELS = {"pos": "POS", "kiosk": "키오스크"}
# Colour themes an owner can pick for their screens (CSS [data-theme] in style.css).
THEMES = {"olive": "올리브", "charcoal": "차콜", "navy": "네이비", "terracotta": "테라코타", "teal": "틸", "plum": "플럼"}
_NS = uuid.UUID("2b1f7c61-8a1e-5d4b-9c3e-6f7a8b9c0d1e")
MEMOS = ("덜 맵게", "맵게", "곱빼기", "양 적게", "얼음 적게", "따로 포장", "빨리 부탁")


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))


def business_date(ts: str) -> str:
    return _parse(ts).astimezone(KST).date().isoformat()


def _id(*parts: str) -> str:
    return uuid.uuid5(_NS, "/".join(parts)).hex


# --- settings ----------------------------------------------------------------------

def settings(conn, seller_id: str) -> dict[str, Any]:
    s = row(conn, "SELECT * FROM pos_settings WHERE seller_id = ?", (seller_id,))
    if s is None:
        with conn:
            conn.execute("INSERT OR IGNORE INTO pos_settings (seller_id) VALUES (?)", (seller_id,))
        s = row(conn, "SELECT * FROM pos_settings WHERE seller_id = ?", (seller_id,))
    s["service_mode_label"] = SERVICE_MODES.get(s["service_mode"], s["service_mode"])
    if s.get("theme") not in THEMES:
        s["theme"] = "olive"
    s["theme_label"] = THEMES[s["theme"]]
    s["kiosk_enabled"] = bool(s.get("kiosk_enabled"))
    return s


def save_settings(conn, seller_id: str, *, open_hours: str, service_mode: str = "postpay",
                  takeout_enabled: bool = True, time_limit: int = 0, theme: str = "olive",
                  kiosk_enabled: bool = False) -> None:
    """How this store runs its counter (the floor plan itself is pos_layout)."""
    if service_mode not in SERVICE_MODES:
        raise ContractError("INVALID_ENUM_VALUE", "/service_mode")
    if not 0 <= time_limit <= 600:
        raise ContractError("INVALID_TYPE", "/time_limit")
    if theme not in THEMES:
        raise ContractError("INVALID_ENUM_VALUE", "/theme")
    settings(conn, seller_id)
    with conn:
        conn.execute("UPDATE pos_settings SET open_hours = ?, service_mode = ?, takeout_enabled = ?, time_limit = ?, "
                     "theme = ?, kiosk_enabled = ? WHERE seller_id = ?",
                     ((open_hours or "").strip()[:60] or None, service_mode, 1 if takeout_enabled else 0,
                      int(time_limit), theme, 1 if kiosk_enabled else 0, seller_id))


# --- menu ----------------------------------------------------------------------------

def menu(conn, seller_id: str) -> list[dict[str, Any]]:
    """Active menu items with their section (category_path's last part), price and sold-out flag."""
    stock = fulfillment.stock_levels(conn, seller_id)
    options = item_options(conn, seller_id)
    out = []
    for item in orders_service.list_catalog_for_display(conn, seller_id=seller_id):
        if item["listing_status"] != "active":
            continue
        path = item.get("category_path") or ["기타"]
        out.append({"item_id": item["item_id_local"], "title": item["title_text"], "price": item["display_price_minor"],
                    "section": path[-1], "description": item.get("description_text"),
                    "category_path": path, "sold_out": stock.get(item["item_id_local"]) == 0,
                    "stock": stock.get(item["item_id_local"]), "options": options.get(item["item_id_local"], [])})
    return out


def item_options(conn, seller_id: str) -> dict[str, list[dict[str, Any]]]:
    """Option groups per menu (pos_options.py describes the shape)."""
    return {r["item_id_local"]: json.loads(r["options_json"])
            for r in rows(conn, "SELECT item_id_local, options_json FROM pos_item_options WHERE seller_id = ?", (seller_id,))}


def set_item_options(conn, seller_id: str, item_id: str, groups: list[dict[str, Any]]) -> None:
    with conn:
        if groups:
            conn.execute("INSERT OR REPLACE INTO pos_item_options (seller_id, item_id_local, options_json) VALUES (?, ?, ?)",
                         (seller_id, item_id, json.dumps(groups, ensure_ascii=False)))
        else:
            conn.execute("DELETE FROM pos_item_options WHERE seller_id = ? AND item_id_local = ?", (seller_id, item_id))


def sections(items: Iterable[dict[str, Any]]) -> list[str]:
    seen: dict[str, None] = {}
    for i in items:
        seen.setdefault(i["section"], None)
    return list(seen)


# --- tickets -------------------------------------------------------------------------

def _ticket(conn, seller_id: str, ticket_id: str) -> dict[str, Any]:
    t = row(conn, "SELECT * FROM pos_tickets WHERE seller_id = ? AND ticket_id = ?", (seller_id, ticket_id))
    if t is None:
        raise ContractError("NOT_FOUND", "/ticket_id")
    return t


def _open(conn, seller_id: str, ticket_id: str) -> dict[str, Any]:
    t = _ticket(conn, seller_id, ticket_id)
    if t["status"] != "open":
        raise ContractError("ILLEGAL_STATE_TRANSITION", "/status")
    return t


def open_ticket(conn, seller_id: str, *, table_no: Optional[int], guests: int = 1, at: Optional[str] = None,
                ticket_id: Optional[str] = None, kind: Optional[str] = None, channel: str = "pos",
                reuse_empty: bool = False) -> dict[str, Any]:
    """The table's open check, or a new one. Without a table it is a counter order: takeout, or
    (kind dine_in) eaten in the store at no particular table; it gets the day's call number.
    `reuse_empty`: hand back an untouched open counter order of the same kind and channel instead
    of opening another (a floor button hit twice, or a browser going back to it)."""
    settings(conn, seller_id)
    table_name = call_no = None
    at = at or _now()
    if table_no is None and reuse_empty:
        empty = row(conn, "SELECT * FROM pos_tickets t WHERE seller_id = ? AND status = 'open' AND table_no IS NULL AND kind = ? "
                          "AND channel = ? AND NOT EXISTS (SELECT 1 FROM pos_lines l WHERE l.seller_id = t.seller_id "
                          "AND l.ticket_id = t.ticket_id) ORDER BY opened_at DESC LIMIT 1",
                    (seller_id, kind if kind in KINDS else "takeout", channel if channel in CHANNELS else "pos"))
        if empty:
            return empty
    if table_no is not None:
        t = pos_layout.table(conn, seller_id, int(table_no))
        if t is None:
            raise ContractError("NOT_FOUND", "/table")
        table_name = t["name"]
        existing = row(conn, "SELECT * FROM pos_tickets WHERE seller_id = ? AND table_no = ? AND status = 'open'",
                       (seller_id, table_no))
        if existing:
            return existing
        kind = "dine_in"
    else:
        kind = kind if kind in KINDS else "takeout"
        call_no = _next_call_no(conn, seller_id, at)
    ticket_id = ticket_id or uuid.uuid4().hex
    with conn:
        conn.execute("INSERT INTO pos_tickets (seller_id, ticket_id, table_no, table_name, call_no, kind, guests, status, opened_at, channel) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
                     (seller_id, ticket_id, table_no, table_name, call_no, kind, max(1, min(int(guests or 1), 30)), at,
                      channel if channel in CHANNELS else "pos"))
    return _ticket(conn, seller_id, ticket_id)


def abandon_kiosk_orders(conn, seller_id: str, minutes: int = 10, now: Optional[str] = None) -> int:
    """A kiosk order nobody finished (walked away before paying) is closed after `minutes`, so
    the floor and the kitchen never show it. Nothing of it reaches B."""
    cutoff = (_parse(now or _now()) - dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")
    stale = rows(conn, "SELECT t.ticket_id FROM pos_tickets t WHERE t.seller_id = ? AND t.status = 'open' AND t.channel = 'kiosk' "
                       "AND COALESCE((SELECT MAX(l.created_at) FROM pos_lines l WHERE l.seller_id = t.seller_id AND l.ticket_id = t.ticket_id), t.opened_at) < ? "
                       "AND t.ticket_id NOT IN (SELECT ticket_id FROM pos_payments WHERE seller_id = ? AND refunded_at IS NULL)",
                 (seller_id, cutoff, seller_id))
    with conn:
        for t in stale:
            conn.execute("UPDATE pos_tickets SET status = 'void', note = '키오스크 미완료' WHERE seller_id = ? AND ticket_id = ?",
                         (seller_id, t["ticket_id"]))
    return len(stale)


def _next_call_no(conn, seller_id: str, at: str) -> int:
    """The number called out at the counter ("12번 손님"), counted per business day."""
    day = dt.datetime.fromisoformat(business_date(at)).replace(tzinfo=KST).astimezone(dt.timezone.utc)
    lo, hi = day.strftime("%Y-%m-%dT%H:%M:%S"), (day + dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    n = conn.execute("SELECT COALESCE(MAX(call_no), 0) FROM pos_tickets WHERE seller_id = ? AND opened_at >= ? AND opened_at < ?",
                     (seller_id, lo, hi)).fetchone()[0]
    return n + 1


def set_guests(conn, seller_id: str, ticket_id: str, guests: int) -> None:
    _open(conn, seller_id, ticket_id)
    with conn:
        conn.execute("UPDATE pos_tickets SET guests = ? WHERE seller_id = ? AND ticket_id = ?",
                     (max(1, min(int(guests), 30)), seller_id, ticket_id))


def move_table(conn, seller_id: str, ticket_id: str, table_no: int) -> None:
    _open(conn, seller_id, ticket_id)
    t = pos_layout.table(conn, seller_id, int(table_no))
    if t is None:
        raise ContractError("NOT_FOUND", "/table")
    if row(conn, "SELECT 1 FROM pos_tickets WHERE seller_id = ? AND table_no = ? AND status = 'open' AND ticket_id != ?",
           (seller_id, table_no, ticket_id)):
        raise ContractError("DUPLICATE_EVENT", "/table_no")  # that table is busy
    with conn:
        conn.execute("UPDATE pos_tickets SET table_no = ?, table_name = ?, kind = 'dine_in' WHERE seller_id = ? AND ticket_id = ?",
                     (table_no, t["name"], seller_id, ticket_id))


def whole_number(value: Any) -> int:
    """A number from a screen's request; anything else is a refusal the screen can show, not a crash."""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise ContractError("INVALID_TYPE", "/number") from None


def _refuse_if_settling(conn, seller_id: str, ticket_id: str, discount: int) -> None:
    """Paid in full but still open means a settling failed and waits to be finished: the bill it
    was paid for must not move."""
    paid = _paid(conn, seller_id, ticket_id)
    if paid and paid >= _subtotal(conn, seller_id, ticket_id) - discount:
        raise ContractError("INVALID_TYPE", "/paid")


def add_line(conn, seller_id: str, ticket_id: str, item_id: str, quantity: int = 1, memo: Optional[str] = None,
             at: Optional[str] = None, line_id: Optional[str] = None, options: Any = None) -> None:
    """Add an item; the same item with the same memo that is not yet in the kitchen just grows.
    `options` are the guest's picks from the menu's option groups: they move the unit price and
    their non-default labels lead the memo, so the kitchen ticket reads "매운맛 · 치즈 +1,000 · 덜 맵게"."""
    t = _open(conn, seller_id, ticket_id)
    _refuse_if_settling(conn, seller_id, ticket_id, t["discount_minor"])
    item = next((m for m in menu(conn, seller_id) if m["item_id"] == item_id), None)
    if item is None:
        raise ContractError("NOT_FOUND", "/item_id_local")
    if item["sold_out"]:
        raise ContractError("INVALID_TYPE", "/stock")
    quantity = max(1, min(int(quantity), 99))
    delta, words, picks = pos_options.resolve(item["options"], options)
    free = (memo or "").strip()[:40]
    memo = " · ".join(words + ([free] if free else [])) or None
    picks_json = json.dumps(picks, ensure_ascii=False) if picks else None
    same = row(conn, "SELECT line_id, quantity FROM pos_lines WHERE seller_id = ? AND ticket_id = ? AND item_id_local = ? "
                     "AND sent_at IS NULL AND voided_at IS NULL AND COALESCE(memo, '') = ? AND unit_price = ?",
               (seller_id, ticket_id, item_id, memo or "", item["price"] + delta))
    if item["stock"] is not None and quantity + (same["quantity"] if same else 0) > item["stock"]:
        raise ContractError("INVALID_TYPE", "/stock")
    with conn:
        if same:
            conn.execute("UPDATE pos_lines SET quantity = ? WHERE seller_id = ? AND ticket_id = ? AND line_id = ?",
                         (min(99, same["quantity"] + quantity), seller_id, ticket_id, same["line_id"]))
        else:
            conn.execute("INSERT INTO pos_lines (seller_id, ticket_id, line_id, item_id_local, title, unit_price, quantity, memo, created_at, options_json) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (seller_id, ticket_id, line_id or uuid.uuid4().hex, item_id, item["title"], item["price"] + delta,
                          quantity, memo, at or _now(), picks_json))


def _line_request(conn, seller_id: str, line: dict[str, Any]) -> tuple[Any, Optional[str]]:
    """Split a line's memo into its option picks (as stored) and the free-text request after them."""
    picks = json.loads(line["options_json"]) if line.get("options_json") else None
    memo = line.get("memo") or ""
    if picks:
        item = next((m for m in menu(conn, seller_id) if m["item_id"] == line["item_id_local"]), None)
        try:
            _, words, _ = pos_options.resolve(item["options"] if item else [], picks)
        except ContractError:
            words = []
        prefix = " · ".join(words)
        if prefix and memo.startswith(prefix):
            memo = memo[len(prefix):].lstrip(" ·")
    return picks, memo or None


def set_line_quantity(conn, seller_id: str, ticket_id: str, line_id: str, quantity: int, at: Optional[str] = None) -> None:
    """0 removes a line not yet sent, or voids one the kitchen already has (shown struck through).

    A change that would leave the bill at or below what was already paid is refused: the check
    would sit open with nothing due (B review on !49). Cancel the partial payment first."""
    t = _open(conn, seller_id, ticket_id)
    _refuse_if_settling(conn, seller_id, ticket_id, t["discount_minor"])
    line = row(conn, "SELECT * FROM pos_lines WHERE seller_id = ? AND ticket_id = ? AND line_id = ?", (seller_id, ticket_id, line_id))
    if line is None or line["voided_at"]:
        raise ContractError("NOT_FOUND", "/line_id")
    with conn:
        if quantity <= 0:
            if line["sent_at"]:
                conn.execute("UPDATE pos_lines SET voided_at = ? WHERE seller_id = ? AND ticket_id = ? AND line_id = ?",
                             (at or _now(), seller_id, ticket_id, line_id))
            else:
                conn.execute("DELETE FROM pos_lines WHERE seller_id = ? AND ticket_id = ? AND line_id = ?", (seller_id, ticket_id, line_id))
        elif line["sent_at"] and quantity > line["quantity"]:
            # More of something already cooking is a new kitchen order, not an edit of the old one.
            picks, free = _line_request(conn, seller_id, line)
            add_line(conn, seller_id, ticket_id, line["item_id_local"], quantity - line["quantity"], free, at, options=picks)
        else:
            conn.execute("UPDATE pos_lines SET quantity = ? WHERE seller_id = ? AND ticket_id = ? AND line_id = ?",
                         (min(99, quantity), seller_id, ticket_id, line_id))
        paid = _paid(conn, seller_id, ticket_id)
        if paid and paid >= _subtotal(conn, seller_id, ticket_id) - t["discount_minor"]:
            raise ContractError("ILLEGAL_STATE_TRANSITION", "/paid")  # rolls the change back


def cancel_payments(conn, seller_id: str, ticket_id: str, at: Optional[str] = None) -> None:
    """Take back the partial payments of a check still open (the guest changed their mind, or
    before voiding it). Nothing reached B.

    Decided under the write lock, like pay() (B review on !49, M1): the status and the paid sum
    are read after BEGIN IMMEDIATE, so a payment on another device either lands first
    and is seen here, or waits. A check whose payments already cover the bill is settling (its
    order may be on its way to B) and is not this function's: it becomes paid, then refund()."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        t = _ticket(conn, seller_id, ticket_id)
        if t["status"] != "open":
            raise ContractError("ILLEGAL_STATE_TRANSITION", "/status")
        paid = _paid(conn, seller_id, ticket_id)
        if not paid or paid >= _subtotal(conn, seller_id, ticket_id) - t["discount_minor"]:
            raise ContractError("ILLEGAL_STATE_TRANSITION", "/paid")
        conn.execute("UPDATE pos_payments SET refunded_at = ? WHERE seller_id = ? AND ticket_id = ? AND refunded_at IS NULL",
                     (at or _now(), seller_id, ticket_id))


def set_line_memo(conn, seller_id: str, ticket_id: str, line_id: str, memo: Optional[str]) -> None:
    """Change the free-text request of a line not yet in the kitchen; its option picks stay in front."""
    _open(conn, seller_id, ticket_id)
    line = row(conn, "SELECT * FROM pos_lines WHERE seller_id = ? AND ticket_id = ? AND line_id = ?", (seller_id, ticket_id, line_id))
    if line is None or line["voided_at"] or line["sent_at"]:
        raise ContractError("ILLEGAL_STATE_TRANSITION", "/line_id")  # gone, or already in the kitchen
    words: list[str] = []
    if line["options_json"]:
        item = next((m for m in menu(conn, seller_id) if m["item_id"] == line["item_id_local"]), None)
        try:
            _, words, _ = pos_options.resolve(item["options"] if item else [], json.loads(line["options_json"]))
        except ContractError:
            words = []
    free = (memo or "").strip()[:40]
    text = " · ".join(words + ([free] if free else [])) or None
    with conn:
        conn.execute("UPDATE pos_lines SET memo = ? WHERE seller_id = ? AND ticket_id = ? AND line_id = ?", (text, seller_id, ticket_id, line_id))


def send_to_kitchen(conn, seller_id: str, ticket_id: str, at: Optional[str] = None) -> int:
    _open(conn, seller_id, ticket_id)
    with conn:
        cur = conn.execute("UPDATE pos_lines SET sent_at = ? WHERE seller_id = ? AND ticket_id = ? AND sent_at IS NULL AND voided_at IS NULL",
                           (at or _now(), seller_id, ticket_id))
    return cur.rowcount


def serve_line(conn, seller_id: str, line_id: str, at: Optional[str] = None) -> None:
    with conn:
        cur = conn.execute("UPDATE pos_lines SET served_at = ? WHERE seller_id = ? AND line_id = ? AND sent_at IS NOT NULL "
                           "AND served_at IS NULL AND voided_at IS NULL", (at or _now(), seller_id, line_id))
    if cur.rowcount != 1:
        raise ContractError("NOT_FOUND", "/line_id")


def set_discount(conn, seller_id: str, ticket_id: str, *, amount: int = 0, percent: int = 0) -> None:
    t = _open(conn, seller_id, ticket_id)
    _refuse_if_settling(conn, seller_id, ticket_id, t["discount_minor"])
    subtotal = _subtotal(conn, seller_id, ticket_id)
    discount = amount if amount else round(subtotal * max(0, min(percent, 100)) / 100, -1)
    discount = max(0, min(int(discount), subtotal))
    paid = _paid(conn, seller_id, ticket_id)
    if paid and paid >= subtotal - discount:
        raise ContractError("INVALID_TYPE", "/discount")
    with conn:
        conn.execute("UPDATE pos_tickets SET discount_minor = ? WHERE seller_id = ? AND ticket_id = ?", (discount, seller_id, t["ticket_id"]))


def void_ticket(conn, seller_id: str, ticket_id: str, reason: str = "") -> None:
    """The guests left without paying (or it was opened by mistake). Nothing reaches B."""
    _open(conn, seller_id, ticket_id)
    if _paid(conn, seller_id, ticket_id):
        raise ContractError("ILLEGAL_STATE_TRANSITION", "/status")  # refund the partial payment first
    with conn:
        conn.execute("UPDATE pos_tickets SET status = 'void', note = ? WHERE seller_id = ? AND ticket_id = ?",
                     ((reason or "").strip()[:80] or "주문 취소", seller_id, ticket_id))


# --- money ------------------------------------------------------------------------------

def _lines(conn, seller_id: str, ticket_id: str) -> list[dict[str, Any]]:
    return rows(conn, "SELECT * FROM pos_lines WHERE seller_id = ? AND ticket_id = ? ORDER BY created_at, rowid", (seller_id, ticket_id))


def _subtotal(conn, seller_id: str, ticket_id: str) -> int:
    return sum(l["unit_price"] * l["quantity"] for l in _lines(conn, seller_id, ticket_id) if not l["voided_at"])


def _paid(conn, seller_id: str, ticket_id: str) -> int:
    return conn.execute("SELECT COALESCE(SUM(amount), 0) FROM pos_payments WHERE seller_id = ? AND ticket_id = ? AND refunded_at IS NULL",
                        (seller_id, ticket_id)).fetchone()[0]


def view(conn, seller_id: str, ticket_id: str) -> dict[str, Any]:
    t = _ticket(conn, seller_id, ticket_id)
    lines = _lines(conn, seller_id, ticket_id)
    for l in lines:
        l["total"] = l["unit_price"] * l["quantity"]
        l["state"] = "void" if l["voided_at"] else ("served" if l["served_at"] else ("sent" if l["sent_at"] else "new"))
    subtotal = sum(l["total"] for l in lines if not l["voided_at"])
    total = subtotal - t["discount_minor"]
    payments = rows(conn, "SELECT * FROM pos_payments WHERE seller_id = ? AND ticket_id = ? ORDER BY paid_at, rowid", (seller_id, ticket_id))
    paid = sum(p["amount"] for p in payments if not p["refunded_at"])
    return {**t, "lines": lines, "subtotal": subtotal, "total": total, "paid": paid, "due": max(0, total - paid),
            "channel_label": CHANNELS.get(t.get("channel") or "pos", "POS"),
            "payments": [dict(p, method_label=METHODS.get(p["method"], OLD_METHOD_LABEL)) for p in payments],
            "unsent": sum(1 for l in lines if l["state"] == "new"), "kind_label": KINDS[t["kind"]],
            "label": ticket_label(conn, seller_id, t, long=True), "short_label": ticket_label(conn, seller_id, t)}


def ticket_label(conn, seller_id: str, t: dict[str, Any], long: bool = False) -> str:
    """How the screens name a check: the table's name when it was opened ("3번 테이블", "룸1"), or
    a counter order's call number ("포장 12", "매장 7")."""
    if t["table_no"]:
        name = t.get("table_name") or pos_layout.name_of(conn, seller_id, t["table_no"]) or str(t["table_no"])
        return pos_layout.label(name, long)
    base = KINDS[t["kind"]]
    return "%s %d" % (base, t["call_no"]) if t.get("call_no") else base


def _approval(payment_id: str) -> str:
    return "%08d" % (int(payment_id[:8], 16) % 100000000)


def pay(conn, seller_id: str, ticket_id: str, *, method: str, amount: Optional[int] = None, received: Optional[int] = None,
        at: Optional[str] = None, runtime=None, payment_id: Optional[str] = None) -> dict[str, Any]:
    """Take one payment; the last one that covers the bill completes the purchase (see module doc)."""
    if method not in METHODS:
        raise ContractError("INVALID_ENUM_VALUE", "/method")
    v = view(conn, seller_id, ticket_id)
    if v["status"] != "open":
        raise ContractError("ILLEGAL_STATE_TRANSITION", "/status")
    if v["total"] <= 0:
        raise ContractError("MISSING_REQUIRED_FIELD", "/lines")
    if v["paid"] >= v["total"]:
        # Paid in full but still open: the settling after the last payment failed (B review S1).
        # Nothing more is charged; the settling runs again and continues the same order (pos-<ticket>).
        _settle(conn, seller_id, ticket_id, at or _now(), runtime, backdated=at is not None)
        out = view(conn, seller_id, ticket_id)
        out["change"] = None
        return out
    amount = v["due"] if amount is None else int(amount)
    if not 0 < amount <= v["due"]:
        raise ContractError("INVALID_TYPE", "/amount")
    change = None
    if method == "cash":
        received = amount if received is None else int(received)
        if received < amount:
            raise ContractError("INVALID_TYPE", "/received")
        change = received - amount
    if v["unsent"]:  # paying is ordering, once the payment is known to be good: a refused one sends nothing
        send_to_kitchen(conn, seller_id, ticket_id, at)
    payment_id = payment_id or uuid.uuid4().hex
    with conn:
        conn.execute("BEGIN IMMEDIATE")  # two devices settling the same check (POS and kiosk) take turns here
        if row(conn, "SELECT status FROM pos_tickets WHERE seller_id = ? AND ticket_id = ?", (seller_id, ticket_id))["status"] != "open":
            raise ContractError("ILLEGAL_STATE_TRANSITION", "/status")
        total = _subtotal(conn, seller_id, ticket_id) - row(
            conn, "SELECT discount_minor FROM pos_tickets WHERE seller_id = ? AND ticket_id = ?", (seller_id, ticket_id))["discount_minor"]
        if _paid(conn, seller_id, ticket_id) + amount > total:
            raise ContractError("INVALID_TYPE", "/amount")  # the other device got there first, or the bill changed
        conn.execute("INSERT INTO pos_payments (seller_id, payment_id, ticket_id, method, amount, received, change_due, approval_no, paid_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (seller_id, payment_id, ticket_id, method, amount, received if method == "cash" else None, change,
                      _approval(payment_id) if method in ("card", "easy") else None, at or _now()))
    if _paid(conn, seller_id, ticket_id) >= total:
        _settle(conn, seller_id, ticket_id, at or _now(), runtime, backdated=at is not None)
    out = view(conn, seller_id, ticket_id)
    out["change"] = change
    return out


def _settle(conn, seller_id: str, ticket_id: str, paid_at: str, runtime, backdated: bool = False) -> None:
    v = view(conn, seller_id, ticket_id)
    if v["status"] != "open":
        return  # already settled by the other device
    day = business_date(paid_at)
    # The purchase: one A order per ticket (items merged per menu at their ticket price).
    items: dict[str, dict[str, Any]] = {}
    for l in v["lines"]:
        if l["voided_at"]:
            continue
        key = "%s@%d" % (l["item_id_local"], l["unit_price"])
        items.setdefault(key, {"item_id_local": l["item_id_local"], "quantity": 0, "unit_price_minor": l["unit_price"]})
        items[key]["quantity"] += l["quantity"]
    merged: dict[str, dict[str, Any]] = {}
    for it in items.values():  # an order holds each item once; lines with different options average out
        m = merged.setdefault(it["item_id_local"], {"item_id_local": it["item_id_local"], "quantity": 0, "amount": 0})
        m["quantity"] += it["quantity"]
        m["amount"] += it["quantity"] * it["unit_price_minor"]
    for m in merged.values():
        m["unit_price_minor"] = m.pop("amount") // m["quantity"]
    # no buyer is identified: every check is its own one-off customer for the v1 contracts (module doc)
    customer = "guest-" + ticket_id[:16]
    key = "pos-" + ticket_id
    if orders_db.fetch_order_by_idempotency_key(conn, seller_id, key):
        # an earlier settling made the order and failed later: it stands as made
        order = orders_service.get_order(conn, seller_id=seller_id, order_id=_id(seller_id, key))
    else:
        order = orders_service.place_order(conn, seller_id=seller_id, customer_id_local=customer, idempotency_key=key,
                                           items=list(merged.values()), currency="KRW", order_id=_id(seller_id, key))
    # each step from where an earlier, failed settling stopped (requested -> accepted -> completed)
    if order["status"] == "requested":
        order = orders_service.transition_order(conn, seller_id=seller_id, order_id=order["order_id"], action="accept",
                                                expected_status_version=order["status_version"])
    if order["status"] == "accepted":
        orders_service.transition_order(conn, seller_id=seller_id, order_id=order["order_id"], action="complete",
                                        expected_status_version=order["status_version"], runtime=runtime)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if row(conn, "SELECT status FROM pos_tickets WHERE seller_id = ? AND ticket_id = ?", (seller_id, ticket_id))["status"] != "open":
            return
        last = conn.execute("SELECT MAX(receipt_no) FROM pos_tickets WHERE seller_id = ? AND receipt_no LIKE ?",
                            (seller_id, day.replace("-", "") + "-%")).fetchone()[0]
        receipt_no = "%s-%04d" % (day.replace("-", ""), (int(last.rsplit("-", 1)[1]) if last else 0) + 1)
        conn.execute("UPDATE pos_tickets SET status = 'paid', paid_at = ?, receipt_no = ?, order_id = ? "
                     "WHERE seller_id = ? AND ticket_id = ?", (paid_at, receipt_no, order["order_id"], seller_id, ticket_id))
        for it in merged.values():  # tracked stock goes down with the sale
            conn.execute("UPDATE item_stock SET stock = MAX(0, stock - ?) WHERE seller_id = ? AND item_id_local = ? AND stock IS NOT NULL",
                         (it["quantity"], seller_id, it["item_id_local"]))
        if backdated:  # a sale with given times (demo data): the order and its event carry them
            backdate(conn, seller_id, order["order_id"], v["opened_at"], paid_at)
    forget_sales(seller_id)


def backdate(conn, seller_id: str, order_id: str, created_at: str, completed_at: str) -> None:
    """Give a just-made order and its not-yet-delivered purchase_event the times of the sale."""
    conn.execute("UPDATE orders SET created_at = ?, completed_at = ? WHERE seller_id = ? AND order_id = ?",
                 (created_at, completed_at, seller_id, order_id))
    ev = conn.execute("SELECT purchase_event_id, payload_json FROM purchase_events WHERE seller_id = ? AND order_id = ?",
                      (seller_id, order_id)).fetchone()
    if ev is None:
        return
    payload = json.loads(ev["payload_json"])
    payload["time"] = {"kind": "absolute", "value": completed_at}
    body = json.dumps(payload, ensure_ascii=False)
    conn.execute("UPDATE purchase_events SET payload_json = ? WHERE seller_id = ? AND purchase_event_id = ?",
                 (body, seller_id, ev["purchase_event_id"]))
    conn.execute("UPDATE outbox SET payload_json = ? WHERE seller_id = ? AND kind = 'purchase_event' AND ref_id = ? AND status = 'pending'",
                 (body, seller_id, ev["purchase_event_id"]))


def refund(conn, seller_id: str, ticket_id: str, at: Optional[str] = None) -> None:
    """Cancel every payment of a paid ticket (the order stays; module doc)."""
    t = _ticket(conn, seller_id, ticket_id)
    if t["status"] != "paid":
        raise ContractError("ILLEGAL_STATE_TRANSITION", "/status")
    now = at or _now()
    with conn:
        conn.execute("UPDATE pos_payments SET refunded_at = ? WHERE seller_id = ? AND ticket_id = ? AND refunded_at IS NULL",
                     (now, seller_id, ticket_id))
        conn.execute("UPDATE pos_tickets SET status = 'refunded', note = '결제 취소' WHERE seller_id = ? AND ticket_id = ?", (seller_id, ticket_id))
        order = orders_db.fetch_order(conn, seller_id, t["order_id"]) if t.get("order_id") else None
        for it in (order or {}).get("items", []):  # what left the shelf comes back
            # stock 0 is also how an owner marks a menu sold out, so a refund never puts one back on sale
            conn.execute("UPDATE item_stock SET stock = stock + ? WHERE seller_id = ? AND item_id_local = ? AND stock > 0",
                         (it["quantity"], seller_id, it["item_id_local"]))
    forget_sales(seller_id)


# --- screens' read side --------------------------------------------------------------------

def floor(conn, seller_id: str, now: Optional[dt.datetime] = None) -> dict[str, Any]:
    """The store's floor plan with each table's open check, plus open counter orders."""
    now = now or dt.datetime.now(dt.timezone.utc)
    cfg = settings(conn, seller_id)
    plan = pos_layout.plan(conn, seller_id)
    open_tickets = rows(conn, "SELECT ticket_id FROM pos_tickets WHERE seller_id = ? AND status = 'open' ORDER BY opened_at", (seller_id,))
    views = [view(conn, seller_id, t["ticket_id"]) for t in open_tickets]
    limit = cfg["time_limit"] or 0
    for v in views:
        v["minutes"] = max(0, int((now - _parse(v["opened_at"])).total_seconds() // 60))
        v["waiting"] = sum(1 for l in v["lines"] if l["state"] == "sent")
        v["overtime"] = bool(limit) and v["minutes"] >= limit
    by_table = {v["table_no"]: v for v in views if v["table_no"]}
    zones = []
    for z in plan["zones"]:
        items = [dict(i, ticket=by_table.get(i["no"]) if i["kind"] == "table" else None,
                      label=pos_layout.label(i["name"]) if i["kind"] == "table" else i["name"])
                 for i in plan["items"] if i["zone"] == z]
        tables_in = [i for i in items if i["kind"] == "table"]
        zones.append({"name": z, "spots": items, "tables": len(tables_in), "busy": sum(1 for i in tables_in if i["ticket"]),
                      "seats": sum(i["seats"] for i in tables_in)})
    table_count = sum(z["tables"] for z in zones)
    return {"zones": zones, "cols": plan["cols"], "rows": plan["rows"], "counter": [v for v in views if not v["table_no"]],
            "settings": cfg, "busy": len(by_table), "table_count": table_count,
            "seats": sum(z["seats"] for z in zones), "open_total": sum(v["total"] for v in views)}


def table_choices(conn, seller_id: str) -> list[dict[str, Any]]:
    """Tables to move a check to, by zone, with whether each is taken."""
    busy = {r["table_no"] for r in rows(conn, "SELECT table_no FROM pos_tickets WHERE seller_id = ? AND status = 'open' "
                                             "AND table_no IS NOT NULL", (seller_id,))}
    out: dict[str, list[dict[str, Any]]] = {}
    for t in pos_layout.tables(conn, seller_id):
        out.setdefault(t["zone"], []).append({"no": t["no"], "label": pos_layout.label(t["name"], long=True), "seats": t["seats"],
                                              "busy": t["no"] in busy})
    return [{"zone": z, "tables": ts} for z, ts in out.items()]


def kitchen_queue(conn, seller_id: str) -> list[dict[str, Any]]:
    tickets: dict[str, dict[str, Any]] = {}
    for l in rows(conn, "SELECT l.*, t.table_no, t.table_name, t.call_no, t.kind FROM pos_lines l JOIN pos_tickets t USING (seller_id, ticket_id) "
                        "WHERE l.seller_id = ? AND l.sent_at IS NOT NULL AND l.served_at IS NULL AND l.voided_at IS NULL "
                        "AND t.status IN ('open', 'paid') ORDER BY l.sent_at, l.rowid", (seller_id,)):
        t = tickets.setdefault(l["ticket_id"], {"ticket_id": l["ticket_id"], "label": ticket_label(conn, seller_id, l),
                                                 "sent_at": l["sent_at"], "lines": []})
        t["lines"].append(l)
    now = dt.datetime.now(dt.timezone.utc)
    for t in tickets.values():
        t["minutes"] = max(0, int((now - _parse(t["sent_at"])).total_seconds() // 60))
    return list(tickets.values())


def paid_tickets(conn, seller_id: str, day: str) -> list[dict[str, Any]]:
    """Paid and refunded tickets of one business day (KST), newest first."""
    start = dt.datetime.fromisoformat(day).replace(tzinfo=KST).astimezone(dt.timezone.utc)
    end = start + dt.timedelta(days=1)
    out = []
    for t in rows(conn, "SELECT ticket_id FROM pos_tickets WHERE seller_id = ? AND status IN ('paid', 'refunded') "
                        "AND paid_at >= ? AND paid_at < ? ORDER BY paid_at DESC",
                  (seller_id, start.strftime("%Y-%m-%dT%H:%M:%S"), end.strftime("%Y-%m-%dT%H:%M:%S"))):
        out.append(view(conn, seller_id, t["ticket_id"]))
    return out


def day_summary(conn, seller_id: str, day: str) -> dict[str, Any]:
    tickets = paid_tickets(conn, seller_id, day)
    paid = [t for t in tickets if t["status"] == "paid"]
    by_method: Counter = Counter()
    for t in paid:
        for p in t["payments"]:
            if not p["refunded_at"]:
                by_method[p["method"]] += p["amount"]
    items: Counter = Counter()
    hours: dict[int, int] = defaultdict(int)
    for t in paid:
        hours[_parse(t["paid_at"]).astimezone(KST).hour] += t["total"]
        for l in t["lines"]:
            if not l["voided_at"]:
                items[l["title"]] += l["quantity"]
    revenue = sum(t["total"] for t in paid)
    guests = sum(t["guests"] for t in paid)
    closing = row(conn, "SELECT * FROM pos_closings WHERE seller_id = ? AND business_date = ?", (seller_id, day))
    # refunds count on the day the money went back, which may be later than the sale
    start = dt.datetime.fromisoformat(day).replace(tzinfo=KST).astimezone(dt.timezone.utc)
    refunds = row(conn, "SELECT COUNT(DISTINCT p.ticket_id) AS n, COALESCE(SUM(p.amount), 0) AS amount FROM pos_payments p "
                        "JOIN pos_tickets t USING (seller_id, ticket_id) WHERE p.seller_id = ? AND t.status = 'refunded' "
                        "AND p.refunded_at >= ? AND p.refunded_at < ?",
                  (seller_id, start.strftime("%Y-%m-%dT%H:%M:%S"), (start + dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")))
    return {"day": day, "revenue": revenue, "count": len(paid), "guests": guests,
            "per_guest": round(revenue / guests) if guests else 0, "per_ticket": round(revenue / len(paid)) if paid else 0,
            "refunds": refunds["n"], "refunded_amount": refunds["amount"],
            "takeout": sum(1 for t in paid if t["kind"] == "takeout"),
            "by_method": [(METHODS.get(m, OLD_METHOD_LABEL), a) for m, a in by_method.most_common()],
            "top_items": items.most_common(5), "hours": dict(hours),
            "discount": sum(t["discount_minor"] for t in paid), "closed": closing}


def closing_day(conn, seller_id: str, now: Optional[dt.datetime] = None) -> str:
    """The business day a closing pressed now belongs to: today, except in the small hours when
    today has no sales yet and yesterday was never closed (a late shop closing after midnight)."""
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(KST)
    today = now.date().isoformat()
    if now.hour < 6:
        yesterday = (now.date() - dt.timedelta(days=1)).isoformat()
        if not paid_tickets(conn, seller_id, today) and paid_tickets(conn, seller_id, yesterday) \
                and row(conn, "SELECT 1 FROM pos_closings WHERE seller_id = ? AND business_date = ?", (seller_id, yesterday)) is None:
            return yesterday
    return today


def close_day(conn, seller_id: str, day: str, at: Optional[str] = None) -> dict[str, Any]:
    """Day closing (마감): record the totals once; open checks must be settled or voided first.
    Closing the same day again refreshes the totals and keeps what the PC learned after it."""
    if row(conn, "SELECT 1 FROM pos_tickets WHERE seller_id = ? AND status = 'open'", (seller_id,)):
        raise ContractError("ILLEGAL_STATE_TRANSITION", "/open_tickets")
    s = day_summary(conn, seller_id, day)
    s.pop("closed", None)
    with conn:
        conn.execute("INSERT INTO pos_closings (seller_id, business_date, closed_at, summary_json) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT (seller_id, business_date) DO UPDATE SET closed_at = excluded.closed_at, summary_json = excluded.summary_json",
                     (seller_id, day, at or _now(), json.dumps(s, ensure_ascii=False)))
    return s


def order_net(conn, seller_id: str) -> dict[str, int]:
    """What each settled order kept: payments not refunded, so after any discount; 0 once refunded."""
    return {r["order_id"]: r["net"] for r in conn.execute(
        "SELECT t.order_id, COALESCE(SUM(CASE WHEN p.refunded_at IS NULL THEN p.amount END), 0) AS net FROM pos_tickets t "
        "LEFT JOIN pos_payments p USING (seller_id, ticket_id) WHERE t.seller_id = ? AND t.order_id IS NOT NULL GROUP BY t.order_id",
        (seller_id,))}


def menu_pairs(conn, seller_id: str, limit: int = 8, min_count: int = 3) -> list[dict[str, Any]]:
    """Menus ordered together, counted from this store's completed orders (lift = how much more than chance)."""
    baskets = []
    for o in orders_db.list_orders(conn, seller_id):
        if o["status"] == "completed":
            baskets.append({i["item_id_local"] for i in o["items"]})
    n = len(baskets)
    if not n:
        return []
    single: Counter = Counter()
    pair: Counter = Counter()
    for b in baskets:
        single.update(b)
        items = sorted(b)
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                pair[(items[i], items[j])] += 1
    titles = {i["item_id_local"]: i["title_text"] for i in orders_service.list_catalog_for_display(conn, seller_id=seller_id)}
    out = []
    for (a, b), c in pair.items():
        if c < min_count:
            continue
        lift = c * n / (single[a] * single[b])
        out.append({"a": titles.get(a, a), "b": titles.get(b, b), "count": c, "lift": round(lift, 1),
                    "share": round(100 * c / min(single[a], single[b]))})
    out.sort(key=lambda p: (-p["lift"] * min(p["count"], 30), -p["count"]))
    return out[:limit]


_SALES_TTL = 60.0
_sales_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _completed_baskets(conn, seller_id: str) -> list[dict[str, Any]]:
    """Completed orders as (completed_at, quantities per item, the order's one-off customer id),
    read once a minute per store: every order-screen call ranks menus against them, and the full
    order list is thousands long."""
    import time
    hit = _sales_cache.get(seller_id)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    baskets = [{"at": o.get("completed_at") or "", "items": {i["item_id_local"]: i["quantity"] for i in o["items"]},
                "customer": o["customer_id_local"]}
               for o in orders_db.list_orders(conn, seller_id) if o["status"] == "completed"]
    _sales_cache[seller_id] = (time.monotonic() + _SALES_TTL, baskets)
    return baskets


def forget_sales(seller_id: str) -> None:
    _sales_cache.pop(seller_id, None)


def popularity(conn, seller_id: str, days: int = 30) -> dict[str, dict[str, int]]:
    """Each menu's rank by units sold in the last `days` days (1 = best seller), from completed
    orders. The screens put this next to the model's picks so what the model changed is visible."""
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    c: Counter = Counter()
    for b in _completed_baskets(conn, seller_id):
        if b["at"] >= since:
            c.update(b["items"])
    out = {}
    for rank, (item, n) in enumerate(c.most_common(), start=1):
        out[item] = {"rank": rank, "count": n}
    return out


def cart_suggestions(conn, seller_id: str, cart: Iterable[str], limit: int = 4, exclude: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Menus that this store's past checks ordered together with what is in the cart now
    (counted, not a model).
    With an empty cart, the best sellers of the last 30 days."""
    on_sale = {m["item_id"]: m for m in menu(conn, seller_id) if not m["sold_out"]}
    cart = [c for c in cart if c in on_sale] if cart else []
    skip = set(cart) | set(exclude)
    out: list[dict[str, Any]] = []
    if cart:
        together: Counter = Counter()
        with_each: Counter = Counter()  # (menu, cart item) -> baskets holding both
        for b in _completed_baskets(conn, seller_id):
            items = set(b["items"])
            hit = items & set(cart)
            if not hit:
                continue
            for other in items - set(cart):
                together[other] += 1
                for c in hit:
                    with_each[(other, c)] += 1
        titles = {i: m["title"] for i, m in on_sale.items()}
        for item, n in together.most_common():
            if item in skip or item not in on_sale or n < 3:
                continue
            anchor = max(cart, key=lambda c: with_each[(item, c)])
            out.append(dict(on_sale[item], times=with_each[(item, anchor)], with_title=titles.get(anchor, "")))
            if len(out) >= limit:
                break
    if len(out) < limit:
        for item, p in sorted(popularity(conn, seller_id).items(), key=lambda kv: kv[1]["rank"]):
            if item in skip or item not in on_sale or any(x["item_id"] == item for x in out):
                continue
            out.append(dict(on_sale[item], times=p["count"], with_title=None))
            if len(out) >= limit:
                break
    return out


def closings(conn, seller_id: str, limit: int = 14) -> list[dict[str, Any]]:
    """Recent day closings, newest first, with what the store's PC learned after each."""
    out = []
    for r in rows(conn, "SELECT business_date, closed_at, summary_json, learning_json FROM pos_closings WHERE seller_id = ? "
                        "ORDER BY business_date DESC LIMIT ?", (seller_id, limit)):
        summary = json.loads(r["summary_json"] or "{}")
        out.append({"day": r["business_date"], "closed_at": r["closed_at"], "revenue": summary.get("revenue", 0),
                    "count": summary.get("count", 0), "learning": json.loads(r["learning_json"]) if r["learning_json"] else None})
    return out


def record_learning(conn, seller_id: str, day: str, record: dict[str, Any]) -> None:
    with conn:
        conn.execute("UPDATE pos_closings SET learning_json = ? WHERE seller_id = ? AND business_date = ?",
                     (json.dumps(record, ensure_ascii=False), seller_id, day))


def events_since_last_closing(conn, seller_id: str) -> int:
    """Paid checks after the last closing: what the next learning day will hold."""
    last = row(conn, "SELECT MAX(closed_at) AS t FROM pos_closings WHERE seller_id = ?", (seller_id,))
    since = (last or {}).get("t") or "0000"
    return conn.execute("SELECT COUNT(*) FROM pos_tickets WHERE seller_id = ? AND status = 'paid' AND paid_at > ?",
                        (seller_id, since)).fetchone()[0]
