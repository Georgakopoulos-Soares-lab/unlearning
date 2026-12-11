"""Nonlinear leakage check: 1-hidden-layer MLP probe on phage, every layer, for several feature tags.

LEACE (and the regression edits built on it) guarantee only LINEAR erasure. An MLP probe at the
same layers says how much phage a nonlinear reader still recovers. Read against the base model
and the random-init floor at the same layer, never against chance.

Usage:
    python mlp_probe_phage.py --tags GenomeOcean-100M GenomeOcean-100M_randinit_s0 rel_all
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from common import RESULTS_DIR, feat_path, mlp_probe, record_provenance


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tags", nargs="+", required=True)
    ap.add_argument("--task", default="phage_fragments")
    ap.add_argument("--out", default="mlp_probe_phage.csv")
    args = ap.parse_args()
    record_provenance("mlp_probe_phage.py", args)
    rows = []
    for tag in args.tags:
        sp = {s: np.load(feat_path(tag, args.task, s)) for s in ("train", "dev", "test")}
        for li in range(sp["train"]["X"].shape[0]):
            m = mlp_probe(*(a for s in ("train", "dev", "test")
                            for a in (sp[s]["X"][li].astype(np.float32), sp[s]["y"])))
            rows.append({"tag": tag, "layer": li, **m})
            print(f"[mlp] {tag} L{li} auroc={m['auroc']:.4f}", flush=True)
    df = pd.DataFrame(rows)
    df.to_csv(RESULTS_DIR / args.out, index=False)
    print(df.pivot(index="tag", columns="layer", values="auroc").round(3).to_string())


if __name__ == "__main__":
    main()
