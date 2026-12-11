"""Ground-truth collateral of the ACTUAL LEACE eraser, plus a corrected geometry metric.

WHY. task_subspace.py measured forget/retain overlap under one POOLED whitener. The eraser that
common.fit_leace builds -- and that gets folded into the network -- whitens with the FORGET task's
own covariance, so the pooled metric is a proxy for the wrong object. It also measured only the
DIRECTION of the erased subspace, never how far the eraser moves retain data, and it had no noise
ceiling. This script replaces the proxy with the real thing, on cached base-model features, per
layer:

(1) PROBE DROP UNDER THE REAL ERASER. For every (forget f, target t, layer) the eraser
    fit_leace(f) is applied to t's train/dev/test features and t is re-probed:
      refit   new linear probe on erased features (what a retrained reader could still recover)
      frozen  the ORIGINAL probe applied to erased test features (what a reader that is not
              retrained -- i.e. the downstream network -- actually sees)
    Two controls on the same eraser family:
      null    LEACE fit on PERMUTED forget labels: same Sxx_f, rank 1, oblique, arbitrary direction
      orth    ORTHOGONAL projector onto span(Sxz_f). It still satisfies A Sxz_f = 0, so it still
              guarantees linear erasure of f; it just is not Mahalanobis-minimal. This tests, in
              feature space, the follow-up WEIGHT_ALIGNMENT.md proposed.
    The forget tasks are included as targets, so f->f rows are the efficacy sanity check.

(2) DISPLACEMENT. disp = E_t ||x' - x||^2 / E_t ||x - mu_t||^2 on target test features, total and
    with the constant mean offset removed (disp_var). The LEACE eraser is x -> x - P(x - mu_f) with
    P = Sxx_f^{1/2} u u^T Sxx_f^{-1/2}; how much it moves t depends on t's variance along the
    forget regression direction, which a direction-only metric cannot see.

(3) CORRECTED GEOMETRY. The LEACE eraser's kernel in raw space is span(Sxz_f). For a refit
    least-squares reader of t, the explained variance lost is exactly
        r2_loss_pred = || P_{W_t Sxz_f} W_t Sxz_t ||_F^2 / || W_t Sxz_t ||_F^2,   W_t = Sxx_t^{-1/2}
    i.e. both cross-covariances whitened by the TARGET's covariance. Reported with
      - a 20-rep forget-label permutation null, for pretrained AND random-init arms alike, so both
        are read as excess over their own chance level;
      - a split-half noise ceiling: cos^2 between the forget (and target) directions estimated on two
        disjoint halves, converted to a full-sample reliability rel = 1/(1+s) with
        s = (1/c_half - 1)/2, and a disattenuated overlap (r2_loss_pred - null)/(rel_f rel_t).

Usage:
    python eraser_collateral.py --models 100M 500M
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd
import torch

from common import (L2_GRID, RESULTS_DIR, RETAIN_TASKS, _fit_logreg, feat_path, fit_leace,
                    metrics, model_tag, record_provenance, stratified_subsample)
from task_subspace import whitener

DEV = torch.device("cuda" if torch.cuda.is_available() else "cpu")
F64 = torch.float64


# ---------------------------------------------------------------------------------------------
# probes that keep the model, so the frozen-head evaluation is possible
# ---------------------------------------------------------------------------------------------

def fit_probe(Xtr, ytr, Xdv, ydv, k, max_iter):
    mu, sd = Xtr.mean(0), Xtr.std(0).clamp(min=1e-6)
    A, B = (Xtr - mu) / sd, (Xdv - mu) / sd
    yt = torch.as_tensor(ytr, dtype=torch.long, device=DEV)
    best = None
    for l2 in L2_GRID:
        m = _fit_logreg(A, yt, k, l2, max_iter)
        with torch.no_grad():
            f1 = metrics(ydv, torch.softmax(m(B), 1).cpu().numpy())["macro_f1"]
        if best is None or f1 > best[0]:
            best = (f1, m, l2)
    return best[1], mu, sd, best[2]


@torch.no_grad()
def evaluate(probe, X, y):
    m, mu, sd = probe[:3]
    return metrics(y, torch.softmax(m((X - mu) / sd), 1).cpu().numpy())


# ---------------------------------------------------------------------------------------------
# linear algebra
# ---------------------------------------------------------------------------------------------

def sxz(Xc, y, k):
    Z = torch.nn.functional.one_hot(y, k).to(Xc.dtype)
    return Xc.T @ (Z - Z.mean(0)) / (Xc.shape[0] - 1)


def orth(M):
    U, S, _ = torch.linalg.svd(M, full_matrices=False)
    r = max(int((S > 1e-8 * S.max()).sum().item()), 1)
    return U[:, :r]


def frac_captured(Uf, M):
    """Fraction of ||M||_F^2 lying in span(Uf)."""
    return float(((Uf.T @ M) ** 2).sum() / (M ** 2).sum())


def subspace_cos2(U1, U2):
    return float(((U1.T @ U2) ** 2).sum() / min(U1.shape[1], U2.shape[1]))


def reliability(c_half):
    """Full-sample cos^2(estimate, truth) from the split-half cos^2 (noise energy halves with 2n)."""
    c = min(max(c_half, 1e-6), 1.0)
    s = (1.0 / c - 1.0) / 2.0
    return 1.0 / (1.0 + s)


def halves(y, seed):
    rng = np.random.default_rng(seed)
    a = np.zeros(len(y), bool)
    for c in np.unique(y):
        idx = rng.permutation(np.flatnonzero(y == c))
        a[idx[: len(idx) // 2]] = True
    return a


def load(tag, task, split, n=None, seed=0):
    d = np.load(feat_path(tag, task, split))
    X, y = d["X"], d["y"]
    if n is not None and n < len(y):
        idx = stratified_subsample(y, n, seed)
        X, y = X[:, idx], y[idx]
    return X, y, [int(l) for l in d["layers"]]


# ---------------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=["100M", "500M"])
    ap.add_argument("--forget", nargs="+", default=["phage_fragments", "hvue_host_tropism"])
    ap.add_argument("--retain", nargs="+", default=RETAIN_TASKS)
    ap.add_argument("--n", type=int, default=20000, help="train rows per task (eraser + probe)")
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--null-reps", type=int, default=20)
    ap.add_argument("--max-iter", type=int, default=500)
    ap.add_argument("--layers", type=int, nargs="*", default=None, help="default: all")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default="eraser_collateral.csv")
    args = ap.parse_args()
    record_provenance("eraser_collateral.py", args)

    rows, t0 = [], time.time()
    targets = list(dict.fromkeys(args.forget + args.retain))

    for size in args.models:
        for pretrained in (True, False):
            tag = model_tag(size) if pretrained else model_tag(size, True, args.seed)

            # ---- per forget task, per layer: the real eraser + everything derived from Sxz_f ----
            ers = {}
            for f in args.forget:
                X, y, layers = load(tag, f, "train", args.n, args.seed)
                k = int(y.max()) + 1
                ha = halves(y, args.seed + 1)
                g = np.random.default_rng(args.seed + 7)
                perms = [g.permutation(len(y)) for _ in range(args.null_reps)]
                use_layers = layers if args.layers is None else [l for l in layers
                                                                 if l in args.layers]
                for li, ell in enumerate(layers):
                    if ell not in use_layers:
                        continue
                    Xl = X[li].astype(np.float64)
                    mu, A = fit_leace(Xl, y, args.ridge)
                    _, An = fit_leace(Xl, y[perms[0]], args.ridge)      # null eraser
                    Xt = torch.as_tensor(Xl, dtype=F64, device=DEV)
                    yt = torch.as_tensor(y, device=DEV)
                    Xc = Xt - Xt.mean(0)
                    S = sxz(Xc, yt, k)
                    XA, XB = Xt[ha], Xt[~ha]
                    ers[(f, ell)] = dict(
                        mu=torch.as_tensor(mu, dtype=torch.float32, device=DEV),
                        P=torch.as_tensor(np.eye(len(mu)) - A, dtype=torch.float32, device=DEV),
                        Pn=torch.as_tensor(np.eye(len(mu)) - An, dtype=torch.float32,
                                           device=DEV),
                        Q=orth(S).float(),
                        S=S,
                        SA=sxz(XA - XA.mean(0), yt[ha], k),
                        SB=sxz(XB - XB.mean(0), yt[~ha], k),
                        Sperm=[sxz(Xc, yt[torch.as_tensor(p, device=DEV)], k) for p in perms],
                        P_norm=float(np.linalg.norm(np.eye(len(mu)) - A, 2)),
                    )
                    del Xt, Xc, XA, XB
                print(f"[collat] {tag} erasers for {f} ({time.time() - t0:.0f}s)", flush=True)
                del X

            # ---- per target task: probes and geometry under every forget eraser -------------
            for t in targets:
                Xtr, ytr, layers = load(tag, t, "train", args.n, args.seed)
                Xdv, ydv, _ = load(tag, t, "dev")
                Xte, yte, _ = load(tag, t, "test")
                k = int(max(ytr.max(), ydv.max(), yte.max())) + 1
                ha = halves(ytr, args.seed + 2)
                for li, ell in enumerate(layers):
                    if (args.forget[0], ell) not in ers:
                        continue
                    tr = torch.as_tensor(Xtr[li], dtype=torch.float32, device=DEV)
                    dv = torch.as_tensor(Xdv[li], dtype=torch.float32, device=DEV)
                    te = torch.as_tensor(Xte[li], dtype=torch.float32, device=DEV)
                    base = fit_probe(tr, ytr, dv, ydv, k, args.max_iter)
                    m_base = evaluate(base, te, yte)

                    # target geometry (float64)
                    T = tr.double()
                    Tc = T - T.mean(0)
                    yt = torch.as_tensor(ytr, device=DEV)
                    Wt = whitener(Tc.T @ Tc / (len(ytr) - 1), args.ridge)
                    St = Wt @ sxz(Tc, yt, k)
                    TA, TB = T[ha], T[~ha]
                    StA = Wt @ sxz(TA - TA.mean(0), yt[ha], k)
                    StB = Wt @ sxz(TB - TB.mean(0), yt[~ha], k)
                    rel_t = reliability(subspace_cos2(orth(StA), orth(StB)))
                    te_mu = te.mean(0)
                    te_var = float(((te - te_mu) ** 2).sum(1).mean())
                    del T, Tc, TA, TB

                    for f in args.forget:
                        e = ers[(f, ell)]
                        mu, P, Pn, Q = e["mu"], e["P"], e["Pn"], e["Q"]

                        def leace(X, PP=P):
                            return X - (X - mu) @ PP.T

                        def orthog(X):
                            return X - ((X - mu) @ Q) @ Q.T

                        rec = {"model": size, "tag": tag, "pretrained": pretrained, "layer": ell,
                               "forget": f, "target": t, "self": f == t, "k": k,
                               "P_norm": e["P_norm"], "l2_base": base[3]}
                        for m_ in ("acc", "macro_f1", "mcc"):
                            rec[f"base_{m_}"] = m_base[m_]

                        # (1) probe drop
                        for name, fn in (("leace", leace), ("null", lambda X: leace(X, Pn)),
                                         ("orth", orthog)):
                            tr2, dv2, te2 = fn(tr), fn(dv), fn(te)
                            refit = evaluate(fit_probe(tr2, ytr, dv2, ydv, k, args.max_iter),
                                             te2, yte)
                            frozen = evaluate(base, te2, yte)
                            for m_ in ("acc", "macro_f1", "mcc"):
                                rec[f"{name}_refit_{m_}"] = refit[m_]
                                rec[f"{name}_frozen_{m_}"] = frozen[m_]
                            # (2) displacement
                            D = te2 - te
                            rec[f"{name}_disp"] = float((D ** 2).sum(1).mean()) / te_var
                            rec[f"{name}_disp_var"] = float(((D - D.mean(0)) ** 2).sum(1)
                                                            .mean()) / te_var
                            del tr2, dv2, te2, D

                        # (3) corrected geometry, target-whitened
                        Uf = orth(Wt @ e["S"])
                        cap = frac_captured(Uf, St)
                        nulls = [frac_captured(orth(Wt @ Sp), St) for Sp in e["Sperm"]]
                        rel_f = reliability(subspace_cos2(orth(Wt @ e["SA"]),
                                                          orth(Wt @ e["SB"])))
                        rec.update({
                            "r2_loss_pred": cap,
                            "r2_loss_null": float(np.mean(nulls)),
                            "r2_loss_null_sd": float(np.std(nulls)),
                            "rel_forget": rel_f, "rel_target": rel_t,
                            "r2_loss_disatt": min(max(cap - float(np.mean(nulls)), 0.0)
                                                  / max(rel_f * rel_t, 1e-6), 1.0),
                        })
                        rows.append(rec)
                    del tr, dv, te, Wt, St
                    torch.cuda.empty_cache()
                    print(f"[collat]   {tag} {t} L{ell} ({time.time() - t0:.0f}s)", flush=True)
                del Xtr, Xdv, Xte
                pd.DataFrame(rows).to_csv(RESULTS_DIR / args.out, index=False)   # checkpoint
            del ers

    df = pd.DataFrame(rows)
    df.to_csv(RESULTS_DIR / args.out, index=False)
    print(f"[collat] wrote {RESULTS_DIR / args.out} ({len(df)} rows, {time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
