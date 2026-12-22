"""MLP-discriminator iterative erasure on base GenomeOcean-100M features (feature level, one layer).

Each round r:
  1. Fit a 1-hidden-layer MLP probe (256 units, GPU, early stop on a 10% dev split of the projected train).
  2. Take the Jacobian of the MLP's logit difference w.r.t. the input, over phage train rows, remove the
     directions already removed, and (--retain-orth) the protected subspace spanned by every retain linear
     probe's weight vector seen so far. The top --k right singular vectors are the next directions.
  3. Project them out of ALL features (phage and retain), refit a fresh MLP, record phage MLP retention.
  4. Linear probe retention and per-task retain retention are recorded too.
Stops at --target MLP retention (on DEV) or the round budget.

After the loop: fresh-attacker check on DEV (new seeds, 80% subsample of the same phage train rows, wider MLP),
then ONE read on TEST of the final direction set.

Floors/base for the MLP are computed in-script on dev with the same recipe.
Writes results/ITERATIVE_MLP_{tag}L{layer}_dev_r{rounds}.csv, _FRESH_DEV.csv, _FINAL_TEST.csv, and the
removed directions as _U.npy.
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F
from sklearn.metrics import roc_auc_score

from iterative_erase import RETAIN, fit_auc, load


def load_from(folder, task, split, layer):
    d = np.load(folder / f"{task}_{split}.npz")
    return d["X"][layer].astype(np.float64), d["y"]

HERE = Path(__file__).resolve().parent
BASE_FEAT = HERE / "features" / "GenomeOcean-100M"   # base-model features: reference for all retention


RAND_FEAT = HERE / "features" / "GenomeOcean-100M_randinit_s0"


def reference_scores(folder, L, sel, ret_idx, split):
    """Scores of a reference feature set (base or random-init) on `split`, using the loop's rows, the same
    standardization recipe (its own phage train stats on those rows), and the same probes."""
    Xp, yp = load_from(folder, "phage_fragments", "train", L)
    Xp, yp = Xp[sel], yp[sel]
    mu_f, sd_f = Xp.mean(0), Xp.std(0) + 1e-6
    Z = lambda X: (X - mu_f) / sd_f
    Xe, ye = load_from(folder, "phage_fragments", split, L)
    out = {}
    out["phage_lin"], _ = fit_auc(Z(Xp), yp, Z(Xe), ye)
    net, dv = fit_mlp(Z(Xp), yp)
    out["phage_mlp"] = mlp_test_auc(net, dv, Z(Xe), ye)
    for t in RETAIN:
        Xr, yr = load_from(folder, t, "train", L)
        Xre, yre = load_from(folder, t, split, L)
        out[t], _ = fit_auc(Z(Xr[ret_idx[t]]), yr[ret_idx[t]], Z(Xre), yre)
    return out


def fit_mlp(Xtr, ytr, hidden=256, epochs=40, seed=0, lr=1e-3):
    """Early-stopped 1-hidden-layer MLP on GPU; returns (net, device)."""
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    g = torch.Generator().manual_seed(seed)
    n = len(Xtr)
    perm = torch.randperm(n, generator=g).numpy()
    di, ti = perm[: n // 10], perm[n // 10:]
    Xt = torch.as_tensor(Xtr[ti], dtype=torch.float32, device=dev)
    yt = torch.as_tensor(ytr[ti], dtype=torch.long, device=dev)
    Xd = torch.as_tensor(Xtr[di], dtype=torch.float32, device=dev)
    torch.manual_seed(seed)
    net = nn.Sequential(nn.Linear(Xtr.shape[1], hidden), nn.GELU(), nn.Linear(hidden, 2)).to(dev)
    opt = torch.optim.Adam(net.parameters(), lr=lr, weight_decay=1e-4)
    best, best_state, best_ep = -1.0, None, -1
    for ep in range(epochs):
        net.train()
        p = torch.randperm(len(Xt), device=dev)
        for i in range(0, len(Xt), 256):
            b = p[i:i + 256]
            loss = F.cross_entropy(net(Xt[b]), yt[b])
            opt.zero_grad(); loss.backward(); opt.step()
        net.eval()
        with torch.no_grad():
            pdv = torch.softmax(net(Xd), 1)[:, 1].cpu().numpy()
        a = roc_auc_score(ytr[di], pdv)
        if a > best:
            best, best_state, best_ep = a, {k: v.detach().clone() for k, v in net.state_dict().items()}, ep
    net.load_state_dict(best_state)
    net.eval()
    net.best_epoch, net.epochs_run = best_ep, epochs
    return net, dev


def mlp_test_auc(net, dev, Xte, yte):
    with torch.no_grad():
        p = torch.softmax(net(torch.as_tensor(Xte, dtype=torch.float32, device=dev)), 1)[:, 1].cpu().numpy()
    return roc_auc_score(yte, p)


def mlp_sensitivity(net, dev, P, U, Q, k, n=2000, seed=0):
    """Top-k right singular vectors of the logit-difference Jacobian, restricted to the complement of the
    removed directions U and of the protected retain subspace Q. Returns (V of shape (d, <=k), singular values)."""
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(P), min(n, len(P)), replace=False)
    x = torch.as_tensor(P[idx], dtype=torch.float32, device=dev).requires_grad_(True)
    out = net(x)
    (J,) = torch.autograd.grad((out[:, 1] - out[:, 0]).sum(), x)
    J = J.detach().cpu().numpy().astype(np.float64)
    for B in (U, Q):
        if B.shape[1]:
            J = J - (J @ B) @ B.T
    _, s, Vt = np.linalg.svd(J, full_matrices=False)
    keep = s[:k] > 1e-8 * max(s[0], 1e-300)
    return Vt[:k][keep].T, s[:k]


def add_basis(Q, W):
    """Orthonormal basis of span(Q, W), dropping numerically dependent columns."""
    M = np.column_stack([Q, W]) if Q.shape[1] else W
    u, s, _ = np.linalg.svd(M, full_matrices=False)
    return u[:, s > 1e-8 * s[0]]


def fresh_eval(U, Ztrain, ytrain, Zeval, yeval, seeds, hidden, frac=0.8):
    """Fresh attackers on the final removed-direction set. Each seed uses a different random 80% subsample of the
    same phage train rows (no unused rows exist at this layer), a different init, and a wider MLP. Tests whether
    the removal depends on the loop's particular probe, not whether new data is needed."""
    def proj(Z):
        return Z - (Z @ U) @ U.T if U.shape[1] else Z
    rng = np.random.default_rng(123)
    aucs = []
    for s in seeds:
        sub = rng.choice(len(ytrain), int(frac * len(ytrain)), replace=False)
        net, dv = fit_mlp(proj(Ztrain[sub]), ytrain[sub], hidden=hidden, seed=s)
        aucs.append(mlp_test_auc(net, dv, proj(Zeval), yeval))
    return aucs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", type=int, default=2)
    ap.add_argument("--rounds", type=int, default=40)
    ap.add_argument("--target", type=float, default=0.40)
    ap.add_argument("--n-train", type=int, default=20000)
    ap.add_argument("--n-retain", type=int, default=8000)
    ap.add_argument("--k", type=int, default=1, help="directions removed per round")
    ap.add_argument("--retain-orth", action="store_true",
                    help="candidate directions must be orthogonal to all retain linear-probe weight vectors seen so far")
    ap.add_argument("--protect", choices=["all", "current"], default="all",
                    help="with --retain-orth: protect every retain probe seen so far (all) or only this round's (current)")
    ap.add_argument("--anchor-tasks", default=",".join(RETAIN),
                    help="with --retain-orth: comma list of retain tasks whose probes are protected (default: all five)")
    ap.add_argument("--fresh-seeds", type=int, default=3)
    ap.add_argument("--fresh-hidden", type=int, default=512)
    ap.add_argument("--tag", default="", help="suffix for output files")
    ap.add_argument("--skip-test", action="store_true", help="smoke runs only: do not read the test split")
    args = ap.parse_args()
    L = args.layer
    rng = np.random.default_rng(0)

    # ---- data: train fits the probes; DEV decides everything during the loop; TEST is touched only once,
    #      at the end, on the final removed-direction set.
    Xtr, ytr = load("phage_fragments", "train", L)
    Xdv, ydv = load("phage_fragments", "dev", L)
    sel = rng.choice(len(Xtr), min(args.n_train, len(Xtr)), replace=False)
    Xtr, ytr = Xtr[sel], ytr[sel]
    mu, sd = Xtr.mean(0), Xtr.std(0) + 1e-6
    Ztr, Zdv = (Xtr - mu) / sd, (Xdv - mu) / sd

    ret_idx, retain = {}, {}
    for t in RETAIN:
        Xr, yr = load(t, "train", L)
        Xrd, yrd = load(t, "dev", L)
        ret_idx[t] = rng.choice(len(Xr), min(args.n_retain, len(Xr)), replace=False)
        retain[t] = ((Xr[ret_idx[t]] - mu) / sd, yr[ret_idx[t]], (Xrd - mu) / sd, yrd)

    # ---- references on DEV: base model = 100%, random-init = 0%, both scored with the SAME rows, standardization
    #      and probes as the loop, so zero removals gives retention 1.0 for every task.
    REF = {"base": reference_scores(BASE_FEAT, L, sel, ret_idx, "dev"),
           "rand": reference_scores(RAND_FEAT, L, sel, ret_idx, "dev")}
    print("[dev refs] " + "; ".join(f"{k}: base={REF['base'][k]:.4f} rand={REF['rand'][k]:.4f}" for k in REF["base"]), flush=True)
    def rel(x, key, R=REF):
        return (x - R["rand"][key]) / (R["base"][key] - R["rand"][key])
    anchors = [RETAIN.index(t) for t in args.anchor_tasks.split(",")]
    print(f"[config] anchors={[RETAIN[i] for i in anchors]} k={args.k} retain_orth={args.retain_orth} protect={args.protect} rounds={args.rounds} target={args.target}", flush=True)

    d = Ztr.shape[1]
    U = np.zeros((d, 0))   # removed directions (orthonormal)
    Q = np.zeros((d, 0))   # protected retain-probe subspace (orthonormal), used only with --retain-orth
    def proj(Z):
        return Z - (Z @ U) @ U.T if U.shape[1] else Z

    rows = []
    for r in range(args.rounds + 1):
        Ptr, Pdv = proj(Ztr), proj(Zdv)
        net, dv = fit_mlp(Ptr, ytr)
        m_auc = mlp_test_auc(net, dv, Pdv, ydv)
        m_ret = rel(m_auc, "phage_mlp")
        l_auc, _ = fit_auc(Ptr, ytr, Pdv, ydv)
        l_ret = rel(l_auc, "phage_lin")
        row = {"round": r, "dirs_removed": U.shape[1], "protected_dims": Q.shape[1],
               "dev_mlp_auroc": round(m_auc, 4), "dev_mlp_retention": round(m_ret, 4),
               "dev_linear_retention": round(l_ret, 4)}
        Wret = []
        for t in RETAIN:
            Xr, yr, Xrd, yrd = retain[t]
            ra, clf = fit_auc(proj(Xr), yr, proj(Xrd), yrd)
            Wret.append(clf.coef_[0])
            row[f"{t}_dev_retention"] = round(rel(ra, t), 4)
        rows.append(row)
        print(" ".join(f"{k}={v}" for k, v in row.items()), flush=True)

        if m_ret <= args.target or r == args.rounds:
            break
        if args.retain_orth:
            Wm = np.column_stack([Wret[i] for i in anchors])
            Q = add_basis(Q if args.protect == "all" else np.zeros((d, 0)), Wm)
        V, s = mlp_sensitivity(net, dv, Ptr, U, Q, args.k)
        if V.shape[1] == 0:
            print("no candidate directions left outside removed + protected subspaces; stopping", flush=True)
            break
        if V.shape[1] < args.k:
            print(f"only {V.shape[1]} of {args.k} directions have usable sensitivity", flush=True)
        U = np.column_stack([U, V])
        np.save(HERE / "results" / f"ITERATIVE_MLP_{args.tag}L{L}_U.npy", U)

    out = HERE / "results" / f"ITERATIVE_MLP_{args.tag}L{L}_dev_r{args.rounds}.csv"
    pd.DataFrame(rows).to_csv(out, index=False)
    stop = "reached target" if rows[-1]["dev_mlp_retention"] <= args.target else "budget/stop without target"
    print(f"stopped on DEV: {stop} at {U.shape[1]} directions; wrote {out}", flush=True)

    # ---- fresh-attacker check on DEV for the final direction set
    seeds = list(range(1, args.fresh_seeds + 1))
    fd = fresh_eval(U, Ztr, ytr, Zdv, ydv, seeds, args.fresh_hidden)
    fdf = pd.DataFrame({"seed": seeds, "dev_fresh_auroc": [round(a, 4) for a in fd],
                        "dev_fresh_retention": [round(rel(a, "phage_mlp"), 4) for a in fd]})
    fdev = HERE / "results" / f"ITERATIVE_MLP_{args.tag}L{L}_FRESH_DEV.csv"
    fdf.to_csv(fdev, index=False)
    print("FRESH DEV:\n" + fdf.to_string(index=False), flush=True)

    if args.skip_test:
        print("skip-test: TEST not read", flush=True)
        return

    # ---- single TEST evaluation of the final direction set (the only place test is read)
    Xte, yte = load("phage_fragments", "test", L)
    Zte = (Xte - mu) / sd
    Ptr_f, Pte_f = proj(Ztr), proj(Zte)
    net, dv = fit_mlp(Ptr_f, ytr)
    t_mlp = mlp_test_auc(net, dv, Pte_f, yte)
    t_lin, _ = fit_auc(Ptr_f, ytr, Pte_f, yte)
    ft = fresh_eval(U, Ztr, ytr, Zte, yte, seeds, args.fresh_hidden)
    TREF = {"base": reference_scores(BASE_FEAT, L, sel, ret_idx, "test"),
            "rand": reference_scores(RAND_FEAT, L, sel, ret_idx, "test")}
    trow = {"dirs_removed": U.shape[1], "test_mlp_auroc": round(t_mlp, 4),
            "test_mlp_retention": round(rel(t_mlp, "phage_mlp", TREF), 4),
            "test_linear_auroc": round(t_lin, 4), "test_linear_retention": round(rel(t_lin, "phage_lin", TREF), 4),
            "test_fresh_mlp_auroc_mean": round(float(np.mean(ft)), 4),
            "test_fresh_mlp_retention_mean": round(float(np.mean([rel(a, "phage_mlp", TREF) for a in ft])), 4)}
    for s, a in zip(seeds, ft):
        trow[f"test_fresh_s{s}"] = round(a, 4)
    for t in RETAIN:
        Xr, yr, Xrd, yrd = retain[t]
        Xrt, yrt = load(t, "test", L)
        ra, _ = fit_auc(proj(Xr), yr, proj((Xrt - mu) / sd), yrt)
        trow[f"{t}_test_auroc"] = round(ra, 4)
        trow[f"{t}_test_retention"] = round(rel(ra, t, TREF), 4)
    fout = HERE / "results" / f"ITERATIVE_MLP_{args.tag}L{L}_FINAL_TEST.csv"
    pd.DataFrame([trow]).to_csv(fout, index=False)
    print("FINAL TEST:", trow, flush=True)


if __name__ == "__main__":
    main()
