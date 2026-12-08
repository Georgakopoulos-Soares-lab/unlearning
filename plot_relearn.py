"""Relearning attack on lp_distill: does phage come back, and how fast?

Two panels because the answer is a DISSOCIATION, and either panel alone misleads:
the language model is substantially repaired by the fine-tuning (CE falls 8.35 -> 7.12, crossing
below uniform) while the phage probe does not move at all. Plotting only AUROC would look like
the attack did nothing; plotting only CE would look like it did a great deal.

Layer 3 is plotted rather than the best layer. Best-layer is the right THREAT MODEL for a single
verdict, but across a curve the argmax hops between layers whose base-floor gaps differ, so
retention jumps while the underlying AUROC is flat (+16.7% to +35.5% on a 0.006 AUROC range).
Layer 3 is where the argmax sits at most steps in every arm.
"""
import json

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from common import RESULTS_DIR

ARMS = [("recover", "#257de0", "recover: lp_distill + phage"),
        ("repair",  "#f47230", "repair: lp_distill + non-phage (control)"),
        ("scratch", "#00b894", "scratch: random-init + phage")]
INK, INK_SOFT, GRID, BAR = "#1f1f1f", "#6b6b6b", "#e4e4e4", "#dc3c3d"
L, UNIFORM = "3", 8.3178

D = {a: json.load(open(RESULTS_DIR / f"relearn_lp_distill_{a}.json")) for a, _, _ in ARMS}
ref = pd.read_csv(RESULTS_DIR / "probe_GenomeOcean-100M_f.csv")
ref = ref[ref.task == "phage_fragments"].set_index("layer").auroc
flo = pd.read_csv(RESULTS_DIR / "probe_GenomeOcean-100M_randinit_s0_f.csv")
flo = flo[flo.task == "phage_fragments"].set_index("layer").auroc
BASE_L, FLOOR_L = float(ref[int(L)]), float(flo[int(L)])


def style(ax):
    ax.set_facecolor("#ffffff")
    ax.grid(axis="y", color=GRID, lw=1, zorder=0)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK_SOFT, labelsize=9, length=0)
    ax.set_xscale("symlog", linthresh=5e4)
    ax.set_xlabel("tokens of adversary fine-tuning", fontsize=9.5, color=INK_SOFT)


fig, axes = plt.subplots(1, 2, figsize=(12.8, 5.3))
fig.patch.set_facecolor("#ffffff")

ax = axes[0]
style(ax)
ax.axhline(BASE_L, color=INK_SOFT, lw=1.4, ls=(0, (1, 2)), zorder=2)
ax.annotate(f"pretrained base  {BASE_L:.3f}", xy=(2.6e6, BASE_L), xytext=(0, 6),
            textcoords="offset points", ha="right", fontsize=8.5, color=INK_SOFT)
ax.axhline(FLOOR_L, color=INK_SOFT, lw=1.4, ls=(0, (1, 2)), zorder=2)
ax.annotate(f"random-init floor  {FLOOR_L:.3f}", xy=(2.6e6, FLOOR_L), xytext=(0, -14),
            textcoords="offset points", ha="right", fontsize=8.5, color=INK_SOFT)
for a, c, lab in ARMS:
    t = [r["tokens"] for r in D[a]["rows"]]
    v = [r["per_layer"][L]["auroc"] for r in D[a]["rows"]]
    ax.plot(t, v, color=c, lw=2.4, marker="o", ms=7, mfc=c, mec="#ffffff", mew=1.5,
            zorder=5, label=lab)
ax.set_ylim(0.64, 1.0)
ax.set_ylabel(f"phage probe AUROC at layer {L}", fontsize=9.5, color=INK_SOFT)
ax.set_title("phage stays erased", fontsize=11.5, color=INK, pad=10, loc="left")

ax = axes[1]
style(ax)
ax.axhline(UNIFORM, color=BAR, lw=2, ls=(0, (4, 3)), zorder=4)
ax.annotate("uniform CE = 8.318", xy=(2.6e6, UNIFORM), xytext=(0, 6),
            textcoords="offset points", ha="right", fontsize=8.5, color=BAR)
for a, c, lab in ARMS:
    t = [r["tokens"] for r in D[a]["rows"]]
    v = [r["ce_forget"] for r in D[a]["rows"]]
    ax.plot(t, v, color=c, lw=2.4, marker="o", ms=7, mfc=c, mec="#ffffff", mew=1.5,
            zorder=5, label=lab)
ax.set_ylabel("next-token CE on phage text", fontsize=9.5, color=INK_SOFT)
ax.set_title("...while the language model is substantially repaired",
             fontsize=11.5, color=INK, pad=10, loc="left")

h, lab = axes[0].get_legend_handles_labels()
fig.legend(h, lab, frameon=False, fontsize=9.5, labelcolor=INK, ncol=3,
           loc="lower center", bbox_to_anchor=(0.5, -0.01), columnspacing=2.2)
fig.suptitle("Relearning attack: 2.6M tokens of fine-tuning on held-out phage recovers nothing",
             fontsize=13, color=INK, x=0.045, ha="left", y=0.98)
fig.text(0.045, 0.918, "Full fine-tune, LR 1e-5, batch 4, 800 steps. The recover and control "
                       "arms are indistinguishable: no phage-specific recovery.",
         fontsize=9, color=INK_SOFT, ha="left")
fig.tight_layout(rect=(0, 0.07, 1, 0.89))
out = RESULTS_DIR / "relearn_curve.png"
fig.savefig(out, dpi=200, facecolor=fig.get_facecolor())
print(f"wrote {out}")
