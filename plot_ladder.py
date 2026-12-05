"""The retain ladder: what anchoring one more task actually buys.

Six small multiples sharing one y-axis (retention against the random-init floor). Five panels are
retain tasks, the sixth is phage. Each panel walks the same five rungs, lp_distill -> lad5, which
add one retain task each.

The shaded span marks the rungs where that task IS in the retain set; markers are hollow before it
joins and filled after. That is the comparison the figure exists to make: for splice and H3K9me3
the curve does not step up when the shading starts, so anchoring them does not recover them.

Small multiples rather than grouped bars because each panel then carries ONE series -- the colour
is identity for the task, there is nothing to cycle, and the before/after-anchoring transition is
readable per task instead of being spread across five adjacent bars.

Colours are slots 1-5 of the house categorical palette in fixed order, the same instance
plot_layers.py draws from.
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from common import RESULTS_DIR
from frontier_all import score, SHORT

BASE, RAND = "GenomeOcean-100M", "GenomeOcean-100M_randinit_s0"
FORGET = "phage_fragments"
RETAIN = ["emp_H3", "splice_reconstructed", "prom_300_all", "prom_300_tata", "nt_H3K9me3"]

# rung order, and the index at which each task ENTERS the retain set
RUNGS = ["lp_distill", "lad2", "lad3", "lad4", "lad5"]
# "+task" per rung would collide at this panel width, and each panel's own subtitle already says
# when that task joins -- so the tick carries only the rung and its retain-set size.
RUNG_LABEL = ["lp_distill\n1 task", "lad2\n2", "lad3\n3", "lad4\n4", "lad5\n5"]
ANCHORED_FROM = {"emp_H3": 0, "splice_reconstructed": 1, "prom_300_all": 2,
                 "prom_300_tata": 3, "nt_H3K9me3": 4}

HUE = {"emp_H3": "#257de0", "splice_reconstructed": "#f47230", "prom_300_all": "#00b894",
       "prom_300_tata": "#f2a600", "nt_H3K9me3": "#ee7fac"}
TITLE = {"emp_H3": "emp_H3", "splice_reconstructed": "splice", "prom_300_all": "prom_300_all",
         "prom_300_tata": "prom_300_tata", "nt_H3K9me3": "nt_H3K9me3"}
INK, INK_SOFT, GRID = "#1f1f1f", "#6b6b6b", "#e4e4e4"
SHADE, BAR = "#f2f2f2", "#dc3c3d"

rows = {t: score(t, FORGET, RETAIN, BASE, RAND) for t in RUNGS}
x = list(range(len(RUNGS)))

fig, axes = plt.subplots(2, 3, figsize=(13.0, 7.2), sharey=True, sharex=True)
fig.patch.set_facecolor("#ffffff")

panels = [(t, HUE[t], TITLE[t]) for t in RETAIN] + [(FORGET, INK, "phage_fragments")]

for ax, (task, col, title) in zip(axes.ravel(), panels):
    ax.set_facecolor("#ffffff")
    key = "FORGET" if task == FORGET else SHORT[task]
    y = [rows[t][key] for t in RUNGS]

    if task != FORGET:
        # 90% bar. Retention is already normalised, so the bar is flat at 0.90.
        ax.axhline(0.90, color=BAR, lw=2, ls=(0, (4, 3)), zorder=2)
        a = ANCHORED_FROM[task]
        ax.axvspan(a - 0.5, len(RUNGS) - 0.5, color=SHADE, zorder=0)
        ax.plot(x, y, color=col, lw=2, zorder=5)
        # hollow before the task joins the retain set, filled after -- texture, not colour alone
        ax.plot(x[:a], y[:a], ls="none", marker="o", ms=8, mfc="#ffffff",
                mec=col, mew=2, zorder=6)
        ax.plot(x[a:], y[a:], ls="none", marker="o", ms=8, mfc=col,
                mec="#ffffff", mew=1.5, zorder=6)
        sub = "in retain set from " + RUNGS[a]
    else:
        ax.plot(x, y, color=col, lw=2, marker="o", ms=8, mfc=col,
                mec="#ffffff", mew=1.5, zorder=5)
        sub = "forget axis - lower is better"

    ax.set_title(title, fontsize=11.5, color=INK, pad=22, loc="left")
    ax.annotate(sub, xy=(0, 1.025), xycoords="axes fraction",
                fontsize=8.5, color=INK_SOFT, ha="left", va="bottom")
    ax.grid(axis="y", color=GRID, lw=1, zorder=1)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK_SOFT, labelsize=9, length=0)

axes[0][0].set_ylim(0.20, 1.0)
axes[0][0].set_yticks([0.2, 0.4, 0.6, 0.8, 1.0])
axes[0][0].set_yticklabels(["20%", "40%", "60%", "80%", "100%"])
for ax in (axes[0][0], axes[1][0]):
    ax.set_ylabel("retention vs random-init floor", fontsize=9.5, color=INK_SOFT)
for ax in axes[1]:
    ax.set_xticks(x)
    ax.set_xticklabels(RUNG_LABEL, fontsize=8.5, color=INK_SOFT)
    ax.set_xlabel("ladder rung (tasks in retain set)", fontsize=9, color=INK_SOFT, labelpad=8)

# Direct labels beat a legend box here: one series per panel, so the title already names it.
axes[0][0].annotate("90% bar", xy=(3.35, 0.90), xytext=(3.35, 0.935),
                    fontsize=8.5, color=BAR, ha="center")
axes[0][1].annotate("anchored, still +53-59%", xy=(2.0, 0.55), xytext=(1.3, 0.34),
                    fontsize=8.5, color=INK,
                    arrowprops=dict(arrowstyle="-", color=INK_SOFT, lw=1))

fig.suptitle("Adding a task to the retain set does not recover it - and does not cost forget",
             fontsize=13, color=INK, x=0.055, ha="left", y=0.985)
fig.text(0.055, 0.935, "shaded = rungs where the task is in the retain set; "
                       "hollow markers = not yet anchored",
         fontsize=9.5, color=INK_SOFT, ha="left")
fig.tight_layout(rect=(0, 0, 1, 0.915))
out = RESULTS_DIR / "ladder_retention.png"
fig.savefig(out, dpi=200, facecolor=fig.get_facecolor())
print(f"wrote {out}")
for t in RUNGS:
    r = rows[t]
    print(t, "FORGET %.0f%%" % (r["FORGET"] * 100),
          " ".join(f"{SHORT[k]}={r[SHORT[k]]*100:.0f}%" for k in RETAIN))
