"""Full-row unprojected DEV + TEST verification for a finished edited checkpoint's extracted features.

Uses full train rows (up to 20,000 for phage/retain; all 12,890 for hvue_big_bal), identical sample indices
and standardization recipe across base, random-init, and edited models.
Evaluates:
  - Forget task: linear + 3 fresh nonlinear attackers (mlp256, mlp512, mlp2l).
  - Retain tasks (5): linear + fresh mlp256.
Writes results/FULLROW_VERIFY_{tag}.csv.
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from common import RETAIN_TASKS
from train_task_anchored import fit_linear_torch, fit_probe_on_features, linear_auroc

HERE = Path(__file__).resolve().parent


def load_xy(folder: Path, task: str, split: str, idx: int):
    d = np.load(folder / f"{task}_{split}.npz")
    return d["X"][idx].astype(np.float32), d["y"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="500M")
    ap.add_argument("--forget", required=True)
    ap.add_argument("--features", required=True, help="extracted single-layer feature folder (idx=0)")
    ap.add_argument("--layer", type=int, default=7)
    ap.add_argument("--tag", required=True)
    args = ap.parse_args()

    L = args.layer
    dev = "cuda"
    rng = np.random.default_rng(0)
    base_dir = HERE / "features" / f"GenomeOcean-{args.model}"
    rand_dir = HERE / "features" / f"GenomeOcean-{args.model}_randinit_s0"
    edit_dir = Path(args.features)

    n_f = len(np.load(base_dir / f"{args.forget}_train.npz")["y"])
    sel_f = rng.choice(n_f, min(20000, n_f), replace=False)
    ret_idx = {}
    for t in RETAIN_TASKS:
        m = len(np.load(base_dir / f"{t}_train.npz")["y"])
        ret_idx[t] = rng.choice(m, min(20000, m), replace=False)

    def score_split(folder: Path, idx: int, split: str):
        f_tr, fy_tr = load_xy(folder, args.forget, "train", idx)
        f_ev, fy_ev = load_xy(folder, args.forget, split, idx)
        f_tr, fy_tr = f_tr[sel_f], fy_tr[sel_f]
        mu, sd = f_tr.mean(0), f_tr.std(0) + 1e-6
        Z = lambda X: (X - mu) / sd
        Zf_tr, Zf_ev = Z(f_tr), Z(f_ev)
        out = {}
        lin, _ = fit_linear_torch(Zf_tr, fy_tr, dev=dev)
        out["forget_lin"] = linear_auroc(lin, Zf_ev, fy_ev, dev=dev)
        for k, s in [("mlp256", 11), ("mlp512", 22), ("mlp2l", 33)]:
            _, a = fit_probe_on_features(Zf_tr, fy_tr, Zf_ev, fy_ev, kind=k, epochs=40, seed=s, dev=dev)
            out[f"forget_{k}"] = float(a)
        for t in RETAIN_TASKS:
            r_tr, ry_tr = load_xy(folder, t, "train", idx)
            r_ev, ry_ev = load_xy(folder, t, split, idx)
            Zr_tr, Zr_ev = Z(r_tr[ret_idx[t]]), Z(r_ev)
            lt, _ = fit_linear_torch(Zr_tr, ry_tr[ret_idx[t]], dev=dev)
            out[f"{t}_lin"] = linear_auroc(lt, Zr_ev, ry_ev, dev=dev)
            _, am = fit_probe_on_features(Zr_tr, ry_tr[ret_idx[t]], Zr_ev, ry_ev, kind="mlp256", epochs=35, seed=11, dev=dev)
            out[f"{t}_mlp"] = float(am)
        return out

    rows = []
    for sp in ("dev", "test"):
        print(f"\n=== {args.tag} ({args.model}, {args.forget}, L{L}) [{sp.upper()}] ===", flush=True)
        rb = score_split(base_dir, L, sp)
        rr = score_split(rand_dir, L, sp)
        re_ = score_split(edit_dir, 0, sp)
        for k in re_:
            ret = (re_[k] - rr[k]) / (rb[k] - rr[k])
            row = {
                "split": sp, "metric": k,
                "auroc": round(re_[k], 4), "retention": round(ret, 4),
                "base": round(rb[k], 4), "rand": round(rr[k], 4),
            }
            rows.append(row)
            print(f"  {k:26s} AUROC={re_[k]:.4f}  ret={ret:+.4f}  (base={rb[k]:.4f}, rand={rr[k]:.4f})", flush=True)

    out_csv = HERE / "results" / f"FULLROW_VERIFY_{args.tag}.csv"
    pd.DataFrame(rows).to_csv(out_csv, index=False)
    print(f"\nwrote {out_csv}", flush=True)


if __name__ == "__main__":
    main()
