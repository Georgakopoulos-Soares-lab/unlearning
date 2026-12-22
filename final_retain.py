"""Final retain check: score every layer of a finished ladder model against the base and random-init references.
Uses the same rows, standardization recipe and probes as the loop (reference_scores in iterative_mlp.py).
Dev is scored for every layer; test is read once per layer at the end. Writes results/FINAL_RETAIN_{tag}.csv."""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
from iterative_mlp import reference_scores, BASE_FEAT, RAND_FEAT, RETAIN
HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--features", required=True, help="feature folder of the final model")
ap.add_argument("--tag", required=True)
ap.add_argument("--layers", default="1,2,3,4,5,6,7,8,9,10,11,12")
args = ap.parse_args()
rng = np.random.default_rng(0)
n = 20000
sel = rng.choice(n, n, replace=False)           # same draw as iterative_mlp.py (sel)
ret_idx = {}
for t in RETAIN:
    m = len(np.load(BASE_FEAT / f"{t}_train.npz")["y"])
    ret_idx[t] = rng.choice(m, min(8000, m), replace=False)
FINAL = Path(args.features)
rows = []
for L in [int(x) for x in args.layers.split(",")]:
    row = {"layer": L}
    for sp in ["dev", "test"]:
        refs = {"base": reference_scores(BASE_FEAT, L, sel, ret_idx, sp),
                "rand": reference_scores(RAND_FEAT, L, sel, ret_idx, sp)}
        fin = reference_scores(FINAL, L, sel, ret_idx, sp)
        for k in fin:
            b, r, x = refs["base"][k], refs["rand"][k], fin[k]
            row[f"{k}_{sp}_retention"] = round((x - r) / (b - r), 4)
    rows.append(row)
    print(row, flush=True)
out = HERE / "results" / f"FINAL_RETAIN_{args.tag}.csv"
pd.DataFrame(rows).to_csv(out, index=False)
print("wrote", out, flush=True)
