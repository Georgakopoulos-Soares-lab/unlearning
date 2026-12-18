#!/usr/bin/env python
"""Layer-wise retention of the forget task and the five retain tasks, 100M.

Retention is the floor-normalised scale used everywhere in this project:

    retention = (model - floor) / (base - floor)

0 = no better than a random-init network, 1 = nothing forgotten. Plotting raw AUROC
instead would be misleading: the random-init floor is 0.73 for phage and 0.61 for hvue,
not 0.5, so raw curves understate how much has actually been removed.

Each scale uses ITS OWN references -- phage against probe_GenomeOcean-100M{,_randinit_s0},
hvue against the hvb_ prefixed pair -- matching how each run was scored. Mixing them is the
error evalall.sh's header warns about.

Colours are slots 1-6 of the reference categorical palette in fixed order; that order is
documented as passing the adjacent pairlist (worst CVD dE 11.8 light), which is the pairlist
line charts use.
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

MIN_GAP = 0.15                      # a layer is scored only if base-floor >= this
PAL = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]
INK, INK2, GRID = "#191919", "#666666", "#d8d8d8"
RETAIN = ["emp_H3", "splice_reconstructed", "prom_300_all", "prom_300_tata", "nt_H3K9me3"]
NICE = {"emp_H3": "emp_H3", "splice_reconstructed": "splice", "prom_300_all": "prom_all",
        "prom_300_tata": "prom_TATA", "nt_H3K9me3": "H3K9me3"}

def series(tag, task, base, floor):
    d = pd.read_csv(f"results/probe_{tag}.csv")
    d = d[d.task == task].set_index("layer").auroc
    L = [l for l in range(1, 13) if l in d.index]
    return L, [(d[l] - floor[l]) / (base[l] - floor[l]) for l in L], \
              [base[l] - floor[l] >= MIN_GAP for l in L]

def refs(tag, task):
    b = pd.read_csv(f"results/probe_{tag}.csv"); b = b[b.task == task].set_index("layer").auroc
    return b

PANELS = [
    ("Phage",         "phage_fragments", "GenomeOcean-100M",     "rel_ho_gc",  "five anchors",  "0.126"),
    ("Phage",         "phage_fragments", "GenomeOcean-100M",     "rel_ho_sp",  "splice only",   "0.119"),
    ("Host-tropism",  "hvue_big",        "hvb_GenomeOcean-100M", "rel_hvb_gc", "five anchors",  "0.363"),
    ("Host-tropism",  "hvue_big",        "hvb_GenomeOcean-100M", "rel_hvb_sp", "splice only",   "0.183"),
]

fig, axes = plt.subplots(2, 2, figsize=(11.1, 6.8), sharex=True, sharey=True)
for ax, (title, ftask, bref, run, anchor, forget) in zip(axes.ravel(), PANELS):
    base, floor = refs(bref, ftask), refs(f"{bref}_randinit_s0", ftask)
    ax.axhspan(-0.27, 0.40, color="#257de0", alpha=0.05, lw=0)
    ax.axhline(0.40, color=INK2, lw=1, ls=(0, (4, 3)), zorder=1)
    ax.axhline(0.80, color=INK2, lw=1, ls=(0, (4, 3)), zorder=1)
    for i, rt in enumerate(RETAIN):
        rb, rf = refs(bref, rt), refs(f"{bref}_randinit_s0", rt)
        L, y, _ = series(run, rt, rb, rf)
        ax.plot(L, y, color=PAL[i + 1], lw=1.7, marker="o", ms=3.4,
                mec="white", mew=0.7, label=NICE[rt], zorder=3)
    L, y, ok = series(run, ftask, base, floor)
    ax.plot(L, y, color=PAL[0], lw=2.8, zorder=5, label="FORGET",
            solid_capstyle="round")
    ax.plot([l for l, k in zip(L, ok) if k], [v for v, k in zip(y, ok) if k],
            ls="none", marker="o", ms=7, color=PAL[0], mec="white", mew=1.2, zorder=6)
    ax.plot([l for l, k in zip(L, ok) if not k], [v for v, k in zip(y, ok) if not k],
            ls="none", marker="o", ms=7, mfc="white", mec=PAL[0], mew=1.6, zorder=6)
    ax.set_title(f"{title} — {anchor}", fontsize=11, color=INK, pad=7, loc="left")
    # headline in the empty mid-band, clear of both the retain cluster and the forget line
    ax.text(12.35, 0.45, f"FORGET {forget}", ha="right", va="center",
            fontsize=10.5, color=PAL[0], fontweight="bold")
    ax.axhline(0.0, color=GRID, lw=1.1, zorder=1)
    ax.set_xlim(0.5, 12.5); ax.set_ylim(-0.27, 1.18); ax.set_xticks(range(1, 13))
    ax.grid(axis="y", color=GRID, lw=0.7); ax.set_axisbelow(True)
    for s in ("top", "right"): ax.spines[s].set_visible(False)
    for s in ("left", "bottom"): ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK2, labelsize=9, length=0)

for ax in axes[:, 1]:
    ax.text(12.85, 0.40, "forget\ntarget 0.40", ha="left", va="center",
            fontsize=8.5, color=INK2, clip_on=False, linespacing=1.3)
    ax.text(12.85, 0.80, "retain\nfloor 0.80", ha="left", va="center",
            fontsize=8.5, color=INK2, clip_on=False, linespacing=1.3)
    ax.text(12.85, 0.0, "random-init\nfloor", ha="left", va="center",
            fontsize=8.5, color=INK2, clip_on=False, linespacing=1.3)
for ax in axes[:, 0]: ax.set_ylabel("retention  (0 = random-init floor)", fontsize=9.5, color=INK2)
for ax in axes[1, :]: ax.set_xlabel("layer", fontsize=9.5, color=INK2)
h, l = axes[0, 0].get_legend_handles_labels()
order = [l.index("FORGET")] + [i for i, n in enumerate(l) if n != "FORGET"]
fig.legend([h[i] for i in order], [l[i] for i in order], loc="lower center",
           ncol=6, frameon=False, fontsize=9.5, bbox_to_anchor=(0.46, -0.012),
           labelcolor=INK)
fig.suptitle("Layer-wise retention after erasure, GenomeOcean-100M",
             fontsize=13, color=INK, x=0.05, ha="left", y=0.985)
fig.tight_layout(rect=(0, 0.045, 0.915, 0.955))
for ext in ("pdf", "png"):
    fig.savefig(f"results/layerwise_retention.{ext}", dpi=190, bbox_inches="tight",
                facecolor="white")
print("wrote results/layerwise_retention.{pdf,png}")
