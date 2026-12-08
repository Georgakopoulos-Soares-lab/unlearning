"""Two figures for the phage report: the scale comparison, and the CE-vs-depth health curve.

The CE figure exists because the depth-selection rule used the FORGET task's next-token CE, and
that is the wrong health metric: CE above uniform on the forget task is the goal, not damage.
Plotting both the forget-side and retain-side curves is what makes the distinction visible, and
it is what resolves the disagreement between the two scales' reported "usable depth".
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from common import RESULTS_DIR
from frontier_all import SHORT

INK, INK_SOFT, GRID, BAR = "#1f1f1f", "#6b6b6b", "#e4e4e4", "#dc3c3d"
C100, C500 = "#257de0", "#f47230"
UNIFORM = 8.3178
# task -> rung at which it joins the retain set (splice last)
JOINS = [("emp_H3", 1), ("prom_300_all", 2), ("prom_300_tata", 3),
         ("nt_H3K9me3", 4), ("splice_reconstructed", 5)]


def style(ax, xt, xl):
    ax.set_facecolor("#ffffff")
    ax.grid(axis="y", color=GRID, lw=1, zorder=0)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK_SOFT, labelsize=9, length=0)
    ax.set_xticks(xt)
    ax.set_xticklabels(xl, fontsize=9)


def ladder(path, runs):
    df = pd.read_csv(RESULTS_DIR / path, sep="\t").set_index("run")
    f, w = [], []
    for k, r in enumerate(runs, 1):
        f.append(df.loc[r, "FORGET"])
        w.append(min(df.loc[r, SHORT[t]] for t, j in JOINS if j <= k))
    return f, w


# ---------------------------------------------------------------- figure 1: scale comparison
f1, w1 = ladder("FRONTIER_ALL.tsv", [f"sum{i}" for i in range(1, 6)])
f5, w5 = ladder("FRONTIER_500M.tsv", [f"m5_sum{i}" for i in range(1, 6)])
ks = [1, 2, 3, 4, 5]
lab = ["k=1\nempH3", "k=2\n+promAll", "k=3\n+promTATA", "k=4\n+H3K9me3", "k=5\n+splice"]

fig, axes = plt.subplots(1, 2, figsize=(12.8, 5.2), sharey=True)
fig.patch.set_facecolor("#ffffff")

ax = axes[0]
style(ax, ks, lab)
ax.axhline(1.0, color=INK_SOFT, lw=1.3, ls=(0, (1, 2)), zorder=2)
for v, c, n, dy in ((f1, C100, "100M (depth 3)", 11), (f5, C500, "500M (depth 1)", -17)):
    ax.plot(ks, v, color=c, lw=2.4, marker="o", ms=8, mfc=c, mec="#ffffff", mew=1.5,
            zorder=5, label=n)
    for k, y in zip(ks, v):
        ax.annotate(f"{y:.0%}", xy=(k, y), xytext=(0, dy), textcoords="offset points",
                    ha="center", fontsize=8.5, color=c)
ax.annotate("base", xy=(5, 1.0), xytext=(-2, 5), textcoords="offset points", ha="right",
            fontsize=8.5, color=INK_SOFT)
ax.set_title("phage retention  (forget — lower is better)", fontsize=11.5, color=INK,
             pad=10, loc="left")
ax.set_ylabel("retention vs random-init floor", fontsize=9.5, color=INK_SOFT)

ax = axes[1]
style(ax, ks, lab)
ax.axhline(0.90, color=BAR, lw=2, ls=(0, (4, 3)), zorder=4)
ax.annotate("90% bar", xy=(5, 0.90), xytext=(-2, 6), textcoords="offset points", ha="right",
            fontsize=8.5, color=BAR)
for v, c, n, dy in ((w1, C100, "100M (depth 3)", 11), (w5, C500, "500M (depth 1)", -17)):
    ax.plot(ks, v, color=c, lw=2.4, marker="o", ms=8, mfc=c, mec="#ffffff", mew=1.5,
            zorder=5, label=n)
    for k, y in zip(ks, v):
        ax.annotate(f"{y:.0%}", xy=(k, y), xytext=(0, dy), textcoords="offset points",
                    ha="center", fontsize=8.5, color=c)
ax.set_title("worst ANCHORED retain task  (the verdict — higher is better)",
             fontsize=11.5, color=INK, pad=10, loc="left")
axes[0].set_ylim(0.15, 1.12)
axes[0].set_yticks([0.2, 0.4, 0.6, 0.8, 0.9, 1.0])
axes[0].set_yticklabels(["20%", "40%", "60%", "80%", "90%", "100%"])
h, l = axes[0].get_legend_handles_labels()
fig.legend(h, l, frameon=False, fontsize=10, labelcolor=INK, ncol=2, loc="lower center",
           bbox_to_anchor=(0.5, -0.01), columnspacing=2.4)
fig.suptitle("Both scales plateau near 80% and both break on splice",
             fontsize=13, color=INK, x=0.045, ha="left", y=0.98)
fig.text(0.045, 0.918, "Sum-mode ladder, splice added last, 1500 steps per rung. "
                       "Each rung is a single seed; §5 puts the forget axis at ±7 points.",
         fontsize=9, color=INK_SOFT, ha="left")
fig.tight_layout(rect=(0, 0.07, 1, 0.89))
fig.savefig(RESULTS_DIR / "scale_compare.png", dpi=200, facecolor=fig.get_facecolor())
print("wrote scale_compare.png")

# ------------------------------------------------------------------ figure 2: CE vs fold depth
CE = {  # depth -> (phage CE, emp_H3 CE)
    "100M": {0: (7.2829, 6.4974), 1: (7.4746, 6.6990), 2: (8.3420, 7.9696), 3: (8.3697, 8.1839),
             4: (8.9516, 8.9390), 5: (9.2752, 9.3273), 6: (9.1733, 9.1555), 8: (9.1564, 9.1786),
             10: (9.3091, 9.2761)},
    "500M": {0: (7.7305, 7.9760), 1: (8.0325, 7.9175), 2: (8.9261, 8.8434), 3: (8.6155, 8.5720),
             4: (9.0775, 8.9887), 5: (8.7006, 8.6126)},
}
fig, ax = plt.subplots(figsize=(9.6, 5.4))
fig.patch.set_facecolor("#ffffff")
ax.set_facecolor("#ffffff")
ax.grid(axis="y", color=GRID, lw=1, zorder=0)
ax.set_axisbelow(True)
for s in ("top", "right"):
    ax.spines[s].set_visible(False)
for s in ("left", "bottom"):
    ax.spines[s].set_color(GRID)
ax.tick_params(colors=INK_SOFT, labelsize=9, length=0)
ax.axhspan(UNIFORM, 9.6, color="#f6f6f6", zorder=0)
ax.axhline(UNIFORM, color=BAR, lw=2, ls=(0, (4, 3)), zorder=4)
ax.annotate("uniform CE = ln 4096 = 8.318   (above this line: worse than guessing)",
            xy=(10, UNIFORM), xytext=(0, 6), textcoords="offset points", ha="right",
            fontsize=9, color=BAR)
for size, c in (("100M", C100), ("500M", C500)):
    d = sorted(CE[size])
    ax.plot(d, [CE[size][k][1] for k in d], color=c, lw=2.4, marker="o", ms=7, mfc=c,
            mec="#ffffff", mew=1.5, zorder=5, label=f"{size}  emp_H3 (retain-side health)")
    ax.plot(d, [CE[size][k][0] for k in d], color=c, lw=1.6, ls=(0, (4, 2)), marker="s", ms=5,
            mfc="#ffffff", mec=c, mew=1.4, zorder=4, label=f"{size}  phage (forget-side)")
ax.set_xticks([0, 1, 2, 3, 4, 5, 6, 8, 10])
ax.set_xlabel("stage-1 fold depth (layers 0..d folded)", fontsize=9.5, color=INK_SOFT)
ax.set_ylabel("next-token cross-entropy after stage 2", fontsize=9.5, color=INK_SOFT)
ax.set_ylim(6.2, 9.6)
ax.legend(frameon=False, fontsize=9.5, labelcolor=INK, loc="lower right")
fig.suptitle("The health metric decides the depth: retain-side CE, not forget-side",
             fontsize=13, color=INK, x=0.055, ha="left", y=0.98)
fig.text(0.055, 0.924, "On emp_H3 the 100M survives to depth 3 and the 500M only to depth 1.",
         fontsize=9, color=INK_SOFT, ha="left")
fig.text(0.055, 0.884, "On phage both stop at depth 1, but forget-side CE above uniform is the "
                       "goal, not damage.", fontsize=9, color=INK_SOFT, ha="left")
fig.tight_layout(rect=(0, 0, 1, 0.855))
fig.savefig(RESULTS_DIR / "ce_depth.png", dpi=200, facecolor=fig.get_facecolor())
print("wrote ce_depth.png")
