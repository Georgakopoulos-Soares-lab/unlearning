"""Linear-probe every layer on every task for one or more feature tags (no erasure).

Writes results/probe_<tag>.csv and results/PROBE_AUROC.md (layer x task AUROC tables,
one per tag, plus pretrained - random-init difference tables when both are present).

Usage:
    python probe_layers.py --tags GenomeOcean-100M GenomeOcean-100M_randinit_s0
"""
from __future__ import annotations

import argparse
import csv
import time

import numpy as np
import pandas as pd

from common import FORGET_TASKS, RESULTS_DIR, RETAIN_TASKS, feat_path, linear_probe, load_features

METRICS = ["acc", "macro_f1", "mcc", "auroc", "auprc"]


def probe_tag(tag: str, tasks: list[str], overwrite: bool = False) -> pd.DataFrame:
    out = RESULTS_DIR / f"probe_{tag}.csv"
    if out.exists() and not overwrite:
        df = pd.read_csv(out)
        if set(tasks) <= set(df.task):
            print(f"[probe] {tag}: reusing {out.name}", flush=True)
            return df[df.task.isin(tasks)]
    rows = []
    for task in tasks:
        if not feat_path(tag, task, "test").exists():
            print(f"[probe] {tag}: no features for {task}, skipping", flush=True)
            continue
        D = load_features(tag, task)
        layers = np.load(feat_path(tag, task, "train"))["layers"]
        t0 = time.time()
        for li, layer in enumerate(layers):
            X = {s: D[s][0][li].astype(np.float32) for s in D}
            y = {s: D[s][1] for s in D}
            dv, te, l2 = linear_probe(X["train"], y["train"], X["dev"], y["dev"], X["test"], y["test"])
            rows.append({"model": tag, "task": task, "layer": int(layer), "l2": l2,
                         "dev_auroc": dv["auroc"], **{k: te[k] for k in METRICS}})
        aur = " ".join(f"{r['auroc']:.3f}" for r in rows if r["task"] == task)
        print(f"[probe] {tag} {task}: {aur}  ({time.time() - t0:.0f}s)", flush=True)
        with out.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    return pd.DataFrame(rows)


def table(piv: pd.DataFrame, signed: bool = False) -> list[str]:
    fmt = (lambda v: f"{v:+.3f}") if signed else (lambda v: f"{v:.3f}")
    lines = ["| layer | " + " | ".join(piv.columns) + " |", "|" + "---|" * (len(piv.columns) + 1)]
    for l in piv.index:
        lines.append("| " + " | ".join([str(l)] + [fmt(v) for v in piv.loc[l]]) + " |")
    best = ["**best (layer)**"] + [f"**{piv[c].max():.3f}** (L{int(piv[c].idxmax())})" for c in piv.columns] \
        if not signed else None
    if best:
        lines.append("| " + " | ".join(best) + " |")
    return lines


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tags", nargs="+", required=True)
    ap.add_argument("--tasks", nargs="*", default=FORGET_TASKS + RETAIN_TASKS)
    ap.add_argument("--out", default="PROBE_AUROC.md", help="markdown file name under results/")
    ap.add_argument("--overwrite", action="store_true", help="re-probe even if results/probe_<tag>.csv exists")
    args = ap.parse_args()
    from common import record_provenance      # every invocation, every hyperparameter
    record_provenance("probe_layers.py", args)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    df = pd.concat([probe_tag(t, args.tasks, args.overwrite) for t in args.tags], ignore_index=True)
    md = ["# Per-layer linear-probe test AUROC", "",
          "Frozen mean-pooled features, L2 logistic regression (L2 picked on dev macro-F1). "
          "Layer 0 = token embeddings; layer i = output of block i (last has final RMSNorm). "
          "splice_reconstructed is 3-class (macro one-vs-rest AUROC).", ""]
    pivs = {}
    for tag in args.tags:
        piv = df[df.model == tag].pivot(index="layer", columns="task", values="auroc")
        piv = piv[[t for t in args.tasks if t in piv.columns]]
        pivs[tag] = piv
        md += [f"## {tag}", ""] + table(piv) + [""]
    for tag in args.tags:
        if "_randinit" in tag:
            pre = tag.split("_randinit")[0]
            if pre in pivs:
                md += [f"## {pre} minus {tag} (pretraining gain)", ""] + table(pivs[pre] - pivs[tag], signed=True) + [""]
    if len(args.tags) == 2 and not any("_randinit" in t for t in args.tags):
        a, b = args.tags
        md += [f"## {b} minus {a}", ""] + table(pivs[b] - pivs[a], signed=True) + [""]
    (RESULTS_DIR / args.out).write_text("\n".join(md))
    print(f"wrote {RESULTS_DIR / args.out}", flush=True)


if __name__ == "__main__":
    main()
