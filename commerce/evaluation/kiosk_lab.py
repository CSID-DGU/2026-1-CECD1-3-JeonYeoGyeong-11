"""federated_lab_sim of the kiosk model G (D0038, architecture_version 3): an UNPROTECTED FL simulation.

    python -m commerce.evaluation.kiosk_lab --data synthetic --stores 5 --encoder hash
    python -m commerce.evaluation.kiosk_lab --data dunnhumby --dunnhumby-dir fedcommerce/data --stores 20 \\
        --menu-size 100 --arm G

Each store keeps its orders (kiosk_data.KioskOrder, local day and hour). Before the
training cutoff every store builds its cart examples, leave-one-order-out popularity,
time-causal pair sums and position features. The position scaler is fitted on the
training stores' pooled sold-item rows and fixed in the model's buffers. Every round
each store with a cart example trains one epoch from the same global state
(kiosk_g.train_store, seed from the store, run seed and round) and returns its delta.
The round is kept only if every store completed; then the global state adds the
uniform mean of the deltas: C's aggregation core round_core.aggregate_uniform, the
function fl_lab calls (D0017, D0018; unprotected, D0020). The research G took an
example-weighted mean, so the record says the numbers are not comparable.

Evaluation follows the research's daily refresh (R1): for each evaluation day t
the store recounts popularity and pair memory from every order before t, while the
network and the position block stay as fitted. The queries follow the research S2
task: for each evaluation order and each k in EVAL_CART_K = (1, 2, 3) with >= k + 1
distinct store items, the cart is the first k items of the order's add-to-cart order
(kiosk_data.cart_order) and the rest are the answers (binary gains: the orders carry
no quantity). Candidates are the store's items outside the cart. Metrics are
store-macro hr@4 and ndcg@10 over the queries (A's metrics module, ties at their
expected value) for the arm, store popularity and the learned prior term without the
network.

Output (Git-ignored runs/): kiosk_weights.pt (the final round's shared state and the
arm's config) and record.json. The arm F (G without the pair memory) is labelled
kiosk.S2_F.lab: it is not a registry architecture. release_bundle turns an arm G
run with the MiniLM encoder into a v3 kiosk_cart release folder (bundle_kiosk); it
refuses hash-encoder and arm F runs.
"""
import argparse
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import time
from typing import Callable

import numpy as np
import torch

from commerce.evaluation.metrics.ranking import MacroAverager, expected_metrics
from commerce.packages.contracts.ids import canonical_json
from commerce.packages.recommender.kiosk_data import (
    PositionScaler, StoreCounts, cart_order, has_cart_examples, orders_from_baskets, position_raw,
    text_matrix, training_set, KioskOrder,
)
from commerce.packages.recommender.kiosk_g import (
    KIOSK_ARCHITECTURES, StoreState, build_model, make_block, score_cart, shared_state, train_store,
)
from commerce.services.fl_coordinator.round_core import aggregate_uniform

LABELS = ["비보호 FL 시뮬레이션 (unprotected FL simulation, D0020)", "pilot / exploratory", "single seed",
          "not comparable to research numbers (data, name vectors, uniform mean)"]
ARM_LABELS = {"G": "kiosk.S2_G.v1", "F": "kiosk.S2_F.lab"}  # F = G with storeco off; not in KIOSK_ARCHITECTURES
EVAL_CART_K = (1, 2, 3)  # the research S2 task's cart lengths
SYNTH_BASE = date(2026, 1, 5)  # day 0 of the synthetic generator (a Monday)
SYNTH_DAYS = 60


def aggregate(deltas, device) -> dict | None:
    """C's core on the CPU deltas (as fl_lab.aggregate); None when the round is discarded."""
    mean = aggregate_uniform(deltas)
    return None if mean is None else {k: torch.from_numpy(v).to(device) for k, v in mean.items()}


def client_seed(store: str, seed: int, rnd: int) -> int:
    return int(hashlib.sha256(canonical_json(["train", store, seed, "r%d" % rnd])).hexdigest()[:8], 16) & 0x7FFFFFFF


# --- data -------------------------------------------------------------------------------

def synthetic_stores(n_stores: int, seed: int = 0, days: int = SYNTH_DAYS, menu: int = 12) -> dict:
    """Small kiosk stores with planted co-purchase pairs. Ids are synthetic (>= 990000):
    stores syn-s-990101.., items syn-p-990001.., orders syn-o-990500..; no raw value is used.
    Store k sells `menu` of 24 shared menu names; mains pull a fixed side and drinks follow
    the hour, so the pair memory and the dayparts carry signal."""
    rng = random.Random(seed)
    names = ["burger %d" % k for k in range(8)] + ["fries %d" % k for k in range(8)] + \
            ["drink %d" % k for k in range(8)]
    stores, order_no = {}, 990500
    for s in range(n_stores):
        store = "syn-s-%d" % (990101 + s)
        picked = sorted(rng.sample(range(len(names)), menu))
        items = tuple("syn-p-%d" % (990001 + 100 * s + k) for k in range(menu))
        texts = {item: names[j] for item, j in zip(items, picked)}
        kind = {item: names[j].split()[0] for item, j in zip(items, picked)}
        mains = [i for i in items if kind[i] == "burger"] or list(items[:1])
        sides = [i for i in items if kind[i] == "fries"] or list(items[-1:])
        drinks = [i for i in items if kind[i] == "drink"] or list(items[-1:])
        partner = {m: sides[k % len(sides)] for k, m in enumerate(mains)}
        weights = [1.0 / (k + 1) for k in range(len(mains))]
        orders = []
        for day in range(days):
            for _ in range(rng.randint(1, 6)):
                hour = rng.choice((8, 12, 13, 15, 18, 19, 22))
                basket = {rng.choices(mains, weights)[0]}
                main = next(iter(basket))
                if rng.random() < 0.7:
                    basket.add(partner[main])
                if rng.random() < (0.6 if hour >= 17 else 0.3):
                    basket.add(drinks[hour % len(drinks)])
                if rng.random() < 0.2:
                    basket.add(rng.choice(items))
                orders.append(KioskOrder("syn-o-%d" % order_no, tuple(sorted(basket)),
                                         (SYNTH_BASE + timedelta(days=day)).toordinal(), hour))
                order_no += 1
        stores[store] = {"items": items, "texts": texts, "orders": orders}
    return stores


def dunnhumby_stores(args, record) -> dict:
    """The first --stores roster stores; each keeps its --menu-size best-selling items before the
    training cutoff (a kiosk-size stand-in) and orders in New York local time."""
    from commerce.packages.data_adapters.baskets import basket_from_event
    from commerce.packages.data_adapters.dunnhumby import load_dunnhumby, new_york_time, seller_id
    from commerce.packages.data_adapters.text import catalog_item_text
    full = load_dunnhumby(args.dunnhumby_dir)
    chosen = sorted(full.roster)[:args.stores]
    keep = {seller_id(str(s)) for s in chosen}
    baskets, texts = {}, {}
    for event in full.events:
        if event["seller_id"] in keep:
            b = basket_from_event(event)
            baskets.setdefault(b.seller_id, []).append(b)
    for item in full.catalog_items:
        if item["seller_id"] in keep:
            texts.setdefault(item["seller_id"], {})[item["item_id_local"]] = catalog_item_text(item)
    train_end = args.train_end.toordinal()
    stores = {}
    for store in sorted(baskets):
        if not texts.get(store):
            continue  # no item with catalog text: every line would be dropped
        every = orders_from_baskets(baskets[store], texts[store], local_time=new_york_time)
        pop = {}
        for o in every:
            if o.day < train_end:
                for i in o.items:
                    pop[i] = pop.get(i, 0) + 1
        menu = sorted(pop, key=lambda i: (-pop[i], i))[:args.menu_size]
        menu_set = set(menu)
        orders = []
        for o in every:
            items = tuple(i for i in o.items if i in menu_set)
            if items:
                orders.append(replace(o, items=items))
        stores[store] = {"items": tuple(sorted(menu)), "texts": {i: texts[store][i] for i in menu}, "orders": orders}
    record["data"] = {"source": "dunnhumby", "chosen_stores": chosen, "menu_size": args.menu_size,
                      "rule": "first --stores roster stores by id; each keeps its top --menu-size items before "
                              "the training cutoff", "local_time": "America/New_York"}
    return stores


def hash_encoder(d_text: int) -> Callable[[list], np.ndarray]:
    """A deterministic stand-in for the name encoder (unit vectors from the text's hash) for
    synthetic smoke runs and tests: never a result about name vectors."""
    def encode(texts):
        out = np.zeros((len(texts), d_text), dtype=np.float32)
        for k, t in enumerate(texts):
            seed = int(hashlib.sha256(t.encode("utf-8")).hexdigest()[:8], 16)
            v = np.random.default_rng(seed).standard_normal(d_text)
            out[k] = v / np.linalg.norm(v)
        return out
    return encode


def minilm_encoder(args, record, closers: list):
    from commerce.evaluation.encoder_probe import CANDIDATES
    from commerce.packages.recommender.text_encoder import FrozenTextEncoder
    from commerce.packages.recommender.z_cache import ZCache
    spec = CANDIDATES["minilm-l12"]
    model_dir = args.encoder_cache / spec.model_id.replace("/", "__") / spec.revision
    args.z_cache.parent.mkdir(parents=True, exist_ok=True)
    cache = ZCache(args.z_cache, FrozenTextEncoder(model_dir, spec), model_dir)
    closers.append(cache.close)
    record["encoder"] = {"text_artifact_hash": cache.text_artifact_hash,
                         "preprocessing_version": cache.preprocessing_version}
    return lambda texts: np.asarray(cache.vectors(list(texts)), dtype=np.float32)


# --- training and evaluation ------------------------------------------------------------

def build_blocks(stores: dict, train_end: int, encode, config, device):
    """(blocks of the cohort, fitted scaler, cohort): every store with a cart example before train_end."""
    sets, rows = {}, []
    for store, info in sorted(stores.items()):
        train = [o for o in info["orders"] if o.day < train_end]
        if not has_cart_examples(train):
            continue
        ts = training_set(train, max_cart=config.max_cart, storeco=config.storeco,
                          half_life=config.co_half_life)
        sets[store] = ts
        rows.append(ts.position_raw)
    scaler = PositionScaler.fit(np.vstack(rows)) if rows else PositionScaler()
    blocks = {}
    for store, ts in sets.items():
        z = encode([stores[store]["texts"][i] for i in ts.catalog])
        blocks[store] = make_block(ts, z, scaler, device, storeco=config.storeco)
    return blocks, scaler, sorted(sets)


def run_rounds(model, blocks: dict, rounds: int, *, epochs: int = 1, batch_size: int = 128, lr: float = 1e-3,
               seed_of: Callable[[str, int], int], device="cpu", start_state=None, log=print):
    """FedAvg with C's uniform core; returns (final global state, discarded rounds, history)."""
    glob = {k: v.to(device) for k, v in (start_state or shared_state(model)).items()}
    discarded, history = 0, []
    started = time.perf_counter()
    for rnd in range(rounds):
        deltas, losses = [], []
        for store in sorted(blocks):
            block = blocks[store]
            if block.n == 0:
                deltas.append(None)
                continue
            delta, info = train_store(model, glob, block, epochs=epochs, batch_size=batch_size, lr=lr,
                                      seed=seed_of(store, rnd))
            deltas.append(delta if info.steps > 0 else None)
            losses += info.losses
        mean = aggregate(deltas, device)
        if mean is None:
            discarded += 1
            history.append({"round": rnd + 1, "kept": False})
            continue
        glob = {k: v + mean[k] for k, v in glob.items()}
        history.append({"round": rnd + 1, "kept": True,
                        "train_loss_mean": float(np.mean(losses)) if losses else None})
        if log is not None:
            log("round %d/%d %.0fs" % (rnd + 1, rounds, time.perf_counter() - started))
    model.load_state_dict(glob)
    model.eval()
    return glob, discarded, history


def eval_queries(orders, items, cart_k=EVAL_CART_K) -> list[tuple[str, tuple, tuple]]:
    """(query id, cart, answers) of the research S2 task: orders by order id, then each k in
    cart_k with >= k + 1 distinct items of `items`; cart = the first k items in the order's
    add-to-cart order, answers = the rest. The query id '<order id>:k<k>' is unique."""
    keep = frozenset(items)
    out = []
    for o in sorted(orders, key=lambda o: o.order_id):
        seq = cart_order(o.order_id, [i for i in o.items if i in keep])
        for k in cart_k:
            if len(seq) >= k + 1:
                out.append(("%s:k%d" % (o.order_id, k), seq[:k], seq[k:]))
    return out


def evaluate(model, stores: dict, scaler: PositionScaler, train_end: int, eval_end: int, encode, arm: str) -> dict:
    """Store-macro hr@4 and ndcg@10 per arm over the evaluation days' S2 queries (eval_queries),
    recounting each day (R1)."""
    cfg = model.config
    arms = {arm: MacroAverager(), "store popularity": MacroAverager(), "prior only (no network)": MacroAverager()}
    for store, info in sorted(stores.items()):
        items = info["items"]
        train = [o for o in info["orders"] if o.day < train_end]
        raw, sold = position_raw(train, items)
        position = scaler.apply(raw, sold)
        z = text_matrix(items, dict(zip(items, encode([info["texts"][i] for i in items]))), cfg.d_text)
        by_day = {}
        for o in info["orders"]:
            if train_end <= o.day < eval_end:
                by_day.setdefault(o.day, []).append(o)
        for day in sorted(by_day):
            counts = StoreCounts(info["orders"], items, day, cfg.co_half_life)
            state = StoreState(items, z, position, counts)
            for qid, cart, answers in eval_queries(by_day[day], items):
                cands, scores = score_cart(model, state, cart)
                wanted = set(answers)
                rel = [k for k, c in enumerate(cands) if c in wanted]
                _, prior = score_cart(model, state, cart, neural=False)
                pop = np.array([counts.pop[state.index[c]] for c in cands])
                for name, s in ((arm, scores), ("store popularity", pop), ("prior only (no network)", prior)):
                    m = expected_metrics(s, rel, ks=(4, 10))
                    arms[name].add(store, qid, {"hr@4": m["hr@4"], "ndcg@10": m["ndcg@10"]})
    return {name: {k: v for k, v in a.result().items() if k != "per_seller"} for name, a in arms.items()}


def _date(text: str) -> date:
    return date.fromisoformat(text)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default="synthetic", choices=("synthetic", "dunnhumby"))
    parser.add_argument("--dunnhumby-dir", type=Path)
    parser.add_argument("--stores", type=int, default=5)
    parser.add_argument("--menu-size", type=int, default=100)  # dunnhumby only
    parser.add_argument("--arm", default="G", choices=("G", "F"))  # F = G without the pair memory
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--local-epochs", type=int, default=1)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--train-end", type=_date)  # orders before this local date train
    parser.add_argument("--eval-end", type=_date)  # evaluation days are [train-end, eval-end)
    parser.add_argument("--encoder", default="minilm", choices=("minilm", "hash"))
    parser.add_argument("--encoder-cache", type=Path, default=Path("commerce/evaluation/cache/encoders"))
    parser.add_argument("--z-cache", type=Path, default=Path("commerce/evaluation/cache/z/kiosk.sqlite"))
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    parser.add_argument("--out-dir", type=Path, default=Path("commerce/evaluation/runs/kiosk_lab"))
    parser.add_argument("--quiet", action="store_true")  # no progress or summary on stdout
    args = parser.parse_args(argv)
    closers: list = []
    try:
        return _run(args, closers)
    finally:
        for close in closers:
            close()


def _run(args, closers: list) -> Path:
    torch.set_num_threads(args.threads)
    device = torch.device(args.device)
    config = KIOSK_ARCHITECTURES[3] if args.arm == "G" else replace(KIOSK_ARCHITECTURES[3], storeco=False)

    if args.data == "synthetic":
        args.train_end = args.train_end or SYNTH_BASE + timedelta(days=45)
        args.eval_end = args.eval_end or SYNTH_BASE + timedelta(days=SYNTH_DAYS)
    else:
        from commerce.packages.data_adapters.dunnhumby import WEEK2_START
        if args.dunnhumby_dir is None:
            raise SystemExit("--data dunnhumby needs --dunnhumby-dir")
        args.train_end = args.train_end or WEEK2_START + timedelta(weeks=38)  # validation weeks 40-43
        args.eval_end = args.eval_end or WEEK2_START + timedelta(weeks=42)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    record = {"run": "D0038 kiosk federated_lab_sim", "architecture": ARM_LABELS[args.arm],
              "arm": args.arm, "config": asdict(config), "mode": LABELS[0],
              "evaluation": "research S2 queries: k in (1, 2, 3), cart = first k of the add-to-cart order, "
                            "binary gains",
              "aggregation": "C core round_core.aggregate_uniform: all complete or discard, uniform mean in float64 "
                             "(the research G used an example-weighted mean)",
              "started_at": stamp, "settings": {k: (str(v) if isinstance(v, (Path, date)) else v)
                                                for k, v in vars(args).items()},
              "machine": {"os": platform.platform(), "torch": torch.__version__, "device": str(device)},
              "labels": list(LABELS)}
    if args.data == "synthetic":
        stores = synthetic_stores(args.stores, args.seed)
        record["data"] = {"source": "synthetic generator (ids >= 990000)", "stores": args.stores}
        record["labels"].append("synthetic data: not a result about real stores")
    else:
        stores = dunnhumby_stores(args, record)
    if args.encoder == "hash":
        encode = hash_encoder(config.d_text)
        record["labels"].append("hash stand-in name vectors")
    else:
        encode = minilm_encoder(args, record, closers)

    train_end, eval_end = args.train_end.toordinal(), args.eval_end.toordinal()
    blocks, scaler, cohort = build_blocks(stores, train_end, encode, config, device)
    record["cohort"] = {"stores": len(stores), "training_stores": len(cohort),
                        "examples": int(sum(b.n for b in blocks.values()))}
    model = build_model(config, seed=args.seed, scaler=scaler).to(device)
    started = time.perf_counter()
    glob, discarded, history = run_rounds(model, blocks, args.rounds, epochs=args.local_epochs,
                                          batch_size=args.batch_size, lr=args.lr, device=device,
                                          seed_of=lambda s, r: client_seed(s, args.seed, r),
                                          log=None if args.quiet else print)
    record["training"] = {"rounds": args.rounds, "discarded_rounds": discarded, "history": history,
                          "seconds": round(time.perf_counter() - started, 1)}
    record["metrics"] = evaluate(model, stores, scaler, train_end, eval_end, encode, args.arm)
    out = args.out_dir / ("%s_%s_s%d_%d" % (stamp, args.arm, args.seed, os.getpid()))
    out.mkdir(parents=True, exist_ok=True)
    torch.save({"architecture": ARM_LABELS[args.arm], "arm": args.arm, "config": asdict(config),
                "final_round_shared": {k: v.cpu() for k, v in glob.items()}}, out / "kiosk_weights.pt")
    record["weights"] = "kiosk_weights.pt"
    (out / "record.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    if not args.quiet:
        print(json.dumps({k: v.get("macro") for k, v in record["metrics"].items()}, indent=2))
        print("-> %s" % out)
    return out


if __name__ == "__main__":
    main()
