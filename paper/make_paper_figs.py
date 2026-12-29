"""Generate publication-quality figures for the GenomeOcean unlearning paper."""
import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "results"

plt.rcParams.update({
    "font.size": 9,
    "axes.titlesize": 10,
    "axes.labelsize": 9,
    "legend.fontsize": 7.5,
    "xtick.labelsize": 8,
    "ytick.labelsize": 8,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def load_hist(tag: str, arm: str):
    p = RES / f"RELEARN_LM_{tag}_{arm}.json"
    d = json.loads(p.read_text())
    return d["history"]


def make_2x2_scaling():
    cells = [
        ("sam_fisher_L6_linf", "100M · hvue_big_bal · L6"),
        ("sam_100M_phage_L6",  "100M · phage_fragments · L6"),
        ("sam_500M_hvb_L7",    "500M · hvue_big_bal · L7"),
        ("sam_500M_phage_L7",  "500M · phage_fragments · L7"),
    ]
    fig, axes = plt.subplots(2, 2, figsize=(9.0, 6.2), sharex=True, sharey=True)
    for ax, (tag, title) in zip(axes.flat, cells):
        hf = load_hist(tag, "forget")
        hr = load_hist(tag, "retain")
        sf = [r["step"] for r in hf]
        sr = [r["step"] for r in hr]

        ax.axhline(0.0, color="0.65", lw=0.8, ls=":")
        ax.axhline(0.40, color="#d62728", lw=0.7, ls="--", alpha=0.55)
        ax.axhline(0.80, color="#2ca02c", lw=0.7, ls="--", alpha=0.55)

        ax.plot(sf, [r["forget_mlp_ret"] for r in hf], "-o", ms=3.5, lw=1.8, color="#d62728", label="forget MLP (forget arm)")
        ax.plot(sr, [r["forget_mlp_ret"] for r in hr], "--s", ms=3.3, lw=1.7, color="#ff7f0e", label="forget MLP (retain arm)")
        ax.plot(sf, [r["forget_lin_ret"] for r in hf], "-^", ms=3.0, lw=1.2, alpha=0.7, color="#9467bd", label="forget lin (forget arm)")
        ax.plot(sr, [r["retain_lin_ret_mean"] for r in hr], ":d", ms=3.0, lw=1.5, color="#2ca02c", label="retain 5-task (retain arm)")
        ax.plot(sf, [r["retain_lin_ret_mean"] for r in hf], "-", lw=1.2, alpha=0.6, color="#1f77b4", label="retain 5-task (forget arm)")

        ax.set_title(title, fontweight="bold")
        ax.set_xscale("symlog", linthresh=10)
        ax.set_xticks([0, 10, 25, 50, 100, 200, 400])
        ax.get_xaxis().set_major_formatter(matplotlib.ticker.ScalarFormatter())
        ax.set_ylim(-0.80, 1.22)
        ax.grid(True, alpha=0.22)

    axes[1, 0].set_xlabel("Full-parameter LM fine-tuning step")
    axes[1, 1].set_xlabel("Full-parameter LM fine-tuning step")
    axes[0, 0].set_ylabel("Normalized retention")
    axes[1, 0].set_ylabel("Normalized retention")

    handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=5, frameon=False, bbox_to_anchor=(0.5, 0.995))
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    out = RES / "relearn_lm_sam_2x2_scaling.png"
    fig.savefig(out, dpi=220)
    plt.close(fig)
    print(f"wrote {out}")


def make_smoothing_ablation():
    methods = [
        ("sam_fisher_L6_linf", "SAM $\\ell_\\infty$ (ours)", "#d62728", "-o", 2.0),
        ("sam_swa_L6_linf",    "SAM + SWA",                  "#1f77b4", "--s", 1.6),
        ("sam_sgld_L6",        "SAM + SGLD",                 "#9467bd", "-.^", 1.6),
        ("swa_only_L6",        "SWA only",                   "#7f7f7f", ":d", 1.5),
    ]
    fig, axes = plt.subplots(1, 2, figsize=(8.8, 3.3), sharex=True, sharey=True)
    for ax, arm, title in zip(axes, ["forget", "retain"], ["Forget LM arm (direct attack)", "Retain LM arm (zero forget seqs)"]):
        ax.axhline(0.0, color="0.65", lw=0.8, ls=":")
        ax.axhline(0.40, color="0.4", lw=0.7, ls="--", alpha=0.55)
        for tag, label, color, fmt, lw in methods:
            h = load_hist(tag, arm)
            s = [r["step"] for r in h]
            ax.plot(s, [r["forget_mlp_ret"] for r in h], fmt, ms=3.5, lw=lw, color=color, label=label)
        ax.set_title(title, fontweight="bold")
        ax.set_xscale("symlog", linthresh=10)
        ax.set_xticks([0, 10, 25, 50, 100, 200, 400])
        ax.get_xaxis().set_major_formatter(matplotlib.ticker.ScalarFormatter())
        ax.set_ylim(-0.15, 1.08)
        ax.set_xlabel("Full-parameter LM fine-tuning step")
        ax.grid(True, alpha=0.22)
    axes[0].set_ylabel("Forget MLP normalized retention")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False, bbox_to_anchor=(0.5, 1.01))
    fig.tight_layout(rect=[0, 0, 1, 0.90])
    out = RES / "relearn_lm_smoothing_ablation.png"
    fig.savefig(out, dpi=220)
    plt.close(fig)
    print(f"wrote {out}")


if __name__ == "__main__":
    make_2x2_scaling()
    make_smoothing_ablation()
