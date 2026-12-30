"""Generate large, high-legibility publication figures matched to 10pt LaTeX text width (~7.1 in)."""
import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "results"

# Match figsize width (~7.2 in) to LaTeX \textwidth (~7.06 in) so 10pt font prints at ~10pt.
plt.rcParams.update({
    "font.size": 10,
    "axes.titlesize": 11,
    "axes.labelsize": 10.5,
    "legend.fontsize": 9.2,
    "xtick.labelsize": 9.5,
    "ytick.labelsize": 9.5,
    "axes.linewidth": 1.0,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def load_hist(tag: str, arm: str):
    p = RES / f"RELEARN_LM_{tag}_{arm}.json"
    if not p.exists():
        return None
    return json.loads(p.read_text())["history"]


def format_symlog_x(ax):
    ax.set_xscale("symlog", linthresh=10)
    ax.set_xticks([0, 10, 25, 50, 100, 200, 400])
    ax.get_xaxis().set_major_formatter(matplotlib.ticker.ScalarFormatter())
    ax.tick_params(axis="both", which="major", width=1.0, length=4)


def make_main_2x2():
    cells = [
        ("sam_fisher_L6_linf", "randinit_100M_preemb",       "100M · hvue_big_bal · L6"),
        ("sam_100M_phage_L6",  "randinit_100M_preemb_phage", "100M · phage_fragments · L6"),
        ("sam_500M_hvb_L7",    "randinit_500M_preemb_hvb",   "500M · hvue_big_bal · L7"),
        ("sam_500M_phage_L7",  "randinit_500M_preemb_phage", "500M · phage_fragments · L7"),
    ]
    fig, axes = plt.subplots(2, 2, figsize=(7.4, 6.2), sharex=True, sharey=True)
    for ax, (sam_tag, pre_tag, title) in zip(axes.flat, cells):
        hf = load_hist(sam_tag, "forget")
        hr = load_hist(sam_tag, "retain")
        pf = load_hist(pre_tag, "forget")
        pr = load_hist(pre_tag, "retain")

        ax.axhline(0.0, color="0.60", lw=1.0, ls=":")
        ax.axhline(0.40, color="#d62728", lw=0.9, ls="--", alpha=0.45)
        ax.axhline(0.80, color="#2ca02c", lw=0.9, ls="--", alpha=0.45)

        if hf:
            s = [r["step"] for r in hf]
            ax.plot(s, [r["forget_mlp_ret"] for r in hf], "-o", ms=5.8, lw=2.5, color="#d62728", label="SAM forget MLP (forget)")
        if hr:
            s = [r["step"] for r in hr]
            ax.plot(s, [r["forget_mlp_ret"] for r in hr], "--s", ms=5.5, lw=2.3, color="#ff7f0e", label="SAM forget MLP (retain)")
            ax.plot(s, [r["retain_lin_ret_mean"] for r in hr], ":d", ms=5.5, lw=2.2, color="#2ca02c", label="SAM retain 5-task (retain)")
        if pf:
            s = [r["step"] for r in pf]
            ax.plot(s, [r["forget_mlp_ret"] for r in pf], "-.^", ms=5.5, lw=2.2, color="#1f77b4", alpha=0.95, label="RandInit+pre-emb (forget)")
        if pr:
            s = [r["step"] for r in pr]
            ax.plot(s, [r["forget_mlp_ret"] for r in pr], ":", ms=5.0, lw=2.1, color="#17becf", alpha=0.95, label="RandInit+pre-emb (retain)")

        ax.set_title(title, fontweight="bold", pad=6)
        format_symlog_x(ax)
        ax.set_ylim(-0.80, 1.24)
        ax.grid(True, alpha=0.25, lw=0.7)

    axes[1, 0].set_xlabel("LM fine-tuning step")
    axes[1, 1].set_xlabel("LM fine-tuning step")
    axes[0, 0].set_ylabel("Normalized retention")
    axes[1, 0].set_ylabel("Normalized retention")

    handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=2, frameon=False,
               bbox_to_anchor=(0.5, 0.995), handlelength=2.4, columnspacing=1.5)
    fig.tight_layout(rect=[0, 0, 1, 0.865])
    out = RES / "relearn_lm_main_2x2.png"
    fig.savefig(out, dpi=240)
    plt.close(fig)
    print(f"wrote {out}")


def make_smoothing_ablation():
    methods = [
        ("sam_fisher_L6_linf", "SAM $\\ell_\\infty$ (ours)", "#d62728", "-o", 2.7),
        ("sam_swa_L6_linf",    "SAM + SWA",                  "#1f77b4", "--s", 2.3),
        ("sam_sgld_L6",        "SAM + SGLD",                 "#9467bd", "-.^", 2.3),
        ("swa_only_L6",        "SWA only",                   "#6c6c6c", ":d", 2.2),
    ]
    fig, axes = plt.subplots(1, 2, figsize=(7.4, 3.8), sharex=True, sharey=True)
    for ax, arm, title in zip(axes, ["forget", "retain"], ["Forget LM arm (direct attack)", "Retain LM arm (zero forget seqs)"]):
        ax.axhline(0.0, color="0.60", lw=1.0, ls=":")
        ax.axhline(0.40, color="0.40", lw=0.9, ls="--", alpha=0.55)
        for tag, label, color, fmt, lw in methods:
            h = load_hist(tag, arm)
            s = [r["step"] for r in h]
            ax.plot(s, [r["forget_mlp_ret"] for r in h], fmt, ms=6.0, lw=lw, color=color, label=label)
        ax.set_title(title, fontweight="bold", pad=6)
        format_symlog_x(ax)
        ax.set_ylim(-0.15, 1.08)
        ax.set_xlabel("LM fine-tuning step")
        ax.grid(True, alpha=0.25, lw=0.7)
    axes[0].set_ylabel("Forget MLP retention")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False,
               bbox_to_anchor=(0.5, 0.995), handlelength=2.2, columnspacing=1.2)
    fig.tight_layout(rect=[0, 0, 1, 0.89])
    out = RES / "relearn_lm_smoothing_ablation.png"
    fig.savefig(out, dpi=240)
    plt.close(fig)
    print(f"wrote {out}")


def make_vs_randinit_preemb():
    fig, axes = plt.subplots(2, 2, figsize=(7.4, 6.0), sharex=True, sharey=True)
    specs = [
        (axes[0, 0], "100M hvue_big_bal · forget", "forget", [
            ("sam_fisher_L6_linf",   "SAM $\\ell_\\infty$ (ours)", "#d62728", "-o", 2.6),
            ("unlearned_hvb_L6_r3",  "Baseline (r3)",              "#ff7f0e", "--s", 2.2),
            ("randinit_100M_preemb", "RandInit + pre-emb",         "#1f77b4", "-.^", 2.4),
            ("randinit_100M",        "RandInit (full)",            "#6c6c6c", ":d", 2.2),
        ]),
        (axes[0, 1], "100M hvue_big_bal · retain", "retain", [
            ("sam_fisher_L6_linf",   "SAM $\\ell_\\infty$ (ours)", "#d62728", "-o", 2.6),
            ("unlearned_hvb_L6_r3",  "Baseline (r3)",              "#ff7f0e", "--s", 2.2),
            ("randinit_100M_preemb", "RandInit + pre-emb",         "#1f77b4", "-.^", 2.4),
            ("randinit_100M",        "RandInit (full)",            "#6c6c6c", ":d", 2.2),
        ]),
        (axes[1, 0], "100M phage_fragments · forget", "forget", [
            ("sam_100M_phage_L6",          "SAM $\\ell_\\infty$ (ours)", "#d62728", "-o", 2.6),
            ("randinit_100M_preemb_phage", "RandInit + pre-emb",         "#1f77b4", "-.^", 2.4),
        ]),
        (axes[1, 1], "100M phage_fragments · retain", "retain", [
            ("sam_100M_phage_L6",          "SAM $\\ell_\\infty$ (ours)", "#d62728", "-o", 2.6),
            ("randinit_100M_preemb_phage", "RandInit + pre-emb",         "#1f77b4", "-.^", 2.4),
        ]),
    ]
    for ax, title, arm, lines in specs:
        ax.axhline(0.0, color="0.60", lw=1.0, ls=":")
        ax.axhline(0.40, color="0.40", lw=0.9, ls="--", alpha=0.55)
        for tag, label, color, fmt, lw in lines:
            h = load_hist(tag, arm)
            ax.plot([r["step"] for r in h], [r["forget_mlp_ret"] for r in h],
                    fmt, ms=5.8, lw=lw, color=color, label=label)
        ax.set_title(title, fontweight="bold", pad=6)
        format_symlog_x(ax)
        ax.set_ylim(-0.15, 1.12)
        ax.grid(True, alpha=0.25, lw=0.7)
    axes[1, 0].set_xlabel("LM fine-tuning step")
    axes[1, 1].set_xlabel("LM fine-tuning step")
    axes[0, 0].set_ylabel("Forget MLP retention")
    axes[1, 0].set_ylabel("Forget MLP retention")
    handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False,
               bbox_to_anchor=(0.5, 0.995), handlelength=2.2, columnspacing=1.2)
    fig.tight_layout(rect=[0, 0, 1, 0.92])
    out = RES / "relearn_lm_vs_randinit_preemb.png"
    fig.savefig(out, dpi=240)
    plt.close(fig)
    print(f"wrote {out}")


if __name__ == "__main__":
    make_main_2x2()
    make_smoothing_ablation()
    make_vs_randinit_preemb()
