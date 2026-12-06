"""Two figures for the stage-1 damage sweep.

FIG 1 (damage curve). Retention against fold depth, forget on one panel and the five retain tasks
on the other. This is the result the depth sweep exists to show: depth is a dial, and it was never
turned before -- every earlier run in the project sits at depth 0-3.

FIG 2 (why the fold misbehaves). Forget AUROC against inner refit round, one line per layer. Layer
0 converges in a single fold; layers 1-7 exhaust all 8 rounds and oscillate back to where they
started, which is the depth-rotation of the concept direction showing up as a failure mode rather
than an inference. Depth is an ordered magnitude, so it takes a SEQUENTIAL single-hue ramp, not
categorical hues.

Numbers come from FRONTIER_FAST.tsv, which is the SCREENING scale: subsampled train/eval, scored
against subsampled references. Comparable across depths, not to full-data numbers. The figures say
so on their face so a reader cannot mistake them for the canonical results.
"""
import re

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from common import RESULTS_DIR

RETAIN = [("empH3", "emp_H3", "#257de0"), ("splice", "splice", "#f47230"),
          ("promAll", "prom_300_all", "#00b894"), ("promTATA", "prom_300_tata", "#f2a600"),
          ("H3K9me3", "nt_H3K9me3", "#ee7fac")]
INK, INK_SOFT, GRID, BAR = "#1f1f1f", "#6b6b6b", "#e4e4e4", "#dc3c3d"


def style(ax):
    ax.set_facecolor("#ffffff")
    ax.grid(axis="y", color=GRID, lw=1, zorder=0)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK_SOFT, labelsize=9, length=0)


# ---------------------------------------------------------------- fig 1: the damage curve
df = pd.read_csv(RESULTS_DIR / "FRONTIER_FAST.tsv", sep="\t")
df = df[df.run.str.match(r"dsw_L\d+_f$")].copy()
df["depth"] = df.run.str.extract(r"L(\d+)_f$").astype(int)
df = df.sort_values("depth")

fig, axes = plt.subplots(1, 2, figsize=(12.6, 5.2), sharex=True, sharey=True)
fig.patch.set_facecolor("#ffffff")

# Depths >= 4 are not models any more: next-token CE is ABOVE uniform (8.32) -- 8.95 at depth 4,
# 9.17 at depth 6 -- so they predict worse than guessing. Linear probes are scale-invariant, so
# that damage reads as selectivity (progress log section 5 documents the same artifact for GRIN).
# Shading them stops the deep end of the forget curve being read as success.
DEAD_FROM = 4
for _ax in axes:
    _ax.axvspan(DEAD_FROM - 0.5, df.depth.max() + 0.6, color="#f7f7f7", zorder=0)

ax = axes[0]
style(ax)
ax.axhline(1.0, color=INK_SOFT, lw=1.5, ls=(0, (1, 2)), zorder=2)
ax.axhline(0.0, color=INK_SOFT, lw=1.5, ls=(0, (1, 2)), zorder=2)
ax.plot(df.depth, df.FORGET, color=INK, lw=2, marker="o", ms=8, mfc=INK,
        mec="#ffffff", mew=1.5, zorder=5)
ax.annotate("base (nothing forgotten)", xy=(df.depth.max(), 1.0), xytext=(-4, 6),
            textcoords="offset points", ha="right", fontsize=8.5, color=INK_SOFT)
ax.annotate("random-init floor", xy=(df.depth.max(), 0.0), xytext=(-4, 6),
            textcoords="offset points", ha="right", fontsize=8.5, color=INK_SOFT)
ax.annotate("CE above uniform:\nnot a language model", xy=(7.2, -0.42), fontsize=8.5,
            color=INK_SOFT, ha="center")
ax.set_title("phage  (forget - lower is better)", fontsize=11.5, color=INK, pad=10, loc="left")
ax.set_ylabel("retention vs random-init floor", fontsize=9.5, color=INK_SOFT)

ax = axes[1]
style(ax)
ax.axhline(0.90, color=BAR, lw=2, ls=(0, (4, 3)), zorder=4)
ax.annotate("90% bar", xy=(df.depth.max(), 0.90), xytext=(-4, 7), textcoords="offset points",
            ha="right", fontsize=8.5, color=BAR)
# ONLY emp_H3 was in the retain set -- the sweep runs k=1 (--retain emp_H3) at every depth. The
# other four are UNANCHORED collateral: nothing in the objective protected them, and under the
# protocol they do not count toward the verdict. Drawing all five the same way implies a
# comparison that was never run, so the anchored task is solid and the rest are dashed.
for key, lab, col in RETAIN:
    anchored = key == "empH3"
    ax.plot(df.depth, df[key], color=col, lw=2.4 if anchored else 1.6,
            ls="-" if anchored else (0, (4, 2)),
            marker="o" if anchored else None, ms=7, mec="#ffffff", mew=1.4,
            label=lab + ("  (anchored)" if anchored else ""), zorder=6 if anchored else 5)
ax.set_title("retain tasks  (higher is better) - only emp_H3 was anchored",
             fontsize=11.5, color=INK, pad=10, loc="left")

for a in axes:
    a.set_xlabel("stage-1 fold depth (layers 0..d folded)", fontsize=9.5, color=INK_SOFT)
    a.set_xticks(df.depth.tolist())
axes[0].set_ylim(-0.6, 1.25)
axes[0].set_yticks([-0.5, 0.0, 0.5, 0.9, 1.0])
axes[0].set_yticklabels(["-50%", "0%", "50%", "90%", "100%"])

h, lab = axes[1].get_legend_handles_labels()
fig.legend(h, lab, frameon=False, fontsize=9.5, labelcolor=INK, ncol=5,
           loc="lower center", bbox_to_anchor=(0.5, -0.015), columnspacing=2.0)
fig.suptitle("Depth 3 is the knee - and the deepest fold that is still a language model",
             fontsize=13, color=INK, x=0.05, ha="left", y=0.985)
fig.text(0.05, 0.930, "every depth repaired by the same stage 2 (k=1: emp_H3 anchored, 1500 "
                      "steps), then scored.  Dashed curves were NOT in the retain set.",
         fontsize=9, color=INK_SOFT, ha="left")
fig.text(0.05, 0.900, "SCREENING scale: subsampled train/eval against subsampled references - "
                      "comparable across depths, not to full-data numbers.",
         fontsize=9, color=INK_SOFT, ha="left")
fig.tight_layout(rect=(0, 0.07, 1, 0.875))
out1 = RESULTS_DIR / "damage_curve.png"
fig.savefig(out1, dpi=200, facecolor=fig.get_facecolor())
print(f"wrote {out1}")

# ---------------------------------------------------------------- fig 2: the fold trace
rows = []
for line in open(RESULTS_DIR.parent / "logs" / "folddepth_100M.log"):
    m = re.match(r"\[prog\] sweep 0 L(\d+): AUROC ([0-9.\s>-]+?)\s+\((converged|NOT converged)", line)
    if m:
        rows.append((int(m.group(1)), [float(x) for x in m.group(2).split(" -> ")],
                     m.group(3) == "converged"))

fig, ax = plt.subplots(figsize=(9.4, 5.4))
fig.patch.set_facecolor("#ffffff")
style(ax)
cmap = plt.get_cmap("Blues")        # matplotlib.cm.get_cmap was removed in 3.9
NUDGE = 0.013                       # min vertical gap between end labels
ax.axhline(0.55, color=BAR, lw=2, ls=(0, (4, 3)), zorder=4)
ax.annotate("--target 0.55 (counts as erased)", xy=(7, 0.55), xytext=(-4, -15),
            textcoords="offset points", ha="right", fontsize=8.5, color=BAR)
for L, vals, conv in rows:
    ax.plot(range(len(vals)), vals, color=cmap(0.38 + 0.60 * L / max(1, len(rows) - 1)),
            lw=2, marker="o" if conv else "s", ms=6, mec="#ffffff", mew=1.0, zorder=5)
# End labels, nudged apart: L9/L10/L11 all finish at 0.509 and L5/L6 nearly coincide, so the
# labels print on top of each other unless they are separated explicitly.
ends = sorted(((vals[-1], len(vals) - 1, L) for L, vals, _ in rows), key=lambda e: e[0])
placed = []
for yv, xv, L in ends:
    yl = yv
    while placed and yl - placed[-1] < NUDGE:
        yl = placed[-1] + NUDGE
    placed.append(yl)
    ax.annotate(f"L{L}", xy=(xv, yv), xytext=(xv + 0.12, yl), textcoords="data",
                fontsize=8.5, color=INK_SOFT, va="center")
ax.set_xlabel("inner refit round at that layer", fontsize=9.5, color=INK_SOFT)
ax.set_ylabel("phage probe AUROC at the folded layer", fontsize=9.5, color=INK_SOFT)
fig.suptitle("Only the ends converge: layers 1-7 oscillate through all 8 refits",
             fontsize=12.5, color=INK, x=0.03, ha="left", y=0.975)
fig.text(0.03, 0.918, "circles = converged, squares = hit the 8-round cap.  Darker = deeper "
                      "layer.  L9-L11 start at 0.509: already destroyed by the folds above.",
         fontsize=9, color=INK_SOFT, ha="left")
ax.set_xlim(-0.3, 7.9)
fig.tight_layout(rect=(0, 0, 1, 0.89))
out2 = RESULTS_DIR / "fold_trace.png"
fig.savefig(out2, dpi=200, facecolor=fig.get_facecolor())
print(f"wrote {out2}")
