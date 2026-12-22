"""Dev-only evaluation of an edited model at one layer: phage MLP (loop recipe), phage linear, and the five retain
tasks (linear), each as retention against the base and random-init references. Test is NOT read here."""
import argparse
from pathlib import Path
import numpy as np
from iterative_mlp import reference_scores, BASE_FEAT, RAND_FEAT, RETAIN

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--features", required=True)
ap.add_argument("--layer", type=int, default=1)
args = ap.parse_args()
L = args.layer
rng = np.random.default_rng(0)
sel = rng.choice(20000, 20000, replace=False)
ret_idx = {}
for t in RETAIN:
    m = len(np.load(BASE_FEAT / f"{t}_train.npz")["y"])
    ret_idx[t] = rng.choice(m, min(8000, m), replace=False)
REF = {"base": reference_scores(BASE_FEAT, L, sel, ret_idx, "dev"),
       "rand": reference_scores(RAND_FEAT, L, sel, ret_idx, "dev")}
X = reference_scores(Path(args.features), L, sel, ret_idx, "dev")
out = {}
for k in X:
    b, r = REF["base"][k], REF["rand"][k]
    out[k] = round((X[k] - r) / (b - r), 4)
    print(f"{k}: AUROC {X[k]:.4f} retention {out[k]:.4f} (base {b:.4f}, rand {r:.4f})", flush=True)
