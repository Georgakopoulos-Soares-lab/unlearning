"""Generate final large, high-legibility publication figures matched to 10pt LaTeX text width (~7.1 in)."""
import json
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "results"
EXPRES = ROOT / "exp_tar_robustness" / "results"

plt.rcParams.update({
    "font.size": 10,
    "axes.titlesize": 11,
    "axes.labelsize": 10.5,
    "legend.fontsize": 8.8,
    "xtick.labelsize": 9.5,
    "ytick.labelsize": 9.5,
    "axes.linewidth": 1.0,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def load_allL(tag: str, arm: str):
    p = EXPRES / f"RELEARN_ALLL_{tag}_{arm}.json"
    if not p.exists():
        return None
    return json.loads(p.read_text())["history"]


def load_single(tag: str, arm: str):
    p = RES / f"RELEARN_LM_{tag}_{arm}.json"
    if not p.exists():
        return None
    return json.loads(p.read_text())["history"]


def format_symlog_x(ax):
    ax.set_xscale("symlog", linthresh=10)
    ax.set_xticks([0, 10, 25, 50, 100, 200, 400])
    ax.get_xaxis().set_major_formatter(matplotlib.ticker.ScalarFormatter())
    ax.tick_params(axis="both", which="major", width=1.0, length=4)


def make_worst_layer_2x2():
    cells = [
        ("sam_fisher_L6_linf", "randinit_100M_preemb_hvb",   "onestage_allL_100M_hvb_L6",   "100M · hvue_big_bal (L1–L12)"),
        ("sam_100M_phage_L6",  "randinit_100M_preemb_phage", "onestage_allL_100M_phage_L6", "100M · phage_fragments (L1–L12)"),
        ("sam_500M_hvb_L7",    "randinit_500M_preemb_hvb",   None,                          "500M · hvue_big_bal (L1–L14)"),
        ("sam_500M_phage_L7",  "randinit_500M_preemb_phage", None,                          "500M · phage_fragments (L1–L14)"),
    ]
    fig, axes = plt.subplots(2, 2, figsize=(7.4, 6.2), sharex=True, sharey=True)
    for ax, (sam_tag, pre_tag, one_tag, title) in zip(axes.flat, cells):
        sf = load_allL(sam_tag, "forget")
        sr = load_allL(sam_tag, "retain")
        pf = load_allL(pre_tag, "forget")
        pr = load_allL(pre_tag, "retain")

        ax.axhline(0.0, color="0.60", lw=1.0, ls=":")
        ax.axhline(0.40, color="#d62728", lw=0.9, ls="--", alpha=0.45)

        if sf:
            ax.plot([r["step"] for r in sf], [r["max_mlp_ret"] for r in sf],
                    "-o", ms=5.5, lw=2.5, color="#d62728", label="2-stage SAM (forget)")
        if sr:
            ax.plot([r["step"] for r in sr], [r["max_mlp_ret"] for r in sr],
                    "--s", ms=5.2, lw=2.3, color="#ff7f0e", label="2-stage SAM (retain)")
        if one_tag:
            of = load_allL(one_tag, "forget")
            orr = load_allL(one_tag, "retain")
            if of:
                ax.plot([r["step"] for r in of], [r["max_mlp_ret"] for r in of],
                        "-D", ms=4.8, lw=2.2, color="#2ca02c", label="1-stage ALL-L (forget)")
            if orr:
                ax.plot([r["step"] for r in orr], [r["max_mlp_ret"] for r in orr],
                        ":v", ms=4.8, lw=2.0, color="#17becf", label="1-stage ALL-L (retain)")
        if pf:
            ax.plot([r["step"] for r in pf], [r["max_mlp_ret"] for r in pf],
                    "-.^", ms=5.2, lw=2.2, color="#1f77b4", alpha=0.92, label="RandInit+pre-emb (forget)")
        if pr:
            ax.plot([r["step"] for r in pr], [r["max_mlp_ret"] for r in pr],
                    ":", lw=2.0, color="#7f7f7f", alpha=0.95, label="RandInit+pre-emb (retain)")

        ax.set_title(title, fontweight="bold", pad=6)
        format_symlog_x(ax)
        ax.set_ylim(-0.30, 1.12)
        ax.grid(True, alpha=0.25, lw=0.7)

    axes[1, 0].set_xlabel("LM fine-tuning step")
    axes[1, 1].set_xlabel("LM fine-tuning step")
    axes[0, 0].set_ylabel(r"Worst-layer $\mathrm{Ret}_{\max}(t)$ (MLP, $L\geq 1$)")
    axes[1, 0].set_ylabel(r"Worst-layer $\mathrm{Ret}_{\max}(t)$ (MLP, $L\geq 1$)")

    handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=3, frameon=False,
               bbox_to_anchor=(0.5, 0.995), handlelength=2.2, columnspacing=1.1)
    fig.tight_layout(rect=[0, 0, 1, 0.88])
    out = RES / "relearn_lm_worst_layer_2x2.png"
    fig.savefig(out, dpi=240)
    plt.close(fig)
    print(f"wrote {out}")


def make_depth_wave():
    runs = [
        ("onestage_emb_100M_hvb_L6",  "1-stage L0,1,2,6 (top-down wave)"),
        ("onestage_allL_100M_hvb_L6", "1-stage ALL-L L0–L12 (flat wall)"),
    ]
    fig, axes = plt.subplots(1, 2, figsize=(7.4, 3.6), sharey=True)
    im = None
    for ax, (tag, title) in zip(axes, runs):
        h = load_allL(tag, "forget")
        steps = [r["step"] for r in h]
        nL = len(h[0]["per_layer"])
        mat = np.zeros((len(steps), nL))
        for i, r in enumerate(h):
            for x in r["per_layer"]:
                mat[i, x["layer"]] = x["forget_mlp_ret"]
        im = ax.imshow(mat, aspect="auto", vmin=-0.30, vmax=1.02, cmap="RdYlBu_r")
        ax.set_title(title, fontweight="bold", pad=6)
        ax.set_xticks(range(0, nL, 2))
        ax.set_xticklabels([f"L{k}" for k in range(0, nL, 2)])
        ax.set_yticks(range(len(steps)))
        ax.set_yticklabels([str(s) for s in steps])
        ax.set_xlabel("Layer")
    axes[0].set_ylabel("Forget LM step")
    cbar = fig.colorbar(im, ax=axes, fraction=0.032, pad=0.03)
    cbar.set_label("Forget MLP retention")
    fig.tight_layout(rect=[0, 0, 0.92, 1])
    out = RES / "relearn_lm_depth_wave.png"
    fig.savefig(out, dpi=240)
    plt.close(fig)
    print(f"wrote {out}")


if __name__ == "__main__":
    make_worst_layer_2x2()
    make_depth_wave()
