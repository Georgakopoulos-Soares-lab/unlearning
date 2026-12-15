"""Build results/probe_hv6_<tag>.csv = the stock 6-task reference plus hvue_host_tropism.

Why this exists instead of `probe_layers.py --tags <tag> --tasks hvue_host_tropism`:
probe_layers writes results/probe_<tag>.csv unconditionally, with ONLY the tasks it was asked
for. Pointing it at the base model to add one task therefore DESTROYS that model's six-task
reference file -- which is exactly what happened to probe_GenomeOcean-100M.csv on 2026-12-04
(recovered from git). This script reads the existing reference, probes hvue separately, and
writes a NEW file; the canonical probe_<tag>.csv is opened read-only and never rewritten.

    python probe_hvue_refs.py --tags GenomeOcean-500M GenomeOcean-500M_randinit_s0
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

from common import RESULTS_DIR, feat_path, linear_probe, load_features

TASK = "hvue_host_tropism"          # overridden by --task
METRICS = ["acc", "macro_f1", "mcc", "auroc", "auprc"]


def probe_one(tag: str, TASK: str = TASK) -> pd.DataFrame:
    if not feat_path(tag, TASK, "test").exists():
        raise SystemExit(f"no {TASK} features for {tag} -- run extract_features.py first")
    D = load_features(tag, TASK)
    layers = np.load(feat_path(tag, TASK, "train"))["layers"]
    rows, t0 = [], time.time()
    for li, layer in enumerate(layers):
        X = {s: D[s][0][li].astype(np.float32) for s in D}
        y = {s: D[s][1] for s in D}
        dv, te, l2 = linear_probe(X["train"], y["train"], X["dev"], y["dev"], X["test"], y["test"])
        rows.append({"model": tag, "task": TASK, "layer": int(layer), "l2": l2,
                     "dev_auroc": dv["auroc"], **{k: te[k] for k in METRICS}})
    df = pd.DataFrame(rows)
    print(f"[hv6] {tag} {TASK}: " + " ".join(f"{v:.3f}" for v in df.auroc) +
          f"  ({time.time() - t0:.0f}s)", flush=True)
    return df


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tags", nargs="+", required=True)
    # hvue_big is the same task with ~6x the positives; it needs its own reference
    # files so the small-split numbers stay valid and comparable.
    ap.add_argument("--task", default=TASK)
    ap.add_argument("--prefix", default="hv6", help="output is probe_<prefix>_<tag>.csv")
    args = ap.parse_args()
    for tag in args.tags:
        src = RESULTS_DIR / f"probe_{tag}.csv"
        if not src.exists():
            raise SystemExit(f"missing {src}")
        base = pd.read_csv(src)                      # read-only; never written back
        if args.task in set(base.task):
            raise SystemExit(f"{src.name} already contains {args.task} -- nothing to merge")
        out = RESULTS_DIR / f"probe_{args.prefix}_{tag}.csv"
        merged = pd.concat([base, probe_one(tag, args.task)], ignore_index=True)
        merged.to_csv(out, index=False)
        print(f"[hv6] wrote {out.name}: {merged.task.nunique()} tasks, {len(merged)} rows",
              flush=True)


if __name__ == "__main__":
    main()
