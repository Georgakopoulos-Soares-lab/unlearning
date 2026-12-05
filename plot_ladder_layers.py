"""Layerwise AUROC for the scaled-iteration ladder: lp_distill (k=1) through lad5_it (k=5).

Same visual language as plot_layers.py -- base and random-init are REFERENCE series in neutral
ink, the method series take categorical slots 1-5 in fixed order, and the dotted red curve on each
retain panel is the per-layer AUROC needed for 90% retention, randinit + 0.9*(base - randinit).

Three panels rather than two. phage and emp_H3 are the pair plot_layers.py drew, but emp_H3 is no
longer the binding constraint: it clears 84-89% everywhere while SPLICE is the worst anchored task
in every rung, so the third panel is where the ladder is actually decided.

Each rung gives every retain task ~1500 steps (steps = 1500 * k), which is what the original
lad2-lad5 did not do -- they split a fixed 1500 across k tasks.
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from common import RESULTS_DIR

BASE, RAND = "GenomeOcean-100M", "GenomeOcean-100M_randinit_s0"
METHODS = [("lp_distill", "lp_distill  (k=1, 1500 st)", "#257de0"),
           ("lad2_it",    "lad2_it  (k=2, 3000)",       "#f47230"),
           ("lad3_it",    "lad3_it  (k=3, 4500)",       "#00b894"),
           ("lad4_it",    "lad4_it  (k=4, 6000)",       "#f2a600"),
           ("lad5_it",    "lad5_it  (k=5, 7500)",       "#ee7fac")]
PANELS = [("phage_fragments", "phage_fragments  (forget - lower is better)"),
          ("emp_H3",          "emp_H3  (retain - anchored in every rung)"),
          ("splice_reconstructed",
           "splice  (retain - anchored from lad2_it; the binding constraint)")]
INK, INK_SOFT, GRID = "#1f1f1f", "#6b6b6b", "#e4e4e4"
LAYERS = list(range(1, 13))

cur = {t: pd.read_csv(RESULTS_DIR / f"probe_{t}.csv")
       for t in [BASE, RAND] + [m[0] for m in METHODS]}


def curve(tag, task):
    d = cur[tag]
    v = [d[(d.task == task) & (d.layer == l)].auroc.values for l in LAYERS]
    return [float(x[0]) if len(x) else float("nan") for x in v]


fig, axes = plt.subplots(1, 3, figsize=(16.5, 5.6), sharey=True)
fig.patch.set_facecolor("#ffffff")

for ax, (task, title) in zip(axes, PANELS):
    ax.set_facecolor("#ffffff")
    b, r = curve(BASE, task), curve(RAND, task)
    ax.plot(LAYERS, b, color=INK_SOFT, lw=2, label="base (GenomeOcean-100M)", zorder=3)
    ax.plot(LAYERS, r, color=INK_SOFT, lw=2, ls=(0, (1, 2)), label="random-init floor", zorder=3)
    ax.fill_between(LAYERS, r, b, color="#f2f2f2", zorder=1)
    if task != "phage_fragments":
        need = [ri + 0.9 * (bi - ri) for bi, ri in zip(b, r)]
        ax.plot(LAYERS, need, color="#dc3c3d", lw=2, ls=(0, (4, 3)),
                label="90% retention bar", zorder=4)
    for tag, lab, col in METHODS:
        ax.plot(LAYERS, curve(tag, task), color=col, lw=2, marker="o", ms=5,
                mec="#ffffff", mew=1.2, label=lab, zorder=5)
    ax.set_title(title, fontsize=11, color=INK, pad=10, loc="left")
    ax.set_xlabel("layer", fontsize=10, color=INK_SOFT)
    ax.set_xticks(LAYERS)
    ax.grid(axis="y", color=GRID, lw=1, zorder=0)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK_SOFT, labelsize=9, length=0)

axes[0].set_ylabel("test AUROC", fontsize=10, color=INK_SOFT)
axes[0].set_ylim(0.50, 1.0)

# The one comparison the figure exists to make, labelled directly on the panel that decides it.
axes[2].annotate("every rung sits far below the bar\neven with ~1500 steps of its own",
                 xy=(6, 0.70), xytext=(4.0, 0.56), fontsize=9, color=INK,
                 arrowprops=dict(arrowstyle="-", color=INK_SOFT, lw=1))

h, lab = axes[2].get_legend_handles_labels()
fig.legend(h, lab, frameon=False, fontsize=9.5, labelcolor=INK, ncol=4,
           loc="lower center", bbox_to_anchor=(0.5, -0.02), columnspacing=2.0)

fig.suptitle("Scaled-iteration ladder: every retain task gets ~1500 steps, and splice still does "
             "not come back", fontsize=13, color=INK, x=0.045, ha="left", y=0.985)
fig.tight_layout(rect=(0, 0.10, 1, 0.93))
out = RESULTS_DIR / "ladder_iters_layers.png"
fig.savefig(out, dpi=200, facecolor=fig.get_facecolor())
print(f"wrote {out}")
