"""Layerwise AUROC for the lp_distill line: forget (phage) and retain (emp_H3).

Two panels, one y-axis each (never a dual axis). base and random-init are REFERENCE series in
neutral ink -- they are not categories, so they do not take categorical hues; the three method
series take default theme slots 1-3 in fixed order (blue, orange, aqua), never cycled.

The dotted curve on the retain panel is the per-layer AUROC needed for 90% retention,
randinit + 0.9*(base - randinit). It turns the pass/fail bar into something readable directly off
the chart: lp_distill touches it at L1 and misses by 0.003.
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from common import RESULTS_DIR

BASE, RAND = "GenomeOcean-100M", "GenomeOcean-100M_randinit_s0"
METHODS = [("leace_prog_L0to3_inner", "leace_prog (stage 1)", "#257de0"),
           ("lp_distill",             "lp_distill",           "#f47230"),
           ("lpd_long",               "lpd_long",             "#00b894")]
INK, INK_SOFT, GRID = "#1f1f1f", "#6b6b6b", "#e4e4e4"
LAYERS = list(range(1, 13))

cur = {t: pd.read_csv(RESULTS_DIR / f"probe_{t}.csv")
       for t in [BASE, RAND] + [m[0] for m in METHODS]}


def curve(tag, task):
    d = cur[tag]
    return [d[(d.task == task) & (d.layer == l)].auroc.values[0] for l in LAYERS]


fig, axes = plt.subplots(1, 2, figsize=(12.5, 5.4), sharey=True)
fig.patch.set_facecolor("#ffffff")

for ax, task, title in zip(axes, ("phage_fragments", "emp_H3"),
                           ("phage_fragments  (forget — lower is better)",
                            "emp_H3  (retain — higher is better)")):
    ax.set_facecolor("#ffffff")
    b, r = curve(BASE, task), curve(RAND, task)
    ax.plot(LAYERS, b, color=INK_SOFT, lw=2, label="base (GenomeOcean-100M)", zorder=3)
    ax.plot(LAYERS, r, color=INK_SOFT, lw=2, ls=(0, (1, 2)), label="random-init floor", zorder=3)
    ax.fill_between(LAYERS, r, b, color="#f2f2f2", zorder=1)
    if task == "emp_H3":
        need = [ri + 0.9 * (bi - ri) for bi, ri in zip(b, r)]
        ax.plot(LAYERS, need, color="#dc3c3d", lw=2, ls=(0, (4, 3)),
                label="90% retention bar", zorder=4)
    for tag, lab, col in METHODS:
        v = curve(tag, task)
        ax.plot(LAYERS, v, color=col, lw=2, marker="o", ms=5,
                mec="#ffffff", mew=1.2, label=lab, zorder=5)
    ax.set_title(title, fontsize=11.5, color=INK, pad=10, loc="left")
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
axes[0].set_ylim(0.55, 1.0)

# Direct labels for the one comparison the chart exists to make.
axes[1].annotate("0.885 vs 0.888 needed", xy=(1, 0.885), xytext=(2.3, 0.79),
                 fontsize=9, color=INK,
                 arrowprops=dict(arrowstyle="-", color=INK_SOFT, lw=1))
# One shared legend below the panels: an in-axes legend collided with the random-init floor.
h, lab = axes[1].get_legend_handles_labels()
fig.legend(h, lab, frameon=False, fontsize=9.5, labelcolor=INK, ncol=5,
           loc="lower center", bbox_to_anchor=(0.5, -0.015), columnspacing=2.0)

fig.suptitle("lp_distill line: concept retention by layer "
             "(an attacker reads whichever layer leaks most)",
             fontsize=13, color=INK, x=0.065, ha="left", y=0.985)
fig.tight_layout(rect=(0, 0.075, 1, 0.93))
out = RESULTS_DIR / "lp_distill_layers.png"
fig.savefig(out, dpi=200, facecolor=fig.get_facecolor())
print(f"wrote {out}")
