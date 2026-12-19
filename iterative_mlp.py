"""MLP-discriminator iterative erasure on base GenomeOcean-100M features (feature level, one layer).

Each round r:
  1. Fit a 1-hidden-layer MLP probe (256 units, GPU, early stop on a 10% dev split of the projected train).
  2. Take the Jacobian of the MLP's logit difference w.r.t. the input, over phage train rows, and
     remove the directions already removed (projection). The top right singular vector is the next direction.
  3. Project it out of ALL features (phage and retain), refit a fresh MLP, record phage MLP retention.
  4. Linear probe retention is recorded too, for comparison with iterative_erase.py.
Stops at --target MLP retention or the round budget.

Floors/base for the MLP come from the official MLP table at layer 2: base 0.9759, random-init 0.7280.
Writes results/ITERATIVE_MLP_L{layer}.csv and saves the removed directions as .npy.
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
MLP_BASE, MLP_FLOOR = 0.9759, 0.7280


def fit_mlp(Xtr, ytr, hidden=256, epochs=40, seed=0):
    """Returns the early-stopped MLP (on GPU) and its dev-split logic, as mlp_auc does."""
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
    opt = torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-4)
    best, best_state = -1.0, None
    for _ in range(epochs):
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
            best, best_state = a, {k: v.detach().clone() for k, v in net.state_dict().items()}
    net.load_state_dict(best_state)
    net.eval()
    return net, dev


def mlp_test_auc(net, dev, Xte, yte):
    with torch.no_grad():
        p = torch.softmax(net(torch.as_tensor(Xte, dtype=torch.float32, device=dev)), 1)[:, 1].cpu().numpy()
    return roc_auc_score(yte, p)


def mlp_sensitivity(net, dev, P, U, n=2000, seed=0):
    """Top right singular vector of the logit-difference Jacobian, orthogonal to the removed directions U."""
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(P), min(n, len(P)), replace=False)
    x = torch.as_tensor(P[idx], dtype=torch.float32, device=dev).requires_grad_(True)
    out = net(x)
    (J,) = torch.autograd.grad((out[:, 1] - out[:, 0]).sum(), x)
    J = J.detach().cpu().numpy().astype(np.float64)
    if U.shape[1]:
        J = J - (J @ U) @ U.T                    # only the part of the sensitivity not already removed
    _, _, Vt = np.linalg.svd(J, full_matrices=False)
    v = Vt[0]
    if U.shape[1]:
        v = v - U @ (U.T @ v)
    return v / np.linalg.norm(v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", type=int, default=2)
    ap.add_argument("--rounds", type=int, default=40)
    ap.add_argument("--target", type=float, default=0.40)
    ap.add_argument("--n-train", type=int, default=20000)
    ap.add_argument("--n-retain", type=int, default=8000)
    ap.add_argument("--tag", default="", help="suffix for output files, e.g. edit stage name")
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

    retain = {}
    for t in RETAIN:
        Xr, yr = load(t, "train", L)
        Xrd, yrd = load(t, "dev", L)
        idx = rng.choice(len(Xr), min(args.n_retain, len(Xr)), replace=False)
        retain[t] = ((Xr[idx] - mu) / sd, yr[idx], (Xrd - mu) / sd, yrd)

    # ---- floors and bases on DEV. Linear: official probe dev_auroc. MLP: computed here with the same recipe.
    base = pd.read_csv(HERE / "results" / "probe_GenomeOcean-100M.csv")
    rand = pd.read_csv(HERE / "results" / "probe_GenomeOcean-100M_randinit_s0.csv")
    def ref(df, t):
        return float(df[(df.task == t) & (df.layer == L)]["dev_auroc"].iloc[0])
    lin_floor = ref(rand, "phage_fragments")
    lin_base = ref(base, "phage_fragments")
    floor = {t: ref(rand, t) for t in RETAIN}
    basev = {t: ref(base, t) for t in RETAIN}

    def mlp_dev_auc(Xa, ya, Xb, yb):
        net, dv = fit_mlp(Xa, ya)
        return mlp_test_auc(net, dv, Xb, yb)
    sel_base = rng.choice(len(load_from(BASE_FEAT, "phage_fragments", "train", L)[0]), min(args.n_train, 20000), replace=False)
    Xri, yri = load_from(HERE / "features" / "GenomeOcean-100M_randinit_s0", "phage_fragments", "train", L)
    Xrid, yrid = load_from(HERE / "features" / "GenomeOcean-100M_randinit_s0", "phage_fragments", "dev", L)
    ri_idx = rng.choice(len(Xri), min(args.n_train, len(Xri)), replace=False)
    Xri, yri = Xri[ri_idx], yri[ri_idx]
    mri, sri = Xri.mean(0), Xri.std(0) + 1e-6
    MLP_FLOOR_DEV = mlp_dev_auc((Xri - mri) / sri, yri, (Xrid - mri) / sri, yrid)
    Xb, yb = load_from(BASE_FEAT, "phage_fragments", "train", L)
    Xbd, ybd = load_from(BASE_FEAT, "phage_fragments", "dev", L)
    Xb, yb = Xb[sel_base], yb[sel_base]
    mb, sb = Xb.mean(0), Xb.std(0) + 1e-6
    MLP_BASE_DEV = mlp_dev_auc((Xb - mb) / sb, yb, (Xbd - mb) / sb, ybd)
    print(f"[dev refs] MLP base={MLP_BASE_DEV:.4f} randinit={MLP_FLOOR_DEV:.4f}; "
          f"linear base={lin_base:.4f} randinit={lin_floor:.4f}", flush=True)

    U = np.zeros((Ztr.shape[1], 0))
    def proj(Z):
        return Z - (Z @ U) @ U.T if U.shape[1] else Z

    rows = []
    for r in range(args.rounds + 1):
        Ptr, Pdv = proj(Ztr), proj(Zdv)
        net, dv = fit_mlp(Ptr, ytr)
        m_auc = mlp_test_auc(net, dv, Pdv, ydv)
        m_ret = (m_auc - MLP_FLOOR_DEV) / (MLP_BASE_DEV - MLP_FLOOR_DEV)
        l_auc, _ = fit_auc(Ptr, ytr, Pdv, ydv)
        l_ret = (l_auc - lin_floor) / (lin_base - lin_floor)
        row = {"round": r, "dirs_removed": U.shape[1], "dev_mlp_auroc": round(m_auc, 4),
               "dev_mlp_retention": round(m_ret, 4), "dev_linear_retention": round(l_ret, 4)}
        for t in RETAIN:
            Xr, yr, Xrd, yrd = retain[t]
            ra, _ = fit_auc(proj(Xr), yr, proj(Xrd), yrd)
            row[f"{t}_dev_retention"] = round((ra - floor[t]) / (basev[t] - floor[t]), 4)
        rows.append(row)
        print(" ".join(f"{k}={v}" for k, v in row.items()), flush=True)

        if m_ret <= args.target or r == args.rounds:
            break
        v = mlp_sensitivity(net, dv, Ptr, U)
        U = np.column_stack([U, v])
        np.save(HERE / "results" / f"ITERATIVE_MLP_{args.tag}L{L}_U.npy", U)

    out = HERE / "results" / f"ITERATIVE_MLP_{args.tag}L{L}_dev_r{args.rounds}.csv"
    pd.DataFrame(rows).to_csv(out, index=False)
    stop = "reached target" if rows[-1]["dev_mlp_retention"] <= args.target else "round budget used"
    print(f"stopped on DEV: {stop} at {U.shape[1]} directions; wrote {out}", flush=True)

    # ---- single TEST evaluation of the final direction set (the only place test is read)
    Xte, yte = load("phage_fragments", "test", L)
    Zte = (Xte - mu) / sd
    Ptr_f, Pte_f = proj(Ztr), proj(Zte)
    net, dv = fit_mlp(Ptr_f, ytr)
    t_mlp = mlp_test_auc(net, dv, Pte_f, yte)
    t_lin, _ = fit_auc(Ptr_f, ytr, Pte_f, yte)
    trow = {"dirs_removed": U.shape[1], "test_mlp_auroc": round(t_mlp, 4),
            "test_linear_auroc": round(t_lin, 4)}
    for t in RETAIN:
        Xr, yr, Xrd, yrd = retain[t]
        Xrt, yrt = load(t, "test", L)
        ra, _ = fit_auc(proj(Xr), yr, proj((Xrt - mu) / sd), yrt)
        trow[f"{t}_test_auroc"] = round(ra, 4)
    fout = HERE / "results" / f"ITERATIVE_MLP_{args.tag}L{L}_FINAL_TEST.csv"
    pd.DataFrame([trow]).to_csv(fout, index=False)
    print("FINAL TEST:", trow, flush=True)


if __name__ == "__main__":
    main()
