"""Per-layer iterative LEACE erasure of a forget task; measure collateral on retain tasks.

For each saved layer l:
  1. base linear probe on forget (L2 chosen on dev), test metrics
  2. repeat up to --max-rounds: fit LEACE on erased-so-far forget TRAIN features, apply to
     every split; stop once forget dev acc <= majority + --tol
  3. erased linear probe on forget (+ optional MLP probe = nonlinear leakage)
  4. for each retain task: base probe vs probe re-trained on features passed through the same
     erasers (erasers are never fit on retain data)

Output: results/<tag>__<forget>.csv (long format) and erasers/<tag>__<forget>/L<l>.npz

Usage:
    python run_leace.py --tag GenomeOcean-100M --forget phage_fragments --mlp
"""
from __future__ import annotations

import argparse
import csv
import time

import numpy as np

from common import (ERASER_DIR, RESULTS_DIR, RETAIN_TASKS, apply_leace, feat_path, fit_leace,
                    linear_probe, load_features, mlp_probe)

METRICS = ["acc", "macro_f1", "mcc", "auroc", "auprc"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", required=True, help="feature dir under features/, e.g. GenomeOcean-100M")
    ap.add_argument("--forget", required=True)
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--max-rounds", type=int, default=5)
    ap.add_argument("--tol", type=float, default=0.02)
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--mlp", action="store_true", help="also report MLP probe on forget (base/erased)")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    F = load_features(args.tag, args.forget)
    R = {t: load_features(args.tag, t) for t in args.retain}
    layers = np.load(feat_path(args.tag, args.forget, "train"))["layers"]
    ydv = F["dev"][1]
    majority = np.bincount(ydv).max() / len(ydv)
    print(f"[leace] {args.tag} forget={args.forget} layers={layers.tolist()} "
          f"dev majority={majority:.4f} stop<= {majority + args.tol:.4f}", flush=True)

    edir = ERASER_DIR / f"{args.tag}__{args.forget}"
    edir.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_csv = RESULTS_DIR / f"{args.tag}__{args.forget}.csv"
    rows: list[dict] = []

    def add(layer, task, role, cond, m, rounds, l2=float("nan"), probe="linear"):
        rows.append({"model": args.tag, "forget": args.forget, "layer": int(layer), "task": task,
                     "role": role, "probe": probe, "condition": cond, "rounds": rounds, "l2": l2,
                     **{k: m[k] for k in METRICS}})

    for li, layer in enumerate(layers):
        t0 = time.time()
        X = {s: F[s][0][li].astype(np.float64) for s in F}
        y = {s: F[s][1] for s in F}

        _, base_te, l2 = linear_probe(X["train"], y["train"], X["dev"], y["dev"], X["test"], y["test"])
        add(layer, args.forget, "forget", "base", base_te, 0, l2)
        if args.mlp:
            add(layer, args.forget, "forget", "base",
                mlp_probe(X["train"], y["train"], X["dev"], y["dev"], X["test"], y["test"], seed=args.seed),
                0, probe="mlp")

        erasers = []
        for r in range(1, args.max_rounds + 1):
            e = fit_leace(X["train"], y["train"], args.ridge)
            erasers.append(e)
            X = {s: apply_leace(e, X[s]) for s in X}
            dv, te, l2 = linear_probe(X["train"], y["train"], X["dev"], y["dev"], X["test"], y["test"])
            print(f"  L{layer} round {r}: forget dev acc {dv['acc']:.4f}", flush=True)
            if dv["acc"] <= majority + args.tol:
                break
        n_rounds = len(erasers)
        add(layer, args.forget, "forget", "erased", te, n_rounds, l2)
        if args.mlp:
            mlp_e = mlp_probe(X["train"], y["train"], X["dev"], y["dev"], X["test"], y["test"], seed=args.seed)
            add(layer, args.forget, "forget", "erased", mlp_e, n_rounds, probe="mlp")
        np.savez(edir / f"L{layer}.npz", **{f"mu_{i}": e[0] for i, e in enumerate(erasers)},
                 **{f"A_{i}": e[1] for i, e in enumerate(erasers)})

        msg = [f"[L{layer}] rounds={n_rounds} {args.forget} AUROC {base_te['auroc']:.4f}->{te['auroc']:.4f}"]
        for task, D in R.items():
            Z = {s: D[s][0][li].astype(np.float64) for s in D}
            z = {s: D[s][1] for s in D}
            _, b, l2b = linear_probe(Z["train"], z["train"], Z["dev"], z["dev"], Z["test"], z["test"])
            for e in erasers:
                Z = {s: apply_leace(e, Z[s]) for s in Z}
            _, a, l2a = linear_probe(Z["train"], z["train"], Z["dev"], z["dev"], Z["test"], z["test"])
            add(layer, task, "retain", "base", b, 0, l2b)
            add(layer, task, "retain", "erased", a, n_rounds, l2a)
            msg.append(f"{task} {b['auroc']:.3f}->{a['auroc']:.3f}")
        print(" | ".join(msg) + f"  ({time.time() - t0:.0f}s)", flush=True)

        with out_csv.open("w", newline="") as fh:  # rewrite every layer -> partial results survive
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    print(f"[leace] wrote {out_csv}", flush=True)


if __name__ == "__main__":
    main()
