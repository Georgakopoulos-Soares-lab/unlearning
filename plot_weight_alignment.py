"""Figures for the weight-space alignment analysis."""
from __future__ import annotations

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from common import RESULTS_DIR

SHORT = {"emp_H3": "emp_H3", "splice_reconstructed": "splice", "prom_300_all": "promAll",
         "prom_300_tata": "promTATA", "nt_H3K9me3": "H3K9me3"}

fig, axes = plt.subplots(1, 3, figsize=(16, 4.4))

# ---- panel 1: how big is the fold's weight perturbation -----------------------------------
b = pd.read_csv(RESULTS_DIR / "weight_fold_damage.csv")
b = b[b.pretrained]
ax = axes[0]
for f, c in (("phage_fragments", "tab:blue"), ("hvue_host_tropism", "tab:orange")):
    q = b[b.forget == f].groupby("eraser_layer").rho.agg(["mean", "std"])
    ax.errorbar(q.index, q["mean"], yerr=q["std"], marker="o", ms=4, lw=1.8, capsize=3,
                color=c, label="phage" if "phage" in f else "hvue")
ax.axhline(np.sqrt(1 / 768), ls="--", color="0.3", lw=1.5)
ax.annotate("orthogonal rank-1 projector\n$\\sqrt{1/d}$ = 0.036", (6, 0.045), fontsize=8,
            color="0.3")
ax.set_xlabel("eraser depth $\\ell$")
ax.set_ylabel(r"$\rho = \|PW\|_F / \|W\|_F$")
ax.set_title("The fold rewrites 28–63% of every tensor\nto remove ONE direction", fontsize=10.5)
ax.set_ylim(0, 0.72); ax.legend(fontsize=8); ax.grid(alpha=0.25)

# ---- panel 2: is the perturbation aimed at anything -----------------------------------------
ax = axes[1]
rt = [c for c in b.columns if c.startswith("cos_dW_") and c != "cos_dW_forget"]
labels, vals = [], []
for f in ("phage_fragments", "hvue_host_tropism"):
    g = b[b.forget == f]
    labels.append("forget"); vals.append((f, "forget", g.cos_dW_forget.abs().mean()))
    for c in rt:
        vals.append((f, SHORT[c.replace("cos_dW_", "")], g[c].abs().mean()))
v = pd.DataFrame(vals, columns=["forget", "task", "cos"]).pivot(index="task", columns="forget",
                                                                values="cos")
v = v.reindex(["forget"] + [SHORT[k] for k in SHORT])
x = np.arange(len(v))
ax.bar(x - 0.2, v["phage_fragments"], 0.4, label="phage eraser", color="tab:blue")
ax.bar(x + 0.2, v["hvue_host_tropism"], 0.4, label="hvue eraser", color="tab:orange")
ax.set_xticks(x); ax.set_xticklabels(v.index, rotation=30, ha="right", fontsize=8.5)
ax.set_ylabel(r"$|\cos(\Delta W,\ \nabla_W L_{task})|$")
ax.set_title("…and it points nowhere in particular.\nForget beats best retain by only 1.3–1.9×",
             fontsize=10.5)
ax.legend(fontsize=8); ax.grid(alpha=0.25, axis="y")

# ---- panel 3: the |grad| profile is task-independent ---------------------------------------
ax = axes[2]
rows = []
for f, m in (("weight_grad_alignment.csv", "100M"),
             ("weight_grad_alignment_500M.csv", "500M")):
    d = pd.read_csv(RESULTS_DIR / f)
    d = d[d.pretrained]
    rows.append((m, d.cos_abs.mean(), d.cos_abs_null.mean()))
r = pd.DataFrame(rows, columns=["model", "observed", "permuted-label null"]).set_index("model")
x = np.arange(len(r))
ax.bar(x - 0.2, r["observed"], 0.4, label="observed", color="tab:green")
ax.bar(x + 0.2, r["permuted-label null"], 0.4, label="permuted-label null", color="0.65")
for i, (o, n) in enumerate(zip(r["observed"], r["permuted-label null"])):
    ax.annotate(f"task-specific\nexcess {o-n:+.3f}", (i, max(o, n) + 0.02), ha="center",
                fontsize=8)
ax.set_xticks(x); ax.set_xticklabels(r.index)
ax.set_ylabel(r"$\cos(|g_f|,\ |g_r|)$")
ax.set_ylim(0, 0.72)
ax.set_title("GRIN's premise fails: 97% of the |grad|\nprofile is task-INDEPENDENT", fontsize=10.5)
ax.legend(fontsize=8); ax.grid(alpha=0.25, axis="y")

fig.tight_layout()
fig.savefig(RESULTS_DIR / "weight_alignment.png", dpi=150)
print("wrote", RESULTS_DIR / "weight_alignment.png")
