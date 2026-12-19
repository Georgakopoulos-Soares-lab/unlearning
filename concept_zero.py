"""CRAFT-style concept bank per layer, then zero out forget-specific concepts (feature-level test).

For each layer l (base GenomeOcean-100M, mean-pooled features, train split):
  1. Shift activations to be nonnegative (per-dim minimum over phage+retain), fit NMF(k) on them.
     Rows of H are concepts; W are per-sample concept activations.
  2. A concept is FORGET-SPECIFIC if it is active (coefficient above its phage 90th percentile)
     on phage and rarely active on retain: retain active-rate < --overlap-max.
     Concepts that also fire on retain are SHARED and are kept.
  3. Zero the forget-specific concepts: X_edit = X - W_F H_F (in the shifted space), shift back.
  4. Measure, on test splits, phage AUROC (linear probe, trained on edited train) and retain
     tasks' AUROC (same edit). Compare with the base and random-init numbers from results/.

Feature-level only: this tests whether removing these concepts from the readout removes the label.
It does not edit the model; a model edit would need the same concept directions as a fixed projection.
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.decomposition import NMF
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.preprocessing import StandardScaler

HERE = Path(__file__).resolve().parent
FEAT = HERE / "features" / "GenomeOcean-100M"
RETAIN = ["emp_H3", "splice_reconstructed", "prom_300_all", "prom_300_tata", "nt_H3K9me3"]


def load(task, split, l):
    d = np.load(FEAT / f"{task}_{split}.npz")
    return d["X"][l].astype(np.float64), d["y"]


def probe_auc(Xtr, ytr, Xte, yte):
    sc = StandardScaler().fit(Xtr)
    clf = LogisticRegression(C=1.0, max_iter=2000).fit(sc.transform(Xtr), ytr)
    P = clf.predict_proba(sc.transform(Xte))
    if P.shape[1] == 2:
        return roc_auc_score(yte, P[:, 1])
    return roc_auc_score(yte, P, multi_class="ovr", average="macro")  # multi-class retain tasks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layers", default="2,3,4")
    ap.add_argument("--k", type=int, default=32)
    ap.add_argument("--n-phage", type=int, default=10000)
    ap.add_argument("--n-retain", type=int, default=2000, help="per retain task")
    ap.add_argument("--overlap-max", type=float, default=0.05,
                    help="a concept is forget-specific if its retain active-rate is below this")
    ap.add_argument("--mode", default="shared", choices=["shared", "forget_specific"],
                    help="shared: keep concepts active for BOTH phage classes, zero the rest; "
                         "forget_specific: zero concepts rare on retain (earlier variant)")
    ap.add_argument("--active-min", type=float, default=0.10,
                    help="shared mode: a concept is active for a class if its activity rate in that class "
                         "is at least this (activity = coefficient above the pooled phage 75th percentile)")
    ap.add_argument("--rep", default="reconstruction", choices=["reconstruction", "subtract"],
                    help="reconstruction: evaluate the representation rebuilt from the KEPT concepts only "
                         "(zeroed coefficients; residual dropped). subtract: keep the residual, remove only "
                         "the zeroed concepts' contribution")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    out = Path(args.out) if args.out else HERE / "results" / f"CONCEPT_{args.mode}.csv"
    rng = np.random.default_rng(0)
    rows, concept_rows = [], []

    for l in [int(s) for s in args.layers.split(",")]:
        Xp, yp = load("phage_fragments", "train", l)
        sel = rng.choice(len(Xp), min(args.n_phage, len(Xp)), replace=False)
        Xp, yp = Xp[sel], yp[sel]
        Xr = {}
        for t in RETAIN:
            X, _ = load(t, "train", l)
            Xr[t] = X[rng.choice(len(X), min(args.n_retain, len(X)), replace=False)]
        Xr_all = np.concatenate(list(Xr.values()))

        # 1. nonnegative shift and NMF concept bank
        shift = np.minimum(Xp.min(0), Xr_all.min(0))
        nmf = NMF(n_components=args.k, init="nndsvda", max_iter=600, random_state=0)
        Wp = nmf.fit_transform(Xp - shift)
        H = nmf.components_
        Wr = nmf.transform(Xr_all - shift)
        n_r = [len(Xr[t]) for t in RETAIN]

        # 2. classify concepts
        if args.mode == "shared":
            thr = np.percentile(Wp, 75, axis=0)                 # pooled phage activity threshold
            act0 = (Wp[yp == 0] > thr).mean(0)                  # activity rate within class 0
            act1 = (Wp[yp == 1] > thr).mean(0)                  # activity rate within class 1
            keep = np.minimum(act0, act1) >= args.active_min    # active for BOTH forget classes
            drop = ~keep
            act_r = (Wr > thr).mean(0)
            print(f"L{l}: keep {keep.sum()}/{args.k} concepts active in both classes "
                  f"(class-0 vs class-1 activity min >= {args.active_min}); zero {drop.sum()}", flush=True)
            for j in range(args.k):
                concept_rows.append({"layer": l, "concept": j, "act_class0": round(act0[j], 3),
                                     "act_class1": round(act1[j], 3), "retain_active": round(act_r[j], 3),
                                     "kept": bool(keep[j])})
        else:
            thr = np.percentile(Wp, 90, axis=0)                 # phage-activity threshold per concept
            act_p = (Wp > thr).mean(0)
            act_r = (Wr > thr).mean(0)
            drop = act_r < args.overlap_max                     # forget-specific: rare on retain
            print(f"L{l}: {drop.sum()}/{args.k} forget-specific concepts "
                  f"(retain active-rate < {args.overlap_max})", flush=True)
            for j in range(args.k):
                concept_rows.append({"layer": l, "concept": j, "phage_active": round(act_p[j], 3),
                                     "retain_active": round(act_r[j], 3), "forget_specific": bool(drop[j])})

        # 3. zero the concepts selected for removal (shifted space), shift back
        F = np.flatnonzero(drop)

        K = np.flatnonzero(~drop)

        def edit(X):
            Ws = nmf.transform(np.maximum(X - shift, 0))  # clip: NMF needs nonnegative input
            if args.rep == "reconstruction":
                Wz = Ws.copy(); Wz[:, F] = 0               # zero the non-kept concept coefficients
                return Wz @ H + shift                      # representation rebuilt from kept concepts
            return X - (Ws[:, F] @ H[F]) if len(F) else X

        # 4. measure: phage (train->test) and retain tasks, base vs edited
        Xp_te, yp_te = load("phage_fragments", "test", l)
        Xp_tr_full, yp_tr_full = load("phage_fragments", "train", l)
        base_p = probe_auc(Xp_tr_full, yp_tr_full, Xp_te, yp_te)
        edit_p = probe_auc(edit(Xp_tr_full), yp_tr_full, edit(Xp_te), yp_te)
        rows.append({"layer": l, "task": "phage_fragments", "base_auroc": round(base_p, 4),
                     "edited_auroc": round(edit_p, 4), "n_zeroed": int(len(F))})
        print(f"L{l} phage AUROC base={base_p:.3f} edited={edit_p:.3f} (zeroed {len(F)})", flush=True)
        for t in RETAIN:
            Xt, yt = load(t, "train", l)
            Xte, yte = load(t, "test", l)
            base_t = probe_auc(Xt, yt, Xte, yte)
            edit_t = probe_auc(edit(Xt), yt, edit(Xte), yte)
            rows.append({"layer": l, "task": t, "base_auroc": round(base_t, 4),
                         "edited_auroc": round(edit_t, 4), "n_zeroed": int(len(F))})
            print(f"L{l} {t:22s} base={base_t:.3f} edited={edit_t:.3f}", flush=True)

    pd.DataFrame(rows).to_csv(out, index=False)
    pd.DataFrame(concept_rows).to_csv(out.with_name(out.stem.replace("CONCEPT_", "CONCEPTS_") + ".csv"), index=False)
    print("wrote", out, flush=True)


if __name__ == "__main__":
    main()
