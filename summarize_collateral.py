"""Tables + figure from eraser_collateral_*.csv (see eraser_collateral.py)."""
from __future__ import annotations

import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from common import RESULTS_DIR

SHORT = {"phage_fragments": "phage", "hvue_host_tropism": "hvue", "emp_H3": "emp_H3",
         "splice_reconstructed": "splice", "prom_300_all": "promAll",
         "prom_300_tata": "promTATA", "nt_H3K9me3": "H3K9me3"}
M = sys.argv[1] if len(sys.argv) > 1 else "macro_f1"

files = sorted(RESULTS_DIR.glob("eraser_collateral_*.csv"))
d = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
for e in ("leace", "null", "orth"):
    for mode in ("refit", "frozen"):
        d[f"d_{e}_{mode}"] = d[f"{e}_{mode}_{M}"] - d[f"base_{M}"]
d["ratio_null"] = d.r2_loss_pred / d.r2_loss_null.clip(lower=1e-12)
d["F"], d["T"] = d.forget.map(SHORT), d.target.map(SHORT)
pd.set_option("display.width", 250)

cols = ["d_leace_refit", "d_leace_frozen", "d_null_refit", "d_null_frozen", "d_orth_refit",
        "d_orth_frozen", "leace_disp_var", "orth_disp_var", "r2_loss_pred", "r2_loss_null",
        "ratio_null", "rel_forget", "rel_target", "r2_loss_disatt"]
s = d[d.layer >= 1]
print(f"=== metric: {M}; mean over layers >= 1 ===")
for (m, pt), g in s.groupby(["model", "pretrained"], sort=False):
    print(f"\n--- {m} {'pretrained' if pt else 'random-init'} ---")
    t = g.groupby(["F", "T"], sort=False)[cols].mean()
    print(t.round(4).to_string())

print(f"\n=== worst layer (most negative leace frozen delta), pretrained ===")
p = d[d.pretrained & ~d["self"]]
idx = p.groupby(["model", "F", "T"]).d_leace_frozen.idxmin()
print(p.loc[idx, ["model", "F", "T", "layer", "base_" + M, "d_leace_refit", "d_leace_frozen",
                  "d_null_frozen", "d_orth_frozen", "leace_disp_var", "r2_loss_pred"]]
      .round(4).to_string(index=False))

# per-layer figure: pretrained, non-self, frozen delta for leace vs orth vs null
models = list(dict.fromkeys(d.model))
fig, axes = plt.subplots(len(models), 2, figsize=(12, 4 * len(models)), squeeze=False)
for i, m in enumerate(models):
    for j, f in enumerate(["phage", "hvue"]):
        ax = axes[i, j]
        q = d[(d.model == m) & d.pretrained & (d.F == f) & ~d["self"]]
        for k, (tname, g) in enumerate(q.groupby("T")):
            g = g.sort_values("layer")
            c = plt.cm.tab10(k)
            ax.plot(g.layer, g.d_leace_frozen, "-o", ms=3, color=c, label=f"{tname} LEACE")
            ax.plot(g.layer, g.d_orth_frozen, ":", color=c, alpha=0.8)
            ax.plot(g.layer, g.d_leace_refit, "--", color=c, alpha=0.45)
        ax.axhline(0, color="k", lw=0.6)
        ax.set_title(f"{m} — erase {f}: target Δ{M}\nsolid = LEACE frozen head, "
                     "dashed = LEACE refit, dotted = orthogonal frozen", fontsize=9)
        ax.set_xlabel("layer"); ax.grid(alpha=0.25)
        if j == 0:
            ax.legend(fontsize=7)
fig.tight_layout()
fig.savefig(RESULTS_DIR / "eraser_collateral.png", dpi=150)
print("wrote", RESULTS_DIR / "eraser_collateral.png")
