"""Check whether the fresh-attacker probes are undertrained: vary epochs, report the early-stopped epoch and dev retention.
Uses the removed directions saved by a finished run (--U) and the same standardization/dev refs as iterative_mlp.py."""
import argparse
import numpy as np
from iterative_mlp import fit_mlp, mlp_test_auc
from iterative_erase import load
ap = argparse.ArgumentParser()
ap.add_argument("--U", required=True)
ap.add_argument("--epochs", type=int, nargs="+", default=[40, 150])
ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
ap.add_argument("--lr", type=float, default=1e-3)
args = ap.parse_args()
LR = args.lr
L = 2
U = np.load(args.U)
rng = np.random.default_rng(0)
Xtr, ytr = load("phage_fragments", "train", L)
Xdv, ydv = load("phage_fragments", "dev", L)
sel = rng.choice(len(Xtr), min(20000, len(Xtr)), replace=False)
Xtr, ytr = Xtr[sel], ytr[sel]
mu, sd = Xtr.mean(0), Xtr.std(0) + 1e-6
Ztr, Zdv = (Xtr - mu) / sd, (Xdv - mu) / sd
proj = lambda Z: Z - (Z @ U) @ U.T
MLP_FLOOR_DEV, MLP_BASE_DEV = 0.7678, 0.9823   # dev refs printed by iterative_mlp.py at layer 2
sub_rng = np.random.default_rng(123)
subs = {s: sub_rng.choice(len(ytr), int(0.8 * len(ytr)), replace=False) for s in args.seeds}
for E in args.epochs:
    for s in args.seeds:
        sub = subs[s]
        net, dv = fit_mlp(proj(Ztr[sub]), ytr[sub], hidden=512, epochs=E, seed=s, lr=LR)
        a = mlp_test_auc(net, dv, proj(Zdv), ydv)
        print(f"epochs={E} seed={s} best_epoch={net.best_epoch} dev_auroc={a:.4f} "
              f"dev_fresh_retention={(a - MLP_FLOOR_DEV) / (MLP_BASE_DEV - MLP_FLOOR_DEV):.4f}", flush=True)
