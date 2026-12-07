"""Store-side data of the kiosk model G (D0038, architecture_version 3 `kiosk.S2_G.v1`).

numpy and the standard library only; the network is kiosk_g.py. Everything here is
computed inside one store from its own orders and never leaves it (model.md §9):

- KioskOrder: one finished order, its distinct items with text and its local day
  and hour. orders_from_baskets converts absolute-time LocalBaskets (KST by default)
  and refuses relative time: the pair memory needs a calendar.
- Cart examples (S2, "items to add to the cart"): every order with >= 2 distinct
  catalog items gives one example. The order's items are put in a fixed
  pseudo-random add-to-cart order keyed by the order id; the first k items are the
  cart and the rest the answers, k in 1..min(n - 1, max_cart), also keyed by the
  order id. The hash rules are the research G's, so the same order gives the same
  example in both.
- Store popularity pop(i) = orders with item i, and the store pair memory
  (StoreCounts): CO(i, j) = orders with both, N(i) = CO(i, i), and the same counts
  with every order weighted 0.5 ** ((cutoff - 1 - day) / half_life). For a cart the
  features of candidate c are
      f_co(c)  = log(sum_{i in cart} CO(i, c) / (N(i) + 5) + co_eps)
      f_rec(c) = the same over the recency-weighted counts
  so a cart without evidence for c gives log(co_eps).
- Training sees the same features time-causally (causal_pair_sums): an example of
  day t sees only the orders of days before t, weighted relative to t, which is
  what a query of day t sees after the nightly refresh.
- The 8 position features of an item at its store (position_raw): its popularity
  percentile, its lift in each of 5 dayparts, how often it is bought alone and its
  basket size, each shrunk toward the store's own baseline with 10 pseudo-orders.
  PositionScaler standardizes them; an item without a sale gets 0 everywhere.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import math
from typing import Callable, Iterable, Mapping, Sequence

import numpy as np

from commerce.packages.contracts.ids import canonical_json

KST = timezone(timedelta(hours=9))  # fixed +09:00, no daylight time
CART_ORDER_PURPOSE = "cart_order"
CART_LENGTH_PURPOSE = "gci_s2_k"  # the research G's hash key, kept so the same order gives the same cart (parity)
DATA_SEED = 0
MAX_CART = 3
POP_A = 0.5  # f0 = log(pop + POP_A)
CO_BETA = 5.0  # pair rate CO(i, c) / (N(i) + CO_BETA)
POSITION_BETA = 10.0  # pseudo-orders that shrink an item's position features toward its store
DAYPARTS = ("morning", "lunch", "afternoon", "dinner", "night")
DAYPART_START = (0, 11, 14, 17, 21)  # [start, next start) local hours; night ends at 24
POSITION_COLUMNS = ("pop_pct",) + tuple("dp_" + d for d in DAYPARTS) + ("solo_rel", "rel_basket")
N_POSITION = len(POSITION_COLUMNS)
VALIDATION_SHARE = 10  # one held-out order in ten
MIN_VALIDATION_ORDERS = 20  # qualifying orders a store needs before any is held out
# The name of what this module outputs for G (orders, cart examples, StoreCounts, position_raw and the
# constants above). It is part of the v3 manifest's preprocessing_version (serving.preprocessing_for), so
# a change to any of these outputs needs a new value, as for z_cache.PREPROCESSING_VERSION.
KIOSK_FEATURES_VERSION = "kiosk_features.v1"


def uniform(purpose: str, seed: int, entity) -> float:
    """A uniform in [0, 1) from sha256('purpose:seed:entity'), stable across runs and machines."""
    digest = hashlib.sha256(("%s:%d:%s" % (purpose, int(seed), entity)).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / 2.0 ** 64


@dataclass(frozen=True)
class KioskOrder:
    order_id: str
    items: tuple[str, ...]  # distinct, sorted
    day: int  # local calendar day, date.toordinal()
    hour: int  # local hour 0-23

    def __post_init__(self):
        if not self.items or tuple(sorted(set(self.items))) != tuple(self.items):
            raise ValueError("an order lists its distinct items once, sorted")
        if not 0 <= int(self.hour) <= 23:
            raise ValueError("hour must be a local hour 0-23")


def kst_time(instant: datetime) -> datetime:
    """Wall-clock Korean time (naive) of an aware instant."""
    if instant.tzinfo is None:
        raise ValueError("an absolute purchase time must carry its time zone")
    return instant.astimezone(KST).replace(tzinfo=None)


def orders_from_baskets(baskets: Iterable, known_items: Iterable[str] | None = None,
                        local_time: Callable[[datetime], datetime] = kst_time) -> list[KioskOrder]:
    """LocalBaskets (data_adapters.baskets) -> KioskOrders in input order.

    known_items: the items with catalog text; lines of other items are dropped before
    anything is counted, and an order left empty is dropped. Relative-time baskets
    (Instacart) raise ValueError: they have no calendar day. local_time maps the
    basket's instant to local wall-clock time (dunnhumby.new_york_time in the lab).
    """
    known = None if known_items is None else frozenset(known_items)
    out, seen = [], set()
    for b in baskets:
        if b.time_kind != "absolute" or not isinstance(b.time_value, datetime):
            raise ValueError("kiosk orders need absolute purchase times (relative-time data has no calendar)")
        if b.basket_id_local in seen:
            raise ValueError("an order id appears twice")
        seen.add(b.basket_id_local)
        items = tuple(sorted(i for i in b.item_ids if known is None or i in known))
        if not items:
            continue
        local = local_time(b.time_value)
        out.append(KioskOrder(b.basket_id_local, items, local.date().toordinal(), local.hour))
    return out


@dataclass(frozen=True)
class LedgerBasket:
    """What G reads of one ledger basket: the order, not the buyer (D0036, D0038)."""
    basket_id_local: str
    time_kind: str
    time_value: object
    item_ids: frozenset


def orders_from_ledger(baskets: Iterable, known_items: Iterable[str] | None = None,
                       local_time: Callable[[datetime], datetime] = kst_time) -> list[KioskOrder]:
    """The store's KioskOrders from its ledger (purchase_event.v1 live and v2 baskets alike), by
    basket only: each basket is first reduced to a LedgerBasket (basket id, time, items), so no
    buyer field (customer_id_local, a v1 guest-<ticket> included) is read or passed on.
    Relative-time baskets are skipped (they have no calendar day).

    The ledger is unique per (source, basket_id_local) (purchase_event_id), not per
    basket_id_local: a live order keeps its basket ID as the order ID and a basket of another
    source (a replay) becomes "<source>:<basket_id_local>", so a replay basket that shares a
    live basket's ID is a separate order. Every basket's day and hour are local_time's (KST
    in the service, also for a replay basket)."""
    rows = [LedgerBasket(b.basket_id_local if b.source == "live" else "%s:%s" % (b.source, b.basket_id_local),
                         b.time_kind, b.time_value, frozenset(b.item_ids))
            for b in baskets if b.time_kind == "absolute"]
    return orders_from_baskets(rows, known_items, local_time)


def daypart(hour: int) -> int:
    """Index into DAYPARTS of a local hour: morning [0, 11), lunch [11, 14), afternoon
    [14, 17), dinner [17, 21), night [21, 24)."""
    if not 0 <= int(hour) <= 23:
        raise ValueError("hour must be 0-23")
    return sum(1 for start in DAYPART_START[1:] if hour >= start)


# --- catalog, popularity and cart examples ----------------------------------------------

def popularity(orders: Iterable[KioskOrder]) -> dict[str, int]:
    """Orders with each item (1-item orders count too)."""
    pop: dict[str, int] = {}
    for o in orders:
        for i in o.items:
            pop[i] = pop.get(i, 0) + 1
    return pop


def training_catalog(orders: Iterable[KioskOrder]) -> tuple[str, ...]:
    """The items sold in the orders, by (-pop, item_id): the training softmax runs over these."""
    pop = popularity(orders)
    return tuple(sorted(pop, key=lambda i: (-pop[i], i)))


def cart_order(order_id: str, items: Iterable[str], seed: int = DATA_SEED) -> tuple[str, ...]:
    """The order's items in the fixed pseudo-random add-to-cart order (ties by item id)."""
    return tuple(sorted(set(items), key=lambda i: (uniform(CART_ORDER_PURPOSE, seed, "%s:%s" % (order_id, i)), i)))


def cart_length(order_id: str, n_items: int, max_cart: int = MAX_CART, seed: int = DATA_SEED) -> int:
    """Items in the training cart of an n-item order: 1..min(n - 1, max_cart), fixed per order."""
    if n_items < 2:
        raise ValueError("an order needs two items to split into a cart and an answer")
    kmax = min(n_items - 1, int(max_cart))
    return 1 + min(int(uniform(CART_LENGTH_PURPOSE, seed, order_id) * kmax), kmax - 1)


@dataclass(frozen=True)
class CartExample:
    order_id: str
    cart: tuple[str, ...]  # oldest first
    answers: tuple[str, ...]
    items: tuple[str, ...]  # every catalog item of the order (leave-one-order-out)
    day: int


def cart_examples(orders: Iterable[KioskOrder], catalog: Iterable[str] | None = None,
                  max_cart: int = MAX_CART) -> list[CartExample]:
    """One example per order with >= 2 distinct catalog items, sorted by order id."""
    keep = None if catalog is None else frozenset(catalog)
    out = []
    for o in sorted(orders, key=lambda o: o.order_id):
        items = [i for i in o.items if keep is None or i in keep]
        if len(items) < 2:
            continue
        ordered = cart_order(o.order_id, items)
        k = cart_length(o.order_id, len(ordered), max_cart)
        out.append(CartExample(o.order_id, ordered[:k], ordered[k:], tuple(sorted(items)), int(o.day)))
    return out


def has_cart_examples(orders: Iterable[KioskOrder], catalog: Iterable[str] | None = None) -> bool:
    """True iff an order has >= 2 distinct catalog items, i.e. a training round would run."""
    keep = None if catalog is None else frozenset(catalog)
    return any(sum(1 for i in o.items if keep is None or i in keep) >= 2 for o in orders)


def is_validation_order(seller_id: str, order_id: str) -> bool:
    """The fixed held-out orders of a store (D0038): independent of the run seed and the round."""
    digest = hashlib.sha256(canonical_json(["kiosk_val", seller_id, order_id])).hexdigest()
    return int(digest[:8], 16) % VALIDATION_SHARE == 0


def split_examples(seller_id: str, examples: Sequence[CartExample]) -> tuple[list[int], list[int]]:
    """(training, validation) example indices. Orders are held out only when the store has at
    least MIN_VALIDATION_ORDERS examples and at least one example still trains; otherwise
    every example trains and validation is empty (loss_mean null)."""
    every = list(range(len(examples)))
    if len(examples) < MIN_VALIDATION_ORDERS:
        return every, []
    val = [k for k, e in enumerate(examples) if is_validation_order(seller_id, e.order_id)]
    if len(val) == len(examples):
        return every, []
    held = set(val)
    return [k for k in every if k not in held], val


# --- the store pair memory --------------------------------------------------------------

def recency_weights(days, cutoff_day: int, half_life: float) -> np.ndarray:
    """0.5 ** ((cutoff - 1 - day) / half_life): an order of the last day before the cutoff weighs 1."""
    return np.power(0.5, (int(cutoff_day) - 1 - np.asarray(days, dtype=np.float64)) / float(half_life))


class StoreCounts:
    """The store's popularity and pair memory from its orders with day < cutoff_day, over
    `items` in that order (sold and unsold). Dense float64 C x C; the store counts them
    itself and sends them nowhere. A day's own orders count from the next day (R1)."""

    def __init__(self, orders: Iterable[KioskOrder], items: Sequence[str], cutoff_day: int, half_life: float):
        if not float(half_life) > 0:
            raise ValueError("half_life must be > 0")
        self.items = tuple(items)
        self.cutoff_day, self.half_life = int(cutoff_day), float(half_life)
        index = {item: k for k, item in enumerate(self.items)}
        if len(index) != len(self.items):
            raise ValueError("items must be distinct")
        n = len(self.items)
        self.co = np.zeros((n, n))
        self.co_w = np.zeros((n, n))
        self.n_orders = 0
        for o in orders:
            if o.day >= self.cutoff_day:
                continue
            li = np.array([index[i] for i in o.items if i in index], dtype=np.int64)
            if not len(li):
                continue
            self.n_orders += 1
            w = recency_weights([o.day], self.cutoff_day, self.half_life)[0]
            self.co[np.ix_(li, li)] += 1.0
            self.co_w[np.ix_(li, li)] += w
        self.pop = np.diag(self.co).copy()
        self.pop_w = np.diag(self.co_w).copy()


def storeco_features(counts: StoreCounts, cart: Sequence[int], candidates: Sequence[int],
                     co_eps: float) -> tuple[np.ndarray, np.ndarray]:
    """(f_co, f_rec), float64 per candidate, for a cart of local indices; candidates are local
    indices, -1 for an item the store does not know. An empty cart, an unknown candidate and
    a pair never bought together give log(co_eps)."""
    cand = np.asarray(candidates, dtype=np.int64)
    ctx = np.asarray(cart, dtype=np.int64)
    zero = math.log(co_eps)
    f_co, f_rec = np.full(len(cand), zero), np.full(len(cand), zero)
    ok = cand >= 0
    if len(ctx) and ok.any():
        cols = cand[ok]
        for f, mat, n in ((f_co, counts.co, counts.pop), (f_rec, counts.co_w, counts.pop_w)):
            m = mat[ctx][:, cols]
            f[ok] = np.log((m / (n[ctx] + CO_BETA)[:, None]).sum(axis=0) + co_eps)
    return f_co, f_rec


def causal_pair_sums(orders: Iterable[KioskOrder], catalog: Sequence[str], examples: Sequence[CartExample],
                     half_life: float) -> tuple[np.ndarray, np.ndarray]:
    """(co, rec), float32 [n_examples x n_catalog]: for an example of day t and catalog item c,
    sum_{i in cart} CO_{<t}(i, c) / (N_{<t}(i) + CO_BETA) over the orders of days before t
    (never the example's own order, another order of day t or a later one), and the same with
    every order weighted 0.5 ** ((t - 1 - day) / half_life). The loss takes log(. + co_eps).

    Running counts over the example days in increasing order: before day t's examples the
    weighted counts are decayed by 0.5 ** ((t - t_prev) / half_life) and the orders of days
    in [t_prev, t) are added.
    """
    hl = float(half_life)
    index = {item: k for k, item in enumerate(catalog)}
    n_cat, n_ex = len(index), len(examples)
    co, rec = np.zeros((n_ex, n_cat)), np.zeros((n_ex, n_cat))
    pairs, pair_day = [], []
    for o in orders:
        li = np.array([index[i] for i in o.items if i in index], dtype=np.int64)
        if len(li):
            pairs.append((li[:, None] * n_cat + li[None, :]).ravel())
            pair_day.append(np.full(len(li) * len(li), int(o.day), dtype=np.int64))
    if not (n_ex and n_cat and pairs):
        return co.astype(np.float32), rec.astype(np.float32)
    flat, days = np.concatenate(pairs), np.concatenate(pair_day)
    o = np.argsort(days, kind="stable")
    flat, days = flat[o], days[o]
    ctx = np.full((n_ex, max(1, max(len(e.cart) for e in examples))), -1, dtype=np.int64)
    for k, e in enumerate(examples):
        ctx[k, :len(e.cart)] = [index[i] for i in e.cart]
    ex_day = np.array([e.day for e in examples], dtype=np.int64)
    U, W = np.zeros(n_cat * n_cat), np.zeros(n_cat * n_cat)
    done, prev = 0, None
    for t in np.unique(ex_day):
        t = int(t)
        if prev is not None:
            W *= 0.5 ** ((t - prev) / hl)
        end = int(np.searchsorted(days, t, "left"))
        if end > done:
            f = flat[done:end]
            U += np.bincount(f, minlength=n_cat * n_cat)
            W += np.bincount(f, weights=np.power(0.5, (t - 1 - days[done:end].astype(np.float64)) / hl),
                             minlength=n_cat * n_cat)
            done = end
        prev = t
        sel = np.flatnonzero(ex_day == t)
        r = ctx[sel]
        ok = r >= 0
        r0 = np.where(ok, r, 0)
        for out, M in ((co, U), (rec, W)):
            M2 = M.reshape(n_cat, n_cat)
            g = M2[r0] / (M2[r0, r0] + CO_BETA)[..., None]
            g[~ok] = 0.0
            out[sel] = g.sum(axis=1)
    return co.astype(np.float32), rec.astype(np.float32)


# --- position features ------------------------------------------------------------------

def _average_ranks(values: np.ndarray) -> np.ndarray:
    """1-based ranks with ties sharing their average rank."""
    values = np.asarray(values, dtype=np.float64)
    order = np.argsort(values, kind="stable")
    ranks = np.empty(len(values))
    sorted_values = values[order]
    start = 0
    while start < len(values):
        end = start
        while end + 1 < len(values) and sorted_values[end + 1] == sorted_values[start]:
            end += 1
        ranks[order[start:end + 1]] = (start + end) / 2.0 + 1.0
        start = end + 1
    return ranks


def _logit(p):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def position_raw(orders: Sequence[KioskOrder], items: Sequence[str]) -> tuple[np.ndarray, np.ndarray]:
    """(raw float32 [len(items) x 8] in POSITION_COLUMNS order, sold bool [len(items)]).

    Over the store's orders (lines of items outside `items` are not counted; the caller has
    already dropped items without text):
      pop_pct    = (average rank of the item's order count among the store's sold items - 0.5) / m
      dp_d       = log(((orders of the item in daypart d + 10 p_d) / (n + 10)) / p_d),
                   p_d = (store orders in d + 1) / (store orders + 5)
      solo_rel   = logit((1-item orders with the item + 10 s) / (n + 10)) - logit(s),
                   s = (store 1-item orders + 0.5) / (store orders + 1)
      rel_basket = log(((sum of the item's order sizes + 10 mu) / (n + 10)) / mu), mu = mean order size
    computed in float64 and stored as float32; non-finite values become 0. An unsold item's
    row is 0 and sold False.
    """
    index = {item: k for k, item in enumerate(items)}
    n_items = len(index)
    raw = np.zeros((n_items, N_POSITION), dtype=np.float32)
    rows = [(o, [index[i] for i in o.items if i in index]) for o in orders]
    rows = [(o, li) for o, li in rows if li]
    sold = np.zeros(n_items, dtype=bool)
    if not rows:
        return raw, sold
    n = np.zeros(n_items)
    solo = np.zeros(n_items)
    ndsum = np.zeros(n_items)
    idp = np.zeros((n_items, len(DAYPARTS)))
    sdp = np.zeros(len(DAYPARTS))
    store_orders, store_solo, size_sum = 0, 0, 0
    for o, li in rows:
        nd, d = len(li), daypart(o.hour)
        store_orders += 1
        store_solo += nd == 1
        size_sum += nd
        sdp[d] += 1
        n[li] += 1
        solo[li] += nd == 1
        ndsum[li] += nd
        idp[li, d] += 1
    sold = n > 0
    k = np.flatnonzero(sold)
    ns = n[k]
    O = float(store_orders)
    f = np.zeros((len(k), N_POSITION))
    f[:, 0] = (_average_ranks(ns) - 0.5) / len(k)
    p_t = (sdp + 1) / (O + 5)
    share = (idp[k] + POSITION_BETA * p_t) / (ns[:, None] + POSITION_BETA)
    f[:, 1:1 + len(DAYPARTS)] = np.log(share / p_t)
    sig = (store_solo + 0.5) / (O + 1)
    f[:, 6] = _logit((solo[k] + POSITION_BETA * sig) / (ns + POSITION_BETA)) - _logit(sig)
    mu = size_sum / O
    f[:, 7] = np.log(((ndsum[k] + POSITION_BETA * mu) / (ns + POSITION_BETA)) / mu)
    out = f.astype(np.float32)
    out[~np.isfinite(out)] = 0.0
    raw[k] = out
    return raw, sold


@dataclass
class PositionScaler:
    """Column mean and standard deviation (ddof 0) of the position features, fixed per release.
    The service release carries values fitted in the lab on public data (D0038); stores never
    refit or send them. sums() is lab bookkeeping only (count, sum, sum of squares per column)."""
    mean: np.ndarray = field(default_factory=lambda: np.zeros(N_POSITION))
    std: np.ndarray = field(default_factory=lambda: np.ones(N_POSITION))

    @staticmethod
    def sums(rows: np.ndarray) -> tuple[int, np.ndarray, np.ndarray]:
        x = np.asarray(rows, dtype=np.float32).astype(np.float64).reshape(-1, N_POSITION)
        return len(x), x.sum(0), (x * x).sum(0)

    @classmethod
    def fit(cls, rows: np.ndarray) -> "PositionScaler":
        """Fit on the sold items' raw rows pooled over the training stores."""
        x = np.asarray(rows, dtype=np.float32).astype(np.float64).reshape(-1, N_POSITION)
        if not len(x):
            return cls()
        return cls(mean=x.mean(0), std=x.std(0))

    def apply(self, raw: np.ndarray, sold: np.ndarray | None = None) -> np.ndarray:
        """float32 standardized rows; a constant column (std <= 1e-9) and every unsold row are 0."""
        x = np.asarray(raw, dtype=np.float32).astype(np.float64)
        sd = np.asarray(self.std, dtype=np.float64)
        ok = sd > 1e-9
        out = np.where(ok, (x - np.asarray(self.mean, dtype=np.float64)) / np.where(ok, sd, 1.0), 0.0)
        out = out.astype(np.float32)
        if sold is not None:
            out[~np.asarray(sold, dtype=bool)] = 0.0
        return out


# --- one store's training arrays --------------------------------------------------------

@dataclass
class TrainingSet:
    """One store's cart examples as arrays over its training catalog (example order = order id)."""
    catalog: tuple[str, ...]
    examples: list[CartExample]
    ctx: np.ndarray  # int64 [n x max_cart], catalog indices right-aligned oldest first, -1 pads
    answers: np.ndarray  # bool [n x C]
    in_cart: np.ndarray  # bool [n x C]
    own_order: np.ndarray  # bool [n x C], every item of the example's own order
    pop: np.ndarray  # float64 [C], orders with the item over the whole snapshot
    co: np.ndarray | None  # float32 [n x C] causal pair sums (storeco)
    rec: np.ndarray | None
    position_raw: np.ndarray  # float32 [C x 8]

    @property
    def n(self) -> int:
        return len(self.examples)


def training_set(orders: Sequence[KioskOrder], *, max_cart: int = MAX_CART, storeco: bool = True,
                 half_life: float = 14.0) -> TrainingSet:
    orders = list(orders)
    catalog = training_catalog(orders)
    pop_map = popularity(orders)
    index = {item: k for k, item in enumerate(catalog)}
    examples = cart_examples(orders, catalog, max_cart)
    n, C = len(examples), len(catalog)
    ctx = np.full((n, int(max_cart)), -1, dtype=np.int64)
    answers = np.zeros((n, C), dtype=bool)
    in_cart = np.zeros((n, C), dtype=bool)
    own = np.zeros((n, C), dtype=bool)
    for k, e in enumerate(examples):
        cart = [index[i] for i in e.cart]
        ctx[k, int(max_cart) - len(cart):] = cart
        in_cart[k, cart] = True
        answers[k, [index[i] for i in e.answers]] = True
        own[k, [index[i] for i in e.items]] = True
    co = rec = None
    if storeco:
        co, rec = causal_pair_sums(orders, catalog, examples, half_life)
    raw, _ = position_raw(orders, catalog)
    return TrainingSet(catalog, examples, ctx, answers, in_cart, own,
                       np.array([pop_map[i] for i in catalog], dtype=np.float64), co, rec, raw)


def text_matrix(items: Sequence[str], vectors: Mapping[str, np.ndarray], d_text: int) -> np.ndarray:
    """float32 [len(items) x d_text] name vectors in item order."""
    out = np.zeros((len(items), d_text), dtype=np.float32)
    for k, item in enumerate(items):
        out[k] = vectors[item]
    return out
