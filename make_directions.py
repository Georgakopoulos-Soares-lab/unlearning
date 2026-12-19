"""Directions to erase, computed from the BASE model's phage features (train split).

For each layer l (standardized with base phage mean/sd):
  cov: top-k eigenvectors of  Sigma_1 - Sigma_0  by |eigenvalue|
       (directions where the two classes differ most in spread/correlation)
  mlp: top-k right singular vectors of the Jacobian of the logit difference
       of a fitted MLP probe, taken over phage samples
       (directions the probe is most sensitive to)

Output: directions_100M.npz with keys  cov_L{l}, mlp_L{l}  (each d x k, orthonormal columns).
"""
import argparse
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--features", default=str(HERE / "features/GenomeOcean-100M/phage_fragments_train.npz"))
    ap.add_argument("--layers", default="2,3,4")
    ap.add_argument("--k", type=int, default=8)
    ap.add_argument("--hidden", type=int, default=256)
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--jac-n", type=int, default=4000)
    ap.add_argument("--out", default=str(HERE / "directions_100M.npz"))
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)

    z = np.load(args.features)
    X, y = z["X"], z["y"]
    out = {}
    for l in [int(s) for s in args.layers.split(",")]:
        H = X[l].astype(np.float64)
        mu, sd = H.mean(0), H.std(0) + 1e-6
        Zall = (H - mu) / sd
        Z0, Z1 = Zall[y == 0], Zall[y == 1]

        # cov: eigen-decomposition of the class covariance difference
        D = np.cov(Z1, rowvar=False) - np.cov(Z0, rowvar=False)
        w, V = np.linalg.eigh(D)
        top = np.argsort(-np.abs(w))[: args.k]
        out[f"cov_L{l}"] = V[:, top]
        print(f"L{l} cov: top |eig| {np.round(np.abs(w[top]), 3).tolist()} "
              f"(signed {np.round(w[top], 3).tolist()})", flush=True)

        # mlp: fit a probe on standardized train features, then Jacobian of logit diff
        Xt = torch.as_tensor(Zall, dtype=torch.float32)
        yt = torch.as_tensor(y, dtype=torch.long)
        net = nn.Sequential(nn.Linear(Xt.shape[1], args.hidden), nn.GELU(), nn.Linear(args.hidden, 2))
        opt = torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-4)
        perm = torch.randperm(len(Xt))
        for _ in range(args.epochs):
            for i in range(0, len(Xt), 256):
                b = perm[i:i + 256]
                loss = nn.functional.cross_entropy(net(Xt[b]), yt[b])
                opt.zero_grad(); loss.backward(); opt.step()
            perm = torch.randperm(len(Xt))
        with torch.no_grad():
            acc = (net(Xt).argmax(-1) == yt).float().mean().item()
        net.eval()
        sel = torch.as_tensor(rng.choice(len(Xt), min(args.jac_n, len(Xt)), replace=False))
        x = Xt[sel].clone().requires_grad_(True)
        logit_diff = net(x)[:, 1] - net(x)[:, 0]
        (J,) = torch.autograd.grad(logit_diff.sum(), x)
        J = J.numpy().astype(np.float64)
        _, s, Vt = np.linalg.svd(J, full_matrices=False)
        out[f"mlp_L{l}"] = Vt[: args.k].T
        print(f"L{l} mlp probe train acc {acc:.3f}; top sensitivity singular values "
              f"{np.round(s[: args.k], 2).tolist()}", flush=True)

    np.savez(args.out, **out)
    print("saved", args.out, {k: v.shape for k, v in out.items()}, flush=True)


if __name__ == "__main__":
    main()
