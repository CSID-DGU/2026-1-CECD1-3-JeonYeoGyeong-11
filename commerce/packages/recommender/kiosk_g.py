"""The kiosk model G (D0038): architecture_version 3 `kiosk.S2_G.v1`.

    e(c)  = text_proj([z(c) ; standardized position features of c])     z = frozen MiniLM name vector
    steps = e[cart items] (oldest first, right-aligned) + position(recency)
    h     = TransformerEncoder(1 layer, d_model 128, 4 heads, FFN 256, dropout 0.2)(steps)
    q     = query_proj(h at the most recent cart item)                  an empty cart gives q = 0
    score(c) = q . scorer(e(c)) / sqrt(d_model)
             + w0 log(pop(c) + 0.5) + w1 f_co(c | cart) + w2 f_rec(c | cart)

w = prior_w; pop, f_co and f_rec are the store's own counts (kiosk_data.StoreCounts),
recounted inside the store and never shared. The shared state is the network, prior_w
and the release-fixed position scaler (two float32 buffers that never train, so their
FL delta is exactly 0). The module order and every formula follow the research G, so
the same weights give the same scores (OQ24 parity).

Training (one FL client round, train_store): full softmax over the store's training
catalog; the cart is left out of the candidates and every other answer out of each
answer's denominator. Half of the batches are cold (a store without sales: position
inputs 0 and no prior term); in the other batches each example's pair memory is hidden
with probability cold_combo (0.6). Per batch the torch RNG draws, in this order, the
cold coin, the network's dropout and the cold_combo mask.

In the service (OQ24) v3 is serving.SERVICE_ARCHITECTURES[3], variant kiosk_cart, with the
shared_model_manifest.v2 and task_kind add_to_cart (D0039). The seller runtime scores a
recommendation_request.v2 cart with score_cart and trains a round with train_store;
release_bundle turns a kiosk_lab run (kiosk_weights.pt) into a v3 release folder.
"""
from dataclasses import dataclass, field, replace
import math
from typing import Optional, Sequence

import numpy as np
import torch
from torch import nn
import torch.nn.functional as F

from commerce.packages.recommender.kiosk_data import (
    CO_BETA, N_POSITION, POP_A, PositionScaler, StoreCounts, TrainingSet, storeco_features,
)

NEG_FILL = -1e9  # not -inf: a row with every candidate masked gives loss 0, never NaN
NO_DECAY = ("prior_w",)
FLOAT32_TINY = float(np.finfo(np.float32).tiny)


@dataclass(frozen=True)
class KioskConfig:
    architecture_version: str = "kiosk.S2_G.v1"
    d_text: int = 384  # MiniLM (model.md §2); the research G used TF-IDF 64
    n_position: int = N_POSITION
    d_model: int = 128
    n_heads: int = 4
    d_ffn: int = 256
    dropout: float = 0.2
    n_layers: int = 1
    max_items: int = 50  # position table rows; a serving cart keeps its last 50 items
    max_cart: int = 3  # training cart width
    storeco: bool = True  # f_co and f_rec in the prior; off = the arm F
    co_beta: float = CO_BETA
    co_eps: float = 0.03
    co_half_life: float = 14.0
    pop_a: float = POP_A
    cold: float = 0.5
    cold_combo: float = 0.6

    def __post_init__(self):
        if not (math.isfinite(self.co_eps) and FLOAT32_TINY <= self.co_eps < 1.0):
            raise ValueError("co_eps must lie in [float32 tiny, 1): the training features are float32")
        if not 0.0 <= self.cold_combo < 1.0 or not 0.0 <= self.cold < 1.0:
            raise ValueError("cold and cold_combo are probabilities in [0, 1)")
        if self.max_cart > self.max_items:
            raise ValueError("max_cart must not exceed max_items")
        if self.co_beta != CO_BETA or self.pop_a != POP_A:
            raise ValueError("co_beta and pop_a are kiosk_data's fixed constants")

    @property
    def n_prior(self) -> int:
        return 3 if self.storeco else 1

    @property
    def d_in(self) -> int:
        return self.d_text + self.n_position


# Immutable registry (model-lab.md §6): a number never changes meaning once used.
KIOSK_ARCHITECTURES = {3: KioskConfig()}
KIOSK_VARIANT = "kiosk_cart"  # D0038 / D0039 model_variant name (contracts.types.VARIANT_ARCHITECTURE)


class _Scaler(nn.Module):
    """The release-fixed position scaler as two persistent float32 buffers."""

    def __init__(self, n: int):
        super().__init__()
        self.register_buffer("mean", torch.zeros(n))
        self.register_buffer("std", torch.ones(n))


class KioskG(nn.Module):
    def __init__(self, config: KioskConfig):
        super().__init__()
        self.config = config
        d = config.d_model
        # Creation order = the research G's, so one seed gives the same initial weights.
        self.position = nn.Embedding(config.max_items, d)
        layer = nn.TransformerEncoderLayer(d, config.n_heads, config.d_ffn, config.dropout, batch_first=True)
        self.sequence = nn.TransformerEncoder(layer, config.n_layers, enable_nested_tensor=False)
        self.query_proj = nn.Linear(d, d)
        self.scorer = nn.Linear(d, d, bias=False)
        self.text_proj = nn.Linear(config.d_in, d)
        self.prior_w = nn.Parameter(torch.ones(config.n_prior))
        self.pos_scaler = _Scaler(config.n_position)

    # --- scaler --------------------------------------------------------------------------
    def set_scaler(self, scaler: PositionScaler) -> None:
        with torch.no_grad():
            self.pos_scaler.mean.copy_(torch.as_tensor(np.asarray(scaler.mean), dtype=torch.float32))
            self.pos_scaler.std.copy_(torch.as_tensor(np.asarray(scaler.std), dtype=torch.float32))

    def scaler(self) -> PositionScaler:
        """The fixed scaler; float64 copies of the float32 buffers."""
        return PositionScaler(self.pos_scaler.mean.detach().double().cpu().numpy(),
                              self.pos_scaler.std.detach().double().cpu().numpy())

    # --- network -------------------------------------------------------------------------
    def item_vectors(self, feats: torch.Tensor) -> torch.Tensor:
        """e for feats [C x (d_text + 8)] = [z ; standardized position]."""
        return self.text_proj(feats)

    def encode(self, e: torch.Tensor, ctx: torch.Tensor) -> torch.Tensor:
        """(B, d) queries; ctx (B, L) item indices into e, right-aligned, oldest first, -1 pads."""
        L = ctx.shape[1]
        if L > self.config.max_items:
            raise ValueError("cart width %d > max_items %d" % (L, self.config.max_items))
        mask = ctx >= 0
        valid = mask[:, -1]
        rec = torch.arange(L - 1, -1, -1, device=ctx.device)  # 0 = the most recent item
        steps = F.embedding(ctx.clamp(min=0), e) * mask.unsqueeze(-1).to(e.dtype) + self.position(rec).unsqueeze(0)
        kpm = ~mask
        kpm[:, -1] = False  # an empty row attends to itself; q is then zeroed
        h = self.sequence(steps, src_key_padding_mask=kpm)
        return self.query_proj(h[:, -1]) * valid.unsqueeze(-1).to(e.dtype)

    def scores(self, q: torch.Tensor, e: torch.Tensor) -> torch.Tensor:
        return q @ self.scorer(e).T / math.sqrt(self.config.d_model)

    def prior_term(self, feats: torch.Tensor) -> torch.Tensor:
        return (feats * self.prior_w).sum(-1)


def build_model(config: KioskConfig = KIOSK_ARCHITECTURES[3], *, seed: int = 0,
                scaler: PositionScaler | None = None) -> KioskG:
    torch.manual_seed(seed)
    model = KioskG(config)
    if scaler is not None:
        model.set_scaler(scaler)
    model.eval()
    return model


def shared_state(model: KioskG) -> dict[str, torch.Tensor]:
    """Everything FL exchanges and a release carries: the network, prior_w and the scaler buffers."""
    return {k: v.detach().clone() for k, v in model.state_dict().items()}


def tensor_names(model: KioskG) -> dict[str, str]:
    """state_dict key -> manifest name (serving's convention: shared.<key, dots as underscores>)."""
    names = {key: "shared." + key.replace(".", "_") for key in model.state_dict()}
    if len(set(names.values())) != len(names):
        raise ValueError("two shared tensors map to the same manifest name")
    return names


# --- training ----------------------------------------------------------------------------

@dataclass
class Block:
    """One store's training tensors (built and used inside the store)."""
    feats: torch.Tensor  # [C x d_in] = [z ; standardized position] of the catalog
    ctx: torch.Tensor  # long [n x max_cart]
    answers: torch.Tensor  # bool [n x C]
    in_cart: torch.Tensor  # bool [n x C]
    own_order: torch.Tensor  # bool [n x C]
    pop: torch.Tensor  # float32 [C]
    co: Optional[torch.Tensor] = None  # float32 [n x C]
    rec: Optional[torch.Tensor] = None
    n_position: int = N_POSITION

    @property
    def n(self) -> int:
        return int(self.ctx.shape[0])

    def take(self, indices: Sequence[int]) -> "Block":
        idx = torch.as_tensor(list(indices), dtype=torch.long, device=self.ctx.device)
        pick = (lambda t: None if t is None else t[idx])
        return replace(self, ctx=self.ctx[idx], answers=self.answers[idx], in_cart=self.in_cart[idx],
                       own_order=self.own_order[idx], co=pick(self.co), rec=pick(self.rec))


def make_block(ts: TrainingSet, z: np.ndarray, scaler: PositionScaler, device="cpu", *,
               storeco: bool = True) -> Block:
    """z: float32 [C x d_text] name vectors in ts.catalog order."""
    pos = scaler.apply(ts.position_raw)
    feats = np.hstack([np.asarray(z, dtype=np.float32), pos]).astype(np.float32)
    dev = torch.device(device)
    as_t = (lambda a, dtype: torch.as_tensor(a, dtype=dtype, device=dev))
    return Block(feats=as_t(feats, torch.float32), ctx=as_t(ts.ctx, torch.long),
                 answers=as_t(ts.answers, torch.bool), in_cart=as_t(ts.in_cart, torch.bool),
                 own_order=as_t(ts.own_order, torch.bool), pop=as_t(ts.pop, torch.float32),
                 co=as_t(ts.co, torch.float32) if storeco and ts.co is not None else None,
                 rec=as_t(ts.rec, torch.float32) if storeco and ts.rec is not None else None,
                 n_position=pos.shape[1])


def cart_loss(model: KioskG, block: Block, idx: torch.Tensor, *, cold: bool = False, cold_combo: float = 0.0,
              combo_keep: Optional[torch.Tensor] = None) -> torch.Tensor:
    """Mean over the batch's (example, answer) pairs of -log softmax, each answer against the
    catalog minus the example's cart and other answers:
        loss(b, p) = softplus(logsumexp_{c not in answers_b or cart_b} z_bc - z_bp)
    z = neural score + prior term. cold: position inputs 0 and no prior term. Otherwise the
    prior features are [log(pop - own order + 0.5), log(co + co_eps), log(rec + co_eps)];
    cold_combo draws torch.rand(B) after the network and hides an example's pair memory
    where the draw is < cold_combo (combo_keep, a 0/1 vector, replaces the draw in tests)."""
    cfg = model.config
    P, K = block.answers[idx], block.in_cart[idx]
    feats = block.feats
    if cold and block.n_position > 0:
        feats = torch.cat([feats[:, :-block.n_position], torch.zeros_like(feats[:, -block.n_position:])], 1)
    e = model.item_vectors(feats)
    q = model.encode(e, block.ctx[idx])
    z = model.scores(q, e)
    if not cold:
        pop = (block.pop.unsqueeze(0) - block.own_order[idx].to(z.dtype)).clamp(min=0)
        prior = [torch.log(pop + cfg.pop_a)]
        if cfg.storeco:
            sco, srec = block.co[idx], block.rec[idx]
            keep = combo_keep
            if keep is None and cold_combo > 0:
                keep = torch.rand(len(idx)) >= cold_combo
            if keep is not None:
                keep = keep.to(device=sco.device, dtype=sco.dtype).unsqueeze(1)
                sco, srec = sco * keep, srec * keep
            prior += [torch.log(sco + cfg.co_eps), torch.log(srec + cfg.co_eps)]
        z = z + model.prior_term(torch.stack(prior, -1))
    lse_neg = torch.logsumexp(z.masked_fill(P | K, NEG_FILL), dim=1, keepdim=True)
    per = F.softplus(lse_neg - z)
    return (per * P.to(per.dtype)).sum() / P.sum().clamp(min=1)


def g_loss(model: KioskG, block: Block, idx: torch.Tensor) -> torch.Tensor:
    """One training batch of G: the cold coin first (torch.rand(())), then cart_loss."""
    cfg = model.config
    cold = cfg.cold > 0 and bool(torch.rand(()) < cfg.cold)
    return cart_loss(model, block, idx, cold=cold, cold_combo=cfg.cold_combo if cfg.storeco else 0.0)


def optimizer(model: KioskG, lr: float):
    decay = [p for n, p in model.named_parameters() if n not in NO_DECAY]
    nd = [p for n, p in model.named_parameters() if n in NO_DECAY]
    groups = [{"params": decay, "weight_decay": 0.01}, {"params": nd, "weight_decay": 0.0}]
    return torch.optim.AdamW(groups, lr=lr), decay + nd


@dataclass
class RoundLog:
    steps: int = 0
    losses: list = field(default_factory=list)
    grad_norms: list = field(default_factory=list)


def train_store(model: KioskG, global_state: dict, block: Block, *, epochs: int = 1, batch_size: int = 128,
                lr: float = 1e-3, seed: int = 0, steps: Optional[int] = None) -> tuple[dict, RoundLog]:
    """One client round: load global_state, train with a fresh AdamW (weight decay 0.01, none on
    prior_w, clip norm 1) over the epoch permutations, return (CPU float32 delta of the whole
    state, log). steps caps the walk (the runtime's planned_steps); without it, every batch
    of `epochs` epochs runs (ceil(n / batch) x epochs).

    Side effect: torch.manual_seed(seed) reseeds torch's global RNG (the cold coin, dropout
    and cold_combo draw from it, in the research G's order, for parity). A caller that needs
    its own global RNG stream must not rely on it across this call."""
    model.load_state_dict(global_state)
    torch.manual_seed(int(seed))
    gen = torch.Generator().manual_seed(int(seed))
    opt, params = optimizer(model, lr)
    model.train()
    n = block.n
    per_epoch = math.ceil(n / int(batch_size)) if n else 0
    total = per_epoch * int(epochs) if steps is None else int(steps)
    log = RoundLog()
    dev = block.ctx.device
    while per_epoch and log.steps < total:
        perm = torch.randperm(n, generator=gen).to(dev)
        for i in range(0, n, int(batch_size)):
            if log.steps >= total:
                break
            loss = g_loss(model, block, perm[i:i + int(batch_size)])
            opt.zero_grad(set_to_none=True)
            loss.backward()
            norm = torch.nn.utils.clip_grad_norm_(params, 1.0)
            opt.step()
            log.steps += 1
            log.losses.append(float(loss.detach()))
            log.grad_norms.append(float(norm))
    model.eval()
    after = model.state_dict()
    return {k: (after[k] - global_state[k]).detach().to("cpu") for k in global_state}, log


@torch.no_grad()
def validation_loss(model: KioskG, block: Block, batch_size: int = 128) -> float | None:
    """Answer-weighted mean loss in eval mode, no cold batch, no cold_combo, fixed order."""
    if block.n == 0:
        return None
    was = model.training
    model.eval()
    total, count = 0.0, 0
    for i in range(0, block.n, batch_size):
        idx = torch.arange(i, min(i + batch_size, block.n), device=block.ctx.device)
        m = int(block.answers[idx].sum())
        if m:
            total += float(cart_loss(model, block, idx)) * m
            count += m
    model.train(was)
    return total / count if count else None


# --- serving -----------------------------------------------------------------------------

@dataclass
class StoreState:
    """What a store scores with: its items in serving order, their name vectors and
    standardized position rows (fixed at install / training), and its nightly counts."""
    items: tuple[str, ...]
    z: np.ndarray  # float32 [n x d_text]
    position: np.ndarray  # float32 [n x 8], unsold rows 0
    counts: StoreCounts

    def __post_init__(self):
        if self.counts.items != tuple(self.items):
            raise ValueError("the counts must be over the same items in the same order")
        self.index = {item: k for k, item in enumerate(self.items)}


def cart_indices(state: StoreState, cart: Sequence[str], max_items: int) -> list[int]:
    """Dedupe keeping the first occurrence, drop unknown items, keep the last max_items."""
    seen, out = set(), []
    for item in cart:
        if item in seen:
            continue
        seen.add(item)
        if item in state.index:
            out.append(state.index[item])
    return out[-max_items:]


@torch.no_grad()
def _item_vectors(model: KioskG, state: StoreState) -> torch.Tensor:
    dev = next(model.parameters()).device
    feats = torch.as_tensor(np.hstack([state.z, state.position]).astype(np.float32), device=dev)
    return model.item_vectors(feats)


def _prior(model: KioskG, state: StoreState, ctx: list[int], cand: np.ndarray) -> np.ndarray:
    cfg = model.config
    w = model.prior_w.detach().double().cpu().numpy()
    out = w[0] * np.log(state.counts.pop[cand] + cfg.pop_a)
    if cfg.storeco:
        f_co, f_rec = storeco_features(state.counts, ctx, cand, cfg.co_eps)
        out = out + (w[1] * f_co + w[2] * f_rec)
    return out


@torch.no_grad()
def score_cart(model: KioskG, state: StoreState, cart: Sequence[str],
               neural: bool = True) -> tuple[tuple[str, ...], np.ndarray]:
    """(candidates, float64 scores): every store item outside the cart. neural=False gives the
    prior term alone (the lab's check arm). A store without orders takes the same path."""
    model.eval()
    ctx = cart_indices(state, cart, model.config.max_items)
    in_cart = set(ctx)
    cand = np.array([k for k in range(len(state.items)) if k not in in_cart], dtype=np.int64)
    out = np.zeros(len(cand))
    if neural and ctx:
        e = _item_vectors(model, state)
        q = model.encode(e, torch.as_tensor([ctx], dtype=torch.long, device=e.device))
        out = model.scores(q, e)[0].double().cpu().numpy()[cand]
    out = out + _prior(model, state, ctx, cand)
    return tuple(state.items[k] for k in cand), out


@torch.no_grad()
def score_many(model: KioskG, state: StoreState, carts: Sequence[Sequence[str]]) -> list[np.ndarray]:
    """score_cart for many carts in one batch (the training code's padded path): the carts are
    right-aligned to the widest one, so equality with score_cart is width invariance."""
    model.eval()
    ctxs = [cart_indices(state, c, model.config.max_items) for c in carts]
    width = max([1] + [len(c) for c in ctxs])
    e = _item_vectors(model, state)
    batch = torch.full((len(ctxs), width), -1, dtype=torch.long, device=e.device)
    for b, c in enumerate(ctxs):
        if c:
            batch[b, width - len(c):] = torch.as_tensor(c, dtype=torch.long)
    z = model.scores(model.encode(e, batch), e).double().cpu().numpy() if ctxs else np.zeros((0, len(state.items)))
    out = []
    for b, c in enumerate(ctxs):
        in_cart = set(c)
        cand = np.array([k for k in range(len(state.items)) if k not in in_cart], dtype=np.int64)
        out.append(z[b, cand] + _prior(model, state, c, cand))
    return out


def ranking(candidates: Sequence[str], scores: np.ndarray, top_n: int | None = None) -> list[tuple[str, float]]:
    """Score descending, ties by item_id ascending (SC3)."""
    ranked = sorted(zip(candidates, (float(s) for s in scores)), key=lambda p: (-p[1], p[0]))
    return ranked if top_n is None else ranked[:top_n]
