"""Figures for the forget/retain subspace alignment analysis."""
from __future__ import annotations

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from common import RESULTS_DIR

SHORT = {"emp_H3": "emp_H3", "splice_reconstructed": "splice", "prom_300_all": "promAll",
         "prom_300_tata": "promTATA", "nt_H3K9me3": "H3K9me3"}
C = dict(zip(SHORT, plt.cm.tab10.colors))

d = pd.read_csv(RESULTS_DIR / "subspace_alignment.csv")
forgets = ["phage_fragments", "hvue_host_tropism"]
models = ["100M", "500M"]

# ---- Figure 1: per-layer captured_leace, pretrained vs random-init ------------------------
fig, axes = plt.subplots(2, 2, figsize=(12, 8), sharex=False, sharey=True)
for i, m in enumerate(models):
    for j, f in enumerate(forgets):
        ax = axes[i, j]
        s = d[(d.model == m) & (d.forget == f) & (d.layer >= 1)]
        for r in SHORT:
            for pt, ls, a in ((True, "-", 1.0), (False, "--", 0.45)):
                q = s[(s.retain == r) & (s.pretrained == pt)].sort_values("layer")
                ax.plot(q.layer, q.captured_leace, ls, color=C[r], alpha=a, lw=1.8,
                        marker="o" if pt else None, ms=3,
                        label=SHORT[r] if pt else None)
        nl = s[s.pretrained].groupby("layer").captured_null.agg(["mean", "std"])
        ax.fill_between(nl.index, np.maximum(nl["mean"] - 2 * nl["std"], 1e-6),
                        nl["mean"] + 2 * nl["std"], color="0.6", alpha=0.35, zorder=0,
                        label="permutation null ±2σ")
        ax.set_yscale("log")
        ax.set_title(f"{m} — forget = {'phage' if 'phage' in f else 'hvue host tropism'}",
                     fontsize=11)
        ax.set_xlabel("layer")
        if j == 0:
            ax.set_ylabel("fraction of retain erasure\nsubspace captured by forget")
        ax.grid(alpha=0.25, which="both")
axes[0, 0].legend(fontsize=7.5, ncol=2, loc="upper right")
fig.suptitle("Forget/retain erasure-subspace overlap per layer\n"
             "solid = pretrained, dashed = random-init, grey band = label-permutation null",
             fontsize=12)
fig.tight_layout()
fig.savefig(RESULTS_DIR / "subspace_layers.png", dpi=150)
print("wrote", RESULTS_DIR / "subspace_layers.png")

# ---- Figure 2: representation overlap, and label-signal strength --------------------------
fig, axes = plt.subplots(1, 2, figsize=(12, 4.3))
ax = axes[0]
for m, mk in zip(models, ("o", "s")):
    for pt, ls, a in ((True, "-", 1.0), (False, "--", 0.5)):
        q = d[(d.model == m) & (d.pretrained == pt) & (d.layer >= 1)]
        q = q.groupby("layer").pa_mean_sq_cos.mean()
        ax.plot(q.index, q.values, ls, marker=mk, ms=4, lw=1.8, alpha=a,
                label=f"{m} {'pretrained' if pt else 'random-init'}")
ax.set_xlabel("layer"); ax.set_ylabel("mean squared cos of principal angles")
ax.set_title("Top-10 PCA subspace overlap (labels ignored)", fontsize=11)
ax.legend(fontsize=8); ax.grid(alpha=0.25)

ax = axes[1]
f = d[["model", "pretrained", "forget", "sigma_forget"]].rename(
    columns={"forget": "task", "sigma_forget": "sigma"})
r = d[["model", "pretrained", "retain", "sigma_retain"]].rename(
    columns={"retain": "task", "sigma_retain": "sigma"})
a = pd.concat([f, r])
a = a[a.model == "100M"].groupby(["pretrained", "task"]).sigma.mean().unstack(0)
a.index = [SHORT.get(t, "phage" if "phage" in t else "hvue") for t in a.index]
a = a.sort_values(True)
y = np.arange(len(a))
ax.barh(y - 0.2, a[False], 0.4, label="random-init", color="0.65")
ax.barh(y + 0.2, a[True], 0.4, label="pretrained", color="tab:blue")
ax.set_yticks(y); ax.set_yticklabels(a.index, fontsize=9)
ax.set_xlabel("top singular value of $W\\,\\Sigma_{xz}$")
ax.set_title("Linear label signal, 100M (higher = more erasable)", fontsize=11)
ax.legend(fontsize=8); ax.grid(alpha=0.25, axis="x")
fig.tight_layout()
fig.savefig(RESULTS_DIR / "subspace_signal.png", dpi=150)
print("wrote", RESULTS_DIR / "subspace_signal.png")
