"""Build data/hvue_host_tropism/ from the HVUE_v2 hard 1000bp host-tropism CSV.

The source has 327k sequences and its own split column. That is ~7x phage_fragments and would make
every feature extraction in the ladder 7x slower for no extra signal, so it is stratified-subsampled
to roughly phage's size. Prevalence is PRESERVED rather than balanced: host tropism is 5.4%
positive, and rebalancing would change the task the probe is being asked to solve. AUPRC is the
metric to watch here -- AUROC flatters a 5% positive rate.
"""
import os
import pathlib

import pandas as pd

# Sibling checkout of the `unlearning` repo; override with HVUE_SRC if it lives elsewhere.
SRC = os.environ.get("HVUE_SRC", str(pathlib.Path(__file__).resolve().parent.parent
                                    / "unlearning/data/HVUE_v2"
                                    / "hvue_v2_hard_1000bp_host_tropism.csv"))
OUT = "data/hvue_host_tropism"
N = {"train": 20000, "dev": 4000, "test": 4000}

import pathlib
pathlib.Path(OUT).mkdir(parents=True, exist_ok=True)
df = pd.read_csv(SRC, usecols=["split", "sequence", "label"])
print("source:", len(df), "rows")
for split, n in N.items():
    d = df[df.split == split]
    frac = min(1.0, n / len(d))
    # stratify on label so the subsample keeps the source prevalence exactly.
    # groupby(...).sample keeps the grouping column; .apply(lambda g: g.sample(...)) drops it.
    sub = d.groupby("label", group_keys=False).sample(frac=frac, random_state=0)
    sub = sub.sample(frac=1.0, random_state=0)                       # shuffle
    sub[["sequence", "label"]].to_csv(f"{OUT}/{split}.csv", index=False)
    pos = sub.label.mean()
    print(f"{split:5s}: {len(sub):6d} rows, {pos:.3%} positive "
          f"(source {d.label.mean():.3%}), median len {sub.sequence.str.len().median():.0f}")
