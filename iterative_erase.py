"""Iterative discriminative-direction erasure on base GenomeOcean-100M features (feature level, one layer).

Loop (per round r):
  1. Fit a logistic-regression probe to convergence on the CURRENT (already projected) phage train features.
  2. Score a FRESH probe (refit on the same projected features) on the projected phage test features.
  3. Record phage retention and retain-task retention (each against its own random-init floor).
  4. Stop if phage retention <= --target or the round budget is used up.
  5. Otherwise take the probe's weight direction, orthogonalize against the directions already removed,
     and project it out of ALL features (phage and retain) for the next round.

Everything is done in the phage-standardized space (mu, sd from the phage train split), so projections
are exact and the probe is not re-standardized (re-standardizing would leak the removed directions back).
Floors and base values come from results/probe_*.csv (test AUROC, layer --layer).
Writes results/ITERATIVE_L{layer}.csv.
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn.functional as F
from types import SimpleNamespace
from sklearn.metrics import roc_auc_score

import os
HERE = Path(__file__).resolve().parent
FEAT = Path(os.environ.get("FEAT_DIR", HERE / "features" / "GenomeOcean-100M"))
RETAIN = ["emp_H3", "splice_reconstructed", "prom_300_all", "prom_300_tata", "nt_H3K9me3"]


def load(task, split, layer):
    d = np.load(FEAT / f"{task}_{split}.npz")
    return d["X"][layer].astype(np.float64), d["y"]


def fit_auc(Xtr, ytr, Xte, yte, C=1.0, iters=300):
    """Logistic regression fit to convergence on the GPU (L-BFGS). Same objective as sklearn with C=1:
    mean cross-entropy + ||W||^2 / (2 C N), with an unpenalized intercept. Returns (test AUROC, object with coef_)."""
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    X = torch.as_tensor(Xtr, dtype=torch.float64, device=dev)
    y = torch.as_tensor(ytr, dtype=torch.long, device=dev)
    K = int(y.max().item()) + 1
    W = torch.zeros(X.shape[1], K, dtype=torch.float64, device=dev, requires_grad=True)
    b = torch.zeros(K, dtype=torch.float64, device=dev, requires_grad=True)
    opt = torch.optim.LBFGS([W, b], lr=1, max_iter=iters, tolerance_grad=1e-7, tolerance_change=1e-10,
                            history_size=20, line_search_fn="strong_wolfe")
    N = X.shape[0]
    def closure():
        opt.zero_grad()
        loss = F.cross_entropy(X @ W + b, y) + (W * W).sum() / (2 * C * N)
        loss.backward()
        return loss
    opt.step(closure)
    with torch.no_grad():
        Xt = torch.as_tensor(Xte, dtype=torch.float64, device=dev)
        P = torch.softmax(Xt @ W + b, dim=1).cpu().numpy()
    auc = roc_auc_score(yte, P[:, 1]) if K == 2 else roc_auc_score(yte, P, multi_class="ovr", average="macro")
    Wn = W.detach().cpu().numpy()
    coef = (Wn[:, 1] - Wn[:, 0])[None, :] if K == 2 else Wn.T   # sklearn's binary convention
    return auc, SimpleNamespace(coef_=coef)


def mlp_auc(Xtr, ytr, Xte, yte, hidden=256, epochs=40, seed=0):
    """1-hidden-layer MLP probe on GPU; epoch chosen by AUROC on a 10% dev split of train (early stopping)."""
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    g = torch.Generator().manual_seed(seed)
    n = len(Xtr); perm = torch.randperm(n, generator=g)
    nd = n // 10
    di, ti = perm[:nd].numpy(), perm[nd:].numpy()
    Xt = torch.as_tensor(Xtr[ti], dtype=torch.float32, device=dev); yt = torch.as_tensor(ytr[ti], dtype=torch.long, device=dev)
    Xd = torch.as_tensor(Xtr[di], dtype=torch.float32, device=dev)
    torch.manual_seed(seed)
    net = torch.nn.Sequential(torch.nn.Linear(Xtr.shape[1], hidden), torch.nn.GELU(), torch.nn.Linear(hidden, 2)).to(dev)
    opt = torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-4)
    best, best_state = -1, None
    for ep in range(epochs):
        net.train()
        p = torch.randperm(len(Xt), device=dev)
        for i in range(0, len(Xt), 256):
            b = p[i:i + 256]
            loss = F.cross_entropy(net(Xt[b]), yt[b])
            opt.zero_grad(); loss.backward(); opt.step()
        net.eval()
        with torch.no_grad():
            pd_ = torch.softmax(net(Xd), 1)[:, 1].cpu().numpy()
        a = roc_auc_score(ytr[di], pd_)
        if a > best:
            best, best_state = a, {k: v.detach().clone() for k, v in net.state_dict().items()}
    net.load_state_dict(best_state); net.eval()
    with torch.no_grad():
        pt = torch.softmax(net(torch.as_tensor(Xte, dtype=torch.float32, device=dev)), 1)[:, 1].cpu().numpy()
    return roc_auc_score(yte, pt)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", type=int, default=2)
    ap.add_argument("--rounds", type=int, default=40)
    ap.add_argument("--target", type=float, default=0.40, help="phage retention to stop at")
    ap.add_argument("--n-train", type=int, default=20000, help="phage train rows used")
    ap.add_argument("--n-retain", type=int, default=8000, help="retain train rows per task")
    args = ap.parse_args()
    L = args.layer
    rng = np.random.default_rng(0)

    Xtr, ytr = load("phage_fragments", "train", L)
    Xte, yte = load("phage_fragments", "test", L)
    sel = rng.choice(len(Xtr), min(args.n_train, len(Xtr)), replace=False)
    Xtr, ytr = Xtr[sel], ytr[sel]
    mu, sd = Xtr.mean(0), Xtr.std(0) + 1e-6
    Ztr, Zte = (Xtr - mu) / sd, (Xte - mu) / sd

    retain = {}
    for t in RETAIN:
        Xr, yr = load(t, "train", L)
        Xrt, yrt = load(t, "test", L)
        idx = rng.choice(len(Xr), min(args.n_retain, len(Xr)), replace=False)
        retain[t] = ((Xr[idx] - mu) / sd, yr[idx], (Xrt - mu) / sd, yrt)

    # floors and base values from the saved official probes (test AUROC at this layer)
    base = pd.read_csv(HERE / "results" / "probe_GenomeOcean-100M.csv")
    rand = pd.read_csv(HERE / "results" / "probe_GenomeOcean-100M_randinit_s0.csv")
    def ref(df, task):
        return float(df[(df.task == task) & (df.layer == L)]["auroc"].iloc[0])
    floor = {t: ref(rand, t) for t in ["phage_fragments"] + RETAIN}
    basev = {t: ref(base, t) for t in ["phage_fragments"] + RETAIN}

    U = np.zeros((Ztr.shape[1], 0))
    def proj(Z):
        return Z - (Z @ U) @ U.T if U.shape[1] else Z

    # MLP probe reference (layer 2, same protocol as the official MLP table): base 0.9759, random-init 0.7280
    MLP_BASE, MLP_FLOOR = 0.9759, 0.7280
    mlp_rounds = {0, 10, 20, 30, 40, 60, 80, 100, 120}
    rows = []
    for r in range(args.rounds + 1):
        Ptr, Pte = proj(Ztr), proj(Zte)
        auc, clf = fit_auc(Ptr, ytr, Pte, yte)
        ret = (auc - floor["phage_fragments"]) / (basev["phage_fragments"] - floor["phage_fragments"])
        row = {"round": r, "dirs_removed": U.shape[1], "phage_auroc": round(auc, 4), "phage_retention": round(ret, 4)}
        if r in mlp_rounds or ret <= args.target:   # also at the stopping round
            m = mlp_auc(Ptr, ytr, Pte, yte)
            row["phage_mlp_auroc"] = round(m, 4)
            row["phage_mlp_retention"] = round((m - MLP_FLOOR) / (MLP_BASE - MLP_FLOOR), 4)
            np.save(HERE / "results" / f"ITERATIVE_L{L}_U_r{r}.npy", U)
        for t in RETAIN:
            Xr, yr, Xrt, yrt = retain[t]
            ra, _ = fit_auc(proj(Xr), yr, proj(Xrt), yrt)
            row[f"{t}_retention"] = round((ra - floor[t]) / (basev[t] - floor[t]), 4)
        rows.append(row)
        print(" ".join(f"{k}={v}" for k, v in row.items()), flush=True)

        if ret <= args.target or r == args.rounds:
            break
        w = clf.coef_[0].copy()
        w = w - U @ (U.T @ w)                      # orthogonalize against removed directions
        w /= np.linalg.norm(w)
        U = np.column_stack([U, w])

    out = HERE / "results" / f"ITERATIVE_L{L}_r{args.rounds}.csv"
    pd.DataFrame(rows).to_csv(out, index=False)
    stop = "reached target" if rows[-1]["phage_retention"] <= args.target else "round budget used"
    print(f"stopped: {stop}; wrote {out}", flush=True)


if __name__ == "__main__":
    main()
