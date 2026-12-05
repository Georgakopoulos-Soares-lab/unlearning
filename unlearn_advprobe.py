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
        A, yy = X[l], y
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


def fisher_ratio(P: torch.Tensor, y: torch.Tensor, W: torch.Tensor) -> torch.Tensor:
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
    return (sep / var.clamp(min=1e-12)).clamp(min=0.0)                 # (L,) per-layer ratio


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
    hist = []
    t0 = time.time()

    for step in range(1, args.steps + 1):
        fb = rng.choice(len(fs), args.forget_batch_size, replace=False)
        yb = torch.tensor(fy[fb], device=dev)
        if yb.min() == yb.max():                                  # need both classes to form Sw
            continue
        P = pooled_layers(model, tok, [fs[i] for i in fb], layers, args.max_length, dev)

        L_f = split_half_fisher(P, fy[fb], args.ridge, rng).mean()

        rb = rng.choice(n_r, args.retain_batch_size, replace=False)
        Pr = pooled_layers(model, tok, [rs[i] for i in rb], layers, args.max_length, dev)
        L_r = pull_loss(Pr, Tr[:, rb, :].to(dev), scale_r)

        yrb = torch.tensor(ry[rb], device=dev)
        if yrb.min() != yrb.max():
            J_now = split_half_fisher(Pr, ry[rb], args.ridge, rng)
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
            print(f"[AP] step {step}/{args.steps}: fisher_forget={L_f.item():.4f} "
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
