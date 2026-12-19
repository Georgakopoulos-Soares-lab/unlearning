"""Fresh-probe check on an EDITED model's features (dev only).

A new MLP and a new linear probe are trained on the edited model's phage TRAIN features at --layer, and
scored on the phage DEV features. Retention uses base and random-init dev references computed from the
base-model features at the same layer. Writes results/FRESH_<tag>_L<layer>.csv.

Usage: FEAT_DIR is not used here; pass the edited feature tag with --tag (features/<tag>/...).
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from iterative_erase import fit_auc, load
from iterative_mlp import fit_mlp, mlp_test_auc, load_from, BASE_FEAT

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--layer", type=int, required=True)
    ap.add_argument("--n-train", type=int, default=20000)
    args = ap.parse_args()
    L = args.layer
    rng = np.random.default_rng(0)
    edited = HERE / "features" / args.tag

    Xe, ye = load_from(edited, "phage_fragments", "train", L)
    Xed, yed = load_from(edited, "phage_fragments", "dev", L)
    sel = rng.choice(len(Xe), min(args.n_train, len(Xe)), replace=False)
    Xe, ye = Xe[sel], ye[sel]
    mu, sd = Xe.mean(0), Xe.std(0) + 1e-6
    Ze, Zed = (Xe - mu) / sd, (Xed - mu) / sd

    # base and random-init dev references (same recipe, own standardization)
    def refs(folder, n):
        X, y = load_from(folder, "phage_fragments", "train", L)
        Xd, yd = load_from(folder, "phage_fragments", "dev", L)
        idx = rng.choice(len(X), min(n, len(X)), replace=False)
        X, y = X[idx], y[idx]
        m, s = X.mean(0), X.std(0) + 1e-6
        net, dv = fit_mlp((X - m) / s, y)
        mlp = mlp_test_auc(net, dv, (Xd - m) / s, yd)
        lin, _ = fit_auc((X - m) / s, y, (Xd - m) / s, yd)
        return mlp, lin
    base_mlp, base_lin = refs(BASE_FEAT, args.n_train)
    ri_mlp, ri_lin = refs(HERE / "features" / "GenomeOcean-100M_randinit_s0", args.n_train)

    net, dv = fit_mlp(Ze, ye)
    e_mlp = mlp_test_auc(net, dv, Zed, yed)
    e_lin, _ = fit_auc(Ze, ye, Zed, yed)
    row = {"tag": args.tag, "layer": L,
           "dev_mlp_auroc_edited": round(e_mlp, 4), "dev_mlp_auroc_base": round(base_mlp, 4),
           "dev_mlp_auroc_randinit": round(ri_mlp, 4),
           "dev_mlp_retention": round((e_mlp - ri_mlp) / (base_mlp - ri_mlp), 4),
           "dev_linear_auroc_edited": round(e_lin, 4), "dev_linear_auroc_base": round(base_lin, 4),
           "dev_linear_auroc_randinit": round(ri_lin, 4),
           "dev_linear_retention": round((e_lin - ri_lin) / (base_lin - ri_lin), 4)}
    out = HERE / "results" / f"FRESH_{args.tag}_L{L}.csv"
    pd.DataFrame([row]).to_csv(out, index=False)
    print(row, flush=True)
    print("wrote", out, flush=True)


if __name__ == "__main__":
    main()
