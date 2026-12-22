"""Strong DEV-only evaluation for an extracted feature directory at one layer.

Evaluates:
  - Phage: linear probe + 3 fresh nonlinear attackers (mlp256, mlp512, mlp2l) with different seeds.
  - Retain (5 tasks): BOTH linear and fresh 256-unit MLP probes.
Reports AUROC and retention = (run - randinit) / (base - randinit) using the same rows & standardization.
Never reads the test split.
"""
import argparse
from pathlib import Path
import numpy as np
from sklearn.metrics import roc_auc_score

from common import RETAIN_TASKS
from train_task_anchored import BASE_FEAT, RAND_FEAT, fit_linear_torch, fit_probe_on_features, linear_auroc

HERE = Path(__file__).resolve().parent


def load_xy(folder: Path, task: str, split: str, layer: int):
    d = np.load(folder / f"{task}_{split}.npz")
    return d["X"][layer].astype(np.float32), d["y"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--features", required=True)
    ap.add_argument("--layer", type=int, default=4)
    ap.add_argument("--n-train", type=int, default=20000)
    ap.add_argument("--n-retain", type=int, default=8000)
    args = ap.parse_args()
    L = args.layer
    rng = np.random.default_rng(0)
    dev = "cuda"

    b_tr, by_tr = load_xy(BASE_FEAT, "phage_fragments", "train", L)
    sel = rng.choice(len(b_tr), min(args.n_train, len(b_tr)), replace=False)
    ret_idx = {}
    for t in RETAIN_TASKS:
        m = len(np.load(BASE_FEAT / f"{t}_train.npz")["y"])
        ret_idx[t] = rng.choice(m, min(args.n_retain, m), replace=False)

    def eval_folder(folder: Path, label: str):
        p_tr, py_tr = load_xy(folder, "phage_fragments", "train", L)
        p_dv, py_dv = load_xy(folder, "phage_fragments", "dev", L)
        p_tr, py_tr = p_tr[sel], py_tr[sel]
        mu, sd = p_tr.mean(0), p_tr.std(0) + 1e-6
        Z = lambda X: (X - mu) / sd
        Zp_tr, Zp_dv = Z(p_tr), Z(p_dv)

        res = {}
        lin, _ = fit_linear_torch(Zp_tr, py_tr, dev=dev)
        res["phage_lin"] = float(roc_auc_score(py_dv, lin.weight[1].cpu().numpy() @ Zp_dv.T + lin.bias[1].item()))
        for k, sd_i in [("mlp256", 11), ("mlp512", 22), ("mlp2l", 33)]:
            _, a = fit_probe_on_features(Zp_tr, py_tr, Zp_dv, py_dv, kind=k, epochs=40, seed=sd_i, dev=dev)
            res[f"phage_{k}"] = float(a)

        for t in RETAIN_TASKS:
            r_tr, ry_tr = load_xy(folder, t, "train", L)
            r_dv, ry_dv = load_xy(folder, t, "dev", L)
            Zr_tr, Zr_dv = Z(r_tr[ret_idx[t]]), Z(r_dv)
            l_t, _ = fit_linear_torch(Zr_tr, ry_tr[ret_idx[t]], dev=dev)
            res[f"{t}_lin"] = linear_auroc(l_t, Zr_dv, ry_dv, dev=dev)
            _, am = fit_probe_on_features(Zr_tr, ry_tr[ret_idx[t]], Zr_dv, ry_dv, kind="mlp256", epochs=35, seed=11, dev=dev)
            res[f"{t}_mlp"] = float(am)
        print(f"[done] {label}", flush=True)
        return res

    base = eval_folder(BASE_FEAT, "base")
    rand = eval_folder(RAND_FEAT, "rand")
    cur = eval_folder(Path(args.features), args.features)

    print(f"\n=== Strong DEV eval: {args.features} @ L{L} ===")
    for k in cur:
        ret = (cur[k] - rand[k]) / (base[k] - rand[k])
        print(f"  {k:28s} AUROC={cur[k]:.4f}  ret={ret:+.4f}  (base={base[k]:.4f}, rand={rand[k]:.4f})", flush=True)


if __name__ == "__main__":
    main()
