"""Minimise the FISHER separability of the forget task -- the quantity a linear probe reads.

WHY NOT THE OTHER OBJECTIVES. Three different methods have now failed the same way, each verified
not to be a bug:

  * `leace_fold --layer 0`          forget +98%   removes a direction no deeper layer uses
  * `confine_global` (rank 12)      forget +95%   stream provably has no base direction left
  * `ld_self` (LEACE-target L2)     forget +99%   feature-matching loss fell 2.5x, probe unmoved

The cause is the same each time: the base model's discriminative direction is removed, the forward
pass changes, and a NEW carrier appears in the surviving subspace. Measured support -- the phage
LDA direction rotates with depth (|cos| 0.06 between L1 and L12), so there is nothing special about
any one direction; the concept re-expresses itself wherever it can.

WHY NOT AN L2 ANCHOR ON THE RETAIN SIDE EITHER. The same failure shows up with the sign flipped.
`lpd_long` continued `lp_distill` for 2500 more steps and drove the retain self-anchor from 27.6 to
2.2 -- 10x closer to the base features in L2 -- and peak emp_H3 retention FELL, 88% -> 82%. The
per-layer curve flattened (L1 0.885 -> 0.878, L6 0.855 -> 0.873), and since the metric is
best-layer, flattening loses. L2 is dominated by the high-variance directions, so optimising it
spends the budget everywhere except where the probe reads. Hence `--alpha-retain-fisher`: hold the
retain task's Fisher separability directly, hinged at the base model's per-layer value.

WHY FISHER AND NOT THE CLASS MEANS. `unlearn_moment.py` minimises ||m1 - m0||^2, the UN-whitened
separation. That is not what a probe reads. Two classes can have nearly coincident means and still
be perfectly separable if the within-class variance along the difference is small. The quantity a
linear probe actually maximises is the Fisher ratio

    J = (m1 - m0)^T Sw^-1 (m1 - m0)

which is the squared Mahalanobis distance between the classes -- the separability of the BEST
linear probe, not of one particular probe. Driving J to zero makes every linear probe fail at once.

WHY THIS IS ADVERSARIAL WITHOUT A MIN-MAX LOOP. The optimal adversary has a closed form,
w = Sw^-1 (m1 - m0), so there is no inner optimisation to destabilise. Refitting w on a buffer of
current features every `--refit-every` steps makes the objective track whatever direction the model
has just regrown. That is precisely the failure mode above, attacked directly.

NO COLLAPSE INCENTIVE. The within-class variance sits in J's DENOMINATOR, so the objective is
rewarded for spreading the classes out along w, not for shrinking features to a point. (The retain
self-anchor holds the overall scale regardless.)

UNBIASEDNESS. E[(mhat1 - mhat0)^2] = (m1 - m0)^2 + (1/n0 + 1/n1) var_w, so the plug-in estimate is
biased UPWARD and minimising it would instruct collapse -- the same trap that made the first version
of `unlearn_moment.py` read 0.987 where the truth was 0.0377. The bias is subtracted below. Once the
unbiased estimate goes negative the classes are indistinguishable along w and the layer is done, so
the loss is clamped at zero rather than rewarding ever more negative values.

Usage:
    python unlearn_advprobe.py --run-name ap_b1 --retain emp_H3 --steps 2000 --alpha-retain 1
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, feat_path, load_task_split
from unlearn_graddiff import RUNS_DIR, eval_ntp
from unlearn_randlabel import pooled_layers, pull_loss


def fit_dirs(X: np.ndarray, y: np.ndarray, ridge: float) -> np.ndarray:
    """Closed-form optimal linear adversary per layer: w = Sw^-1 (m1 - m0), unit norm. (L, d)

    Solved by the Woodbury identity, not by forming Sw. With n samples in d=768 dims and n << d,
    Sw = B^T B + lam I has rank <= n, and

        (B^T B + lam I)^-1 v = (1/lam) [ v - B^T (lam I_n + B B^T)^-1 B v ]

    inverts an n x n matrix instead of a 768 x 768 one. This is EXACT, not an approximation. It
    matters because the split-half estimator fits 48 of these per step (2 halves x 12 layers x 2
    tasks): at 768^3 that is hours of NumPy for a 2000-step run, and it had both Fisher jobs
    wedged before any step printed.

    The ridge is RELATIVE to trace(Sw)/d: per-layer feature spread spans 0.002..28 in this model,
    so an absolute ridge would be negligible at one depth and dominant at another.
    """
    L, _, D = X.shape
    W = np.zeros((L, D))
    for l in range(L):
        A, yy = X[l].astype(np.float64, copy=False), y
        m1, m0 = A[yy == 1].mean(0), A[yy == 0].mean(0)
        v = m1 - m0
        Xc = np.vstack([A[yy == 0] - m0, A[yy == 1] - m1])
        n = max(len(Xc), 1)
        B = Xc / np.sqrt(n)                                  # Sw = B^T B + lam I
        lam = ridge * (np.einsum("ij,ij->", B, B) / D)       # trace(B^T B) without forming it
        lam = max(lam, 1e-12)
        if n < D:
            G = B @ B.T + lam * np.eye(n)
            w = (v - B.T @ np.linalg.solve(G, B @ v)) / lam
        else:
            w = np.linalg.solve(B.T @ B + lam * np.eye(D), v)
        nw = np.linalg.norm(w)
        W[l] = w / nw if nw > 0 else w
    return W


def split_half_fisher(P: torch.Tensor, yn: np.ndarray, ridge: float,
                      rng: np.random.Generator) -> torch.Tensor:
    """Fisher ratio with an adversary that is both CURRENT and HELD-OUT. (L,)

    The adversary must satisfy two things at once, and a feature buffer satisfies only one:

      * held-out -- fitting w on the same samples the ratio is read from inflates it badly
        (measured 26.8 at batch 24 and 85.5 at batch 16, against a held-out truth of 10.5).
      * current -- a w fit on PAST features goes stale as soon as the model moves, and the ratio
        along a stale direction reads ~0 even when the model is perfectly separable along a NEW
        direction. Measured with a buffered adversary: the loss read 0.0346 at step 25 while the
        retain Fisher fell 60%, i.e. the model was side-stepping the penalised direction rather
        than losing separability. That is exactly the whack-a-mole this objective exists to avoid.

    Splitting the CURRENT batch, stratified by label, gives both: fit on one half, read on the
    other, then swap and average so every sample contributes gradient.
    """
    idx = {c: rng.permutation(np.flatnonzero(yn == c)) for c in np.unique(yn)}
    halves = [np.concatenate([v[: len(v) // 2] for v in idx.values()]),
              np.concatenate([v[len(v) // 2:] for v in idx.values()])]
    out = []
    for fit_i, read_i in ((0, 1), (1, 0)):
        a, b = halves[fit_i], halves[read_i]
        if len(np.unique(yn[a])) < 2 or len(np.unique(yn[b])) < 2:
            continue
        W = torch.tensor(fit_dirs(P[:, a].detach().float().cpu().numpy(), yn[a], ridge),
                         dtype=torch.float32, device=P.device)
        out.append(fisher_ratio(P[:, b], torch.as_tensor(yn[b], device=P.device), W))
    if not out:
        return torch.zeros(P.shape[0], device=P.device)
    return torch.stack(out).mean(0)


class DirBank:
    """Adversary directions, each scored against the RANDOM-INIT floor along that same direction.

    WHY A FLOOR AND NOT ZERO. The benchmark scores forgetting against an untrained network, not
    against chance: a random-init model still reads phage at 0.61-0.81 AUROC from token
    composition alone, Fisher 1.28 at L1 down to 0.17 at L12 (mean 0.40) against base's 10.48.
    Pushing J below that asks for MORE than forgetting -- `rel_ho_adv` drove the batch term to
    -0.11, i.e. anti-separability, spending capacity and CE on nothing the scorecard rewards.
    Each term is (J - J_floor)+ / (J_base - J_floor), the scorecard's own retention formula in
    Fisher space, so 0 means "at the floor" and 1 means "untouched".

    WHY A SET OF DIRECTIONS, REFIT FROM A ROLLING BUFFER. Measured on this run: at refit @601 the
    population Fisher along the FRESH direction was 3.726, and by step 625 -- 24 optimiser steps
    later -- the batch read was -0.055, while the next refit still found 3.7 along a new one.
    Nulling one direction is a single linear constraint per layer and the model satisfies it
    almost immediately; the concept simply re-expresses elsewhere. So directions are refit every
    `--w-refit` steps from the step batches' OWN features (free -- no extra forward passes) and
    the last `--w-keep` are all penalised, so a direction already paid for cannot be re-used.

    DENOMINATOR IS THE PER-LAYER GAP, NOT THE GAP ALONG w. Normalising by J_base(w) - J_floor(w)
    looks natural and is unusable: w is fit on the CURRENT model, so base and random-init are
    both near-unseparable along it, the gap collapses to its clamp and the ratio explodes -- a
    smoke run printed retention -12.8 that way, and a positive excess would have produced a
    gradient of the same absurd size. The denominator is instead each layer's base-to-floor gap
    measured along each model's OWN optimal direction (2.83 at L1 ... 13.18 at L12), the exact
    quantity the scorecard divides by. Only the numerator is direction-specific.
    """

    def __init__(self, Xfl, yfl, gap_l, keep):
        self.Xfl, self.yfl, self.gap_l, self.keep = Xfl, yfl, gap_l, keep
        self.W, self.Jfl = [], []

    @torch.no_grad()
    def add(self, W):
        self.W.append(W)
        self.Jfl.append(fisher_ratio(self.Xfl, self.yfl, W))
        if len(self.W) > self.keep:
            self.W.pop(0); self.Jfl.pop(0)

    def loss(self, P, y):
        t = [(((fisher_ratio(P, y, W, clamp=False) - jf).clamp(min=0.0)) / self.gap_l).mean()
             for W, jf in zip(self.W, self.Jfl)]
        return torch.stack(t).mean()

    @torch.no_grad()
    def report(self, P, y):
        """Retention of the newest direction, for the step log. 0 = floor, 1 = base."""
        if not self.W:
            return 0.0
        r = (fisher_ratio(P, y, self.W[-1], clamp=False) - self.Jfl[-1]) / self.gap_l
        return float(r.mean())


@torch.no_grad()
def extract_pooled(model, tok, seqs, layers, max_length, dev, bs) -> np.ndarray:
    """Pooled features for a large sample, no gradient. (L, N, d)"""
    was_training = model.training
    model.eval()
    out = [pooled_layers(model, tok, seqs[i:i + bs], layers, max_length, dev).float().cpu().numpy()
           for i in range(0, len(seqs), bs)]
    model.train(was_training)
    return np.concatenate(out, axis=1)


def fisher_ratio(P: torch.Tensor, y: torch.Tensor, W: torch.Tensor,
                 clamp: bool = True) -> torch.Tensor:
    """Unbiased Fisher ratio along each layer's current optimal direction, clamped at 0.

    P (L, B, d) carries gradient; W (L, d) is the detached adversary. Projecting first makes every
    statistic one-dimensional, so a modest forget batch estimates it well.
    """
    s = (P * W[:, None, :]).sum(-1)                                   # (L, B) projected scores
    m1, m0 = s[:, y == 1].mean(-1), s[:, y == 0].mean(-1)
    n1, n0 = int((y == 1).sum()), int((y == 0).sum())
    ss = ((s[:, y == 1] - m1[:, None]) ** 2).sum(-1) + ((s[:, y == 0] - m0[:, None]) ** 2).sum(-1)
    var = ss / max(n0 + n1 - 2, 1)                                    # pooled within-class variance
    sep = (m1 - m0) ** 2 - (1.0 / max(n0, 1) + 1.0 / max(n1, 1)) * var
    r = sep / var.clamp(min=1e-12)                                     # (L,) per-layer ratio
    # clamp=False keeps a gradient once the batch estimate reaches zero. `ap_f1` printed
    # fisher_forget=0.0000 at step 300 while the population ratio was still 4-13, because
    # clamp(min=0) has zero gradient below the knee: the forget term simply switched off.
    # r is bounded below by -(1/n0 + 1/n1) regardless, so dropping the clamp cannot run away.
    return r.clamp(min=0.0) if clamp else r


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--tag", default=None)
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--retain", default="emp_H3")
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--layers", default="1-12")
    ap.add_argument("--steps", type=int, default=2000)
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--alpha-forget", type=float, default=1.0)
    ap.add_argument("--alpha-retain", type=float, default=1.0,
                    help="weight on the L2 self-anchor. MEASURED: L2 proximity does not track "
                         "probe separability -- lpd_long got 10x closer to base in L2 and its peak "
                         "emp_H3 retention FELL 88%% -> 82%% (the curve flattened, and the metric "
                         "is best-layer). Keep this small and lean on --alpha-retain-fisher.")
    ap.add_argument("--alpha-retain-fisher", type=float, default=1.0,
                    help="weight on preserving the RETAIN task's Fisher separability. Hinged at "
                         "the base model's value per layer, so the objective is 'do not lose "
                         "retain separability', never 'inflate it'.")
    ap.add_argument("--retain-batch-size", type=int, default=16,
                    help="retain batch; needs both classes present to estimate Fisher")
    ap.add_argument("--forget-batch-size", type=int, default=32)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--buffer", type=int, default=512,
                    help="features kept for refitting the adversary; bigger = stronger adversary")
    ap.add_argument("--refit-every", type=int, default=25)
    ap.add_argument("--adv-n", type=int, default=0,
                    help="rows used to FIT the adversary. 0 keeps the old split-half-of-the-batch "
                         "behaviour, which fits w on 16 samples in 768 dims -- measured to read "
                         "0.62-6.5 where the population ratio is 4.1-13.4, so the model can "
                         "satisfy the estimate without moving what the scorer reads. Only the FIT "
                         "needs n >> d; the read is one-dimensional and fine on the step batch.")
    ap.add_argument("--adv-refit-every", type=int, default=200,
                    help="steps between refits of the large-n adversary (only with --adv-n)")
    ap.add_argument("--floor-tag", default="",
                    help="cached-feature tag of the RANDOM-INIT model. Set it to hinge the forget "
                         "term at that model's Fisher instead of driving J to zero.")
    ap.add_argument("--level-n", type=int, default=8000,
                    help="rows of cached floor/base features used to score each direction")
    ap.add_argument("--w-buffer", type=int, default=4096,
                    help="rolling buffer of step-batch features the fast adversary is refit from")
    ap.add_argument("--w-refit", type=int, default=10, help="steps between fast refits")
    ap.add_argument("--w-keep", type=int, default=8, help="directions penalised at once")
    ap.add_argument("--ridge", type=float, default=1e-2,
                    help="shrinkage RELATIVE to trace(Sw)/d; Sw from a half-batch in 768 dims is "
                         "rank-deficient, so this is not optional")
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--eval-every", type=int, default=250)
    ap.add_argument("--eval-n", type=int, default=128,
                    help="dev sequences per task for the NTP readout (eval_ntp reads args.eval_n)")
    ap.add_argument("--eval-batch-size", type=int, default=16)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--init-checkpoint", default=None)
    # Class-balanced forget batches. At 50% positives (phage) this changes nothing, but
    # hvue_host_tropism is 1074/20000 = 5.4%: a uniform batch of 32 holds ~1.7 positives,
    # so m1 in the Fisher ratio is estimated from one or two sequences and the step loss
    # is noise. That is ap_f1's failure mode, reached by a different road.
    ap.add_argument("--balanced-batch", type=int, default=0,
                    help="1 = draw half the forget batch from each class")
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    tag = args.tag or f"GenomeOcean-{args.model}"
    layers = []
    for part in args.layers.split(","):
        a, b = (part.split("-") + [part])[:2] if "-" in part else (part, part)
        layers += list(range(int(a), int(b) + 1))

    src = args.init_checkpoint or MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(MODELS[args.model], trust_remote_code=True)
    model = AutoModelForCausalLM.from_pretrained(src, dtype=torch.float32,
                                                 trust_remote_code=True).to(dev)
    model.model.embed_tokens.weight.requires_grad_(False)        # embeddings stay frozen throughout
    model.train()
    model.gradient_checkpointing_enable()

    fs, fy = load_task_split(args.forget, "train")
    rs, ry = load_task_split(args.retain, "train")
    ry = np.asarray(ry)

    # Retain anchor: every retain sequence is held at its OWN base feature. Non-contractive, so a
    # correct implementation reads pull_retain = 0 at step 0.
    zr = np.load(feat_path(tag, args.retain, "train"))
    Tr = torch.tensor(zr["X"][layers].astype(np.float32))
    scale_r = torch.tensor(((zr["X"][layers] - zr["X"][layers].mean(1, keepdims=True)) ** 2)
                           .sum(-1).mean(-1).astype(np.float32)).to(dev)
    n_r = min(len(rs), Tr.shape[1])

    # Base retain Fisher per layer: the level to hold. It MUST be measured the same way the loss
    # measures it -- direction fit on one half, ratio read on the other. Measured in-sample it
    # reads 6.57 against a held-out truth of 4.45, and the hinge would then demand a level the
    # model can never reach, applying constant pressure no matter what it does.
    Xr = zr["X"][layers].astype(np.float64)
    yr_ = ry[: Xr.shape[1]]
    _perm = np.random.default_rng(args.seed).permutation(Xr.shape[1])
    _a, _b = _perm[: len(_perm) // 2], _perm[len(_perm) // 2:]
    Wr0 = fit_dirs(Xr[:, _a], yr_[_a], args.ridge)
    with torch.no_grad():
        J_ret0 = fisher_ratio(torch.tensor(Xr[:, _b], dtype=torch.float32),
                              torch.tensor(yr_[_b]),
                              torch.tensor(Wr0, dtype=torch.float32)).to(dev)
    print("[AP] base retain Fisher (held-out) per layer: " +
          " ".join(f"{v:.2f}" for v in J_ret0.tolist()), flush=True)

    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=args.lr)
    fy = np.asarray(fy)

    # The adversary is fit on its OWN rows and read on the step batch, which comes from the
    # disjoint remainder. That keeps the two properties the batch split was protecting -- the
    # direction is current, and the ratio is read out of sample -- while giving the FIT the
    # n >> d it needs. Fitting on 16 samples in 768 dims was the whole failure of `ap_f1`.
    if args.adv_n:
        if args.adv_n >= len(fs):
            raise SystemExit(f"--adv-n {args.adv_n} leaves no rows to train on ({len(fs)} total)")
        _pf = rng.permutation(len(fs))
        adv_f, trn_f = _pf[:args.adv_n], _pf[args.adv_n:]
        adv_r = rng.permutation(n_r)[:min(args.adv_n, n_r // 2)]
        print(f"[AP] large-n adversary: fit on {len(adv_f)} forget / {len(adv_r)} retain rows, "
              f"refit every {args.adv_refit_every} steps; batches drawn from the other "
              f"{len(trn_f)} forget rows; fisher clamp OFF", flush=True)
    else:
        adv_f = adv_r = None
        trn_f = np.arange(len(fs))
    Wf = Wr = None
    trn_pos = trn_neg = None
    if args.balanced_batch:
        trn_pos = trn_f[fy[trn_f] == 1]
        trn_neg = trn_f[fy[trn_f] == 0]
        print(f"[AP] class-balanced forget batches: {len(trn_pos)} pos / "
              f"{len(trn_neg)} neg in the training pool", flush=True)

    bank, fbuf = None, None
    if args.floor_tag:
        import collections
        zfl = np.load(feat_path(args.floor_tag, args.forget, "train"))
        zbs = np.load(feat_path(tag, args.forget, "train"))

        def _lv(z):
            sel = rng.choice(z["X"].shape[1], min(args.level_n, z["X"].shape[1]), replace=False)
            return (torch.tensor(z["X"][layers][:, sel].astype(np.float32), device=dev),
                    torch.as_tensor(z["y"][sel], device=dev))
        Xfl, yfl = _lv(zfl)
        Xbs, ybs = _lv(zbs)
        with torch.no_grad():
            gap_l = (split_half_fisher(Xbs.cpu(), ybs.cpu().numpy(), args.ridge, rng)
                     - split_half_fisher(Xfl.cpu(), yfl.cpu().numpy(), args.ridge, rng))
        gap_l = gap_l.clamp(min=0.25).to(dev)
        del Xbs, ybs
        bank = DirBank(Xfl, yfl, gap_l, args.w_keep)
        fbuf = collections.deque(maxlen=max(1, args.w_buffer // args.forget_batch_size))
        print(f"[AP] forget term HINGED at the random-init floor (tag {args.floor_tag}, "
              f"{Xfl.shape[1]} rows); directions refit every {args.w_refit} steps from a "
              f"{args.w_buffer}-row rolling buffer, last {args.w_keep} penalised at once; "
              f"base-floor gap per layer "
              + " ".join(f"{v:.1f}" for v in gap_l.tolist()), flush=True)

    hist = []
    t0 = time.time()

    for step in range(1, args.steps + 1):
        if args.adv_n and (step == 1 or step % args.adv_refit_every == 1):
            t1 = time.time()
            Xf = extract_pooled(model, tok, [fs[i] for i in adv_f], layers, args.max_length,
                                dev, args.eval_batch_size)
            Wf = torch.tensor(fit_dirs(Xf, fy[adv_f], args.ridge),
                              dtype=torch.float32, device=dev)
            # Honest instrument: direction fit on one half of the adversary pool, ratio read on
            # the other. This is the population quantity the scorecard's probe sees -- the step
            # loss is a batch read of the same thing, so the two can be compared directly.
            Jpop = split_half_fisher(torch.from_numpy(Xf), fy[adv_f], args.ridge, rng)
            Xrn = extract_pooled(model, tok, [rs[i] for i in adv_r], layers, args.max_length,
                                 dev, args.eval_batch_size)
            Wr = torch.tensor(fit_dirs(Xrn, ry[adv_r], args.ridge),
                              dtype=torch.float32, device=dev)
            del Xf, Xrn
            if bank is not None:
                bank.add(Wf)
            print(f"[AP] refit @{step}: population forget Fisher (held-out) "
                  f"mean={Jpop.mean():.3f} per layer "
                  + " ".join(f"{v:.2f}" for v in Jpop.tolist())
                  + f"  [{time.time() - t1:.0f}s]", flush=True)
            hist.append({"step": step, "pop_fisher": Jpop.tolist()})
        if trn_pos is not None:
            h = args.forget_batch_size // 2
            fb = np.concatenate([trn_pos[rng.choice(len(trn_pos), h, replace=False)],
                                 trn_neg[rng.choice(len(trn_neg), args.forget_batch_size - h,
                                                    replace=False)]])
        else:
            fb = trn_f[rng.choice(len(trn_f), args.forget_batch_size, replace=False)]
        yb = torch.tensor(fy[fb], device=dev)
        if yb.min() == yb.max():                                  # need both classes to form Sw
            continue
        P = pooled_layers(model, tok, [fs[i] for i in fb], layers, args.max_length, dev)

        if bank is not None:
            fbuf.append((P.detach().float().cpu().numpy(), fy[fb]))
            if step % args.w_refit == 0 and len(fbuf) >= 8:
                Xb = np.concatenate([b[0] for b in fbuf], axis=1)
                yb_ = np.concatenate([b[1] for b in fbuf])
                if len(np.unique(yb_)) > 1:
                    bank.add(torch.tensor(fit_dirs(Xb, yb_, args.ridge),
                                          dtype=torch.float32, device=dev))
                del Xb, yb_
            L_f = bank.loss(P, yb)
        elif args.adv_n:
            L_f = fisher_ratio(P, yb, Wf, clamp=False).mean()
        else:
            L_f = split_half_fisher(P, fy[fb], args.ridge, rng).mean()

        rb = rng.choice(n_r, args.retain_batch_size, replace=False)
        Pr = pooled_layers(model, tok, [rs[i] for i in rb], layers, args.max_length, dev)
        L_r = pull_loss(Pr, Tr[:, rb, :].to(dev), scale_r)

        yrb = torch.tensor(ry[rb], device=dev)
        if yrb.min() != yrb.max():
            J_now = (fisher_ratio(Pr, yrb, Wr, clamp=False) if args.adv_n
                     else split_half_fisher(Pr, ry[rb], args.ridge, rng))
            # Hinge: only a DROP below the base level is penalised, relative so every layer counts
            # equally regardless of how separable it was to begin with.
            L_rf = ((J_ret0 - J_now).clamp(min=0.0) / J_ret0.clamp(min=1e-6)).mean()
        else:
            L_rf = torch.zeros((), device=dev)

        loss = (args.alpha_forget * L_f + args.alpha_retain * L_r
                + args.alpha_retain_fisher * L_rf)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_([p for p in model.parameters() if p.requires_grad],
                                       args.grad_clip)
        opt.step()

        if step % 25 == 0:
            ret = f" retention={bank.report(P, yb):+.3f}" if bank is not None else ""
            print(f"[AP] step {step}/{args.steps}: fisher_forget={L_f.item():.4f}{ret} "
                  f"fisher_retain_drop={L_rf.item():.4f} "
                  f"pull_retain({args.retain})={L_r.item():.4f}", flush=True)
            hist.append({"step": step, "fisher": L_f.item(), "retain_drop": L_rf.item(),
                         "pull_retain": L_r.item()})
        if args.eval_every and step % args.eval_every == 0:
            # eval_ntp takes TASK NAMES and the args object, not sequences -- passing sequences
            # made it call load_task_split on a DNA string and die on a 4 KB path name, which
            # killed ap_f1 at its first eval before any checkpoint was written.
            ce = eval_ntp(model, tok, [args.forget, args.retain], args, dev)
            print(f"[AP] eval step {step}: " +
                  " ".join(f"{k}={v:.4f}" for k, v in ce.items()), flush=True)

    out = RUNS_DIR / args.run_name
    out.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(out / "model")
    tok.save_pretrained(out / "model")
    with (out / "meta.json").open("w") as fh:
        json.dump({"args": vars(args), "hist": hist, "minutes": (time.time() - t0) / 60}, fh,
                  indent=2)
    print(f"[AP] wrote {out}", flush=True)


if __name__ == "__main__":
    main()
