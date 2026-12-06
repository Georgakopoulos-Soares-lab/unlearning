"""The delivered ladder: lp_distill's recipe at stage-1 depth 3, retain set grown one task at a time.

Every rung is the same two stages -- leace_progressive fold of layers 0-3, then randlabel
distillation with each retain sequence anchored to its own base features -- differing only in
which tasks are anchored and for how many steps (1500 x k, so each task gets ~1500 regardless of
k, rather than splitting a fixed budget k ways as the first ladder did).

The retain panel distinguishes ANCHORED from COLLATERAL per rung: a task joins the retain set at
its own rung and is unprotected before that. Under the protocol only anchored tasks count toward
a rung's verdict, so the black line -- the worst anchored task -- is the number that decides each
rung, and it is the one to read against the 90% bar.

Depth 3 is not arbitrary here: the fold-depth sweep (damage_curve.png) shows it is both the knee
of the forget/retain trade-off and the deepest fold whose model still beats uniform next-token
cross-entropy.
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from common import RESULTS_DIR
from frontier_all import SHORT

RUNGS = [("lp_distill", 1, "lp_distill\nk=1  1500 st"), ("lad2_it", 2, "lad2_it\nk=2  3000"),
         ("lad3_it", 3, "lad3_it\nk=3  4500"), ("lad4_it", 4, "lad4_it\nk=4  6000"),
         ("lad5_it", 5, "lad5_it\nk=5  7500")]
# task -> (label, colour, rung at which it ENTERS the retain set)
TASKS = [("emp_H3", "emp_H3", "#257de0", 1), ("splice_reconstructed", "splice", "#f47230", 2),
         ("prom_300_all", "prom_300_all", "#00b894", 3),
         ("prom_300_tata", "prom_300_tata", "#f2a600", 4),
         ("nt_H3K9me3", "nt_H3K9me3", "#ee7fac", 5)]
INK, INK_SOFT, GRID, BAR = "#1f1f1f", "#6b6b6b", "#e4e4e4", "#dc3c3d"

df = pd.read_csv(RESULTS_DIR / "FRONTIER_ALL.tsv", sep="\t").set_index("run")
ks = [k for _, k, _ in RUNGS]
forget = [df.loc[r, "FORGET"] for r, _, _ in RUNGS]
worst = [min(df.loc[r, SHORT[t]] for t, _, _, j in TASKS if j <= k) for r, k, _ in RUNGS]


def style(ax):
    ax.set_facecolor("#ffffff")
    ax.grid(axis="y", color=GRID, lw=1, zorder=0)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK_SOFT, labelsize=9, length=0)
    ax.set_xticks(ks)
    ax.set_xticklabels([lab for _, _, lab in RUNGS], fontsize=8.5)


fig, axes = plt.subplots(1, 2, figsize=(12.8, 5.6), sharey=True)
fig.patch.set_facecolor("#ffffff")

ax = axes[0]
style(ax)
ax.axhline(1.0, color=INK_SOFT, lw=1.5, ls=(0, (1, 2)), zorder=2)
ax.plot(ks, forget, color=INK, lw=2.4, marker="o", ms=8, mfc=INK, mec="#ffffff", mew=1.5, zorder=5)
for k, v in zip(ks, forget):
    ax.annotate(f"{v:.0%}", xy=(k, v), xytext=(0, 11), textcoords="offset points",
                ha="center", fontsize=8.5, color=INK)
ax.annotate("base", xy=(5, 1.0), xytext=(-2, 6), textcoords="offset points", ha="right",
            fontsize=8.5, color=INK_SOFT)
ax.set_title("phage  (forget - lower is better)", fontsize=11.5, color=INK, pad=10, loc="left")
ax.set_ylabel("retention vs random-init floor", fontsize=9.5, color=INK_SOFT)

ax = axes[1]
style(ax)
ax.axhline(0.90, color=BAR, lw=2, ls=(0, (4, 3)), zorder=4)
ax.annotate("90% bar", xy=(5, 0.90), xytext=(-2, 7), textcoords="offset points", ha="right",
            fontsize=8.5, color=BAR)
for t, lab, col, joins in TASKS:
    v = [df.loc[r, SHORT[t]] for r, _, _ in RUNGS]
    ax.plot(ks, v, color=col, lw=1.8, zorder=5, label=lab)
    # filled once the task is in the retain set, hollow while it is collateral
    on = [i for i, k in enumerate(ks) if k >= joins]
    off = [i for i, k in enumerate(ks) if k < joins]
    ax.plot([ks[i] for i in on], [v[i] for i in on], ls="none", marker="o", ms=7,
            mfc=col, mec="#ffffff", mew=1.3, zorder=6)
    ax.plot([ks[i] for i in off], [v[i] for i in off], ls="none", marker="o", ms=7,
            mfc="#ffffff", mec=col, mew=1.6, zorder=6)
ax.plot(ks, worst, color=INK, lw=2.6, ls=(0, (5, 2)), zorder=7, label="worst ANCHORED (verdict)")
for k, v in zip(ks, worst):
    ax.annotate(f"{v:.0%}", xy=(k, v), xytext=(9 if k == 1 else 0, -4 if k == 1 else -16),
                textcoords="offset points", ha="left" if k == 1 else "center",
                fontsize=8.5, color=INK)
ax.set_title("retain  (higher is better) - filled = anchored at that rung",
             fontsize=11.5, color=INK, pad=10, loc="left")

axes[0].set_ylim(0.15, 1.12)
axes[0].set_yticks([0.2, 0.4, 0.6, 0.8, 0.9, 1.0])
axes[0].set_yticklabels(["20%", "40%", "60%", "80%", "90%", "100%"])

h, lab = axes[1].get_legend_handles_labels()
fig.legend(h, lab, frameon=False, fontsize=9.5, labelcolor=INK, ncol=6,
           loc="lower center", bbox_to_anchor=(0.5, -0.015), columnspacing=1.8)
fig.suptitle("The ladder: each retain task bought separately, and splice never comes back",
             fontsize=13, color=INK, x=0.045, ha="left", y=0.985)
fig.text(0.045, 0.930, "stage-1 fold of layers 0-3 (the swept optimum), then distillation with "
                       "1500 steps per anchored task.  Full-data scores.",
         fontsize=9, color=INK_SOFT, ha="left")
fig.tight_layout(rect=(0, 0.075, 1, 0.90))
out = RESULTS_DIR / "ladder_final.png"
fig.savefig(out, dpi=200, facecolor=fig.get_facecolor())
print(f"wrote {out}")
for (r, k, _), f, w in zip(RUNGS, forget, worst):
    print(f"  k={k} {r:12s} forget {f:+.0%}   worst anchored {w:+.0%}")
