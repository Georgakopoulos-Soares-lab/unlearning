"""Build data/hvue_big/ -- the same HVUE_v2 host-tropism task as hvue_host_tropism, but large
enough to ESTIMATE A DIRECTION rather than merely probe one.

WHY A NEW TASK DIR AND NOT AN EDIT IN PLACE. Overwriting data/hvue_host_tropism/ would silently
invalidate every cached feature, probe CSV and scorecard row built from it (rel_hv, the hv_sum
ladder, the k=1..128 subspace sweep). Those stay valid and directly comparable this way.

WHY BIGGER AT ALL. prep_hvue.py subsampled 327,002 source rows to 28,000, reasoning that the
extra rows bought "no extra signal". That is true of PROBE accuracy and false of DIRECTION
estimation. Measured on cached base features, two disjoint LEACE fits of the rank-1 erasure
direction agree at |cos|:

    rows/fit   phage (50% pos)   hvue (5.4% pos)
       4000      0.293             0.145
       8000      0.556             0.292

rel_hv fit at --n 8000, i.e. ~429 positives and |cos| ~0.29 -- two honest estimates of "the"
hvue direction sat ~73 degrees apart. That is exactly what its --min-gain guard reported when it
rejected 10 of 12 layers on dev moves of +/-0.005: round 2's direction was not round 1's.

PREVALENCE IS PRESERVED, as in prep_hvue.py: 5.4% is the task, and rebalancing would change the
question the probe is asked and break comparability with every existing hvue number.

SIZES. train 120000 (~6400 positives, ~15x rel_hv's fit) -- regedit reads train rows directly, and
--fit-outside-scorer draws its fit set from the 100000 rows OUTSIDE the scorer's stratified 20000,
so the eraser gets many positives while the scored rows stay exactly the cached ones. dev and
test go to 20000 each, which matters on its own: the current test split holds 141 positives, and
every hvue AUROC we have reported rests on that.
"""
import os
import pathlib

import pandas as pd

SRC = os.environ.get("HVUE_SRC", str(pathlib.Path(__file__).resolve().parent.parent
                                     / "unlearning/data/HVUE_v2"
                                     / "hvue_v2_hard_1000bp_host_tropism.csv"))
OUT = "data/hvue_big"
N = {"train": 120000, "dev": 20000, "test": 20000}

pathlib.Path(OUT).mkdir(parents=True, exist_ok=True)
df = pd.read_csv(SRC, usecols=["split", "sequence", "label"])
print("source:", len(df), "rows,", int(df.label.sum()), "positives", flush=True)
for split, n in N.items():
    d = df[df.split == split]
    frac = min(1.0, n / len(d))
    sub = d.groupby("label", group_keys=False).sample(frac=frac, random_state=0)
    sub = sub.sample(frac=1.0, random_state=0)
    sub[["sequence", "label"]].to_csv(f"{OUT}/{split}.csv", index=False)
    print(f"{split:5s}: {len(sub):7d} rows, {int(sub.label.sum()):6d} positive "
          f"({sub.label.mean():.3%}; source {d.label.mean():.3%}), "
          f"median len {sub.sequence.str.len().median():.0f}", flush=True)
