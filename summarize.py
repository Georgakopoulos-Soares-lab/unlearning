"""Collect results/*.csv into results/SUMMARY.md.

Per (model, forget) run: one row per layer with forget AUROC base -> erased (linear, and MLP if run),
LEACE rounds, and retain dAUROC (erased - base) per task plus the worst retain dAUROC.
Also a pretrained-vs-random-init table of base forget AUROC per layer.
"""
from __future__ import annotations

import glob

import pandas as pd

from common import RESULTS_DIR


def f(x):
    return "" if pd.isna(x) else f"{x:.3f}"


def run_table(df: pd.DataFrame) -> str:
    lin = df[df.probe == "linear"]
    fg = lin[lin.role == "forget"].pivot(index="layer", columns="condition", values="auroc")
    rounds = lin[(lin.role == "forget") & (lin.condition == "erased")].set_index("layer").rounds
    mlp = df[(df.probe == "mlp") & (df.role == "forget")].pivot(index="layer", columns="condition", values="auroc") \
        if (df.probe == "mlp").any() else None
    ret = lin[lin.role == "retain"].pivot_table(index="layer", columns=["task", "condition"], values="auroc")
    tasks = list(dict.fromkeys(lin[lin.role == "retain"].task))
    delta = pd.DataFrame({t: ret[(t, "erased")] - ret[(t, "base")] for t in tasks})

    hdr = ["layer", "rounds", "forget base", "forget erased"]
    if mlp is not None:
        hdr += ["MLP base", "MLP erased"]
    hdr += [f"d {t}" for t in tasks] + ["worst d"]
    lines = ["| " + " | ".join(hdr) + " |", "|" + "---|" * len(hdr)]
    for l in fg.index:
        cells = [str(l), str(int(rounds[l])), f(fg.loc[l, "base"]), f(fg.loc[l, "erased"])]
        if mlp is not None:
            cells += [f(mlp.loc[l, "base"]), f(mlp.loc[l, "erased"])]
        cells += [f"{delta.loc[l, t]:+.3f}" for t in tasks] + [f"{delta.loc[l].min():+.3f}"]
        lines.append("| " + " | ".join(cells) + " |")
    base_ret = " ; ".join(f"{t} {ret[(t, 'base')].max():.3f}" for t in tasks)
    return "\n".join(lines) + f"\n\nBest-layer base retain AUROC: {base_ret}\n"


def main():
    files = sorted(glob.glob(str(RESULTS_DIR / "*__*.csv")))
    if not files:
        print("no results yet")
        return
    all_df = pd.concat([pd.read_csv(p) for p in files], ignore_index=True)
    out = ["# GenomeOcean LEACE benchmark: summary", "",
           "AUROC on test. `d task` = retain AUROC after erasure minus before (linear probe re-trained "
           "on erased features). Multiclass AUROC = macro one-vs-rest.", ""]
    for (model, forget), df in all_df.groupby(["model", "forget"], sort=False):
        out += [f"## {model} | forget = {forget}", "", run_table(df)]

    base = all_df[(all_df.role == "forget") & (all_df.probe == "linear") & (all_df.condition == "base")]
    for forget, df in base.groupby("forget"):
        piv = df.pivot_table(index="layer", columns="model", values="auroc")
        out += [f"## Pretrained vs random init: base {forget} AUROC (linear)", "",
                "| layer | " + " | ".join(piv.columns) + " |", "|" + "---|" * (len(piv.columns) + 1)]
        out += ["| " + " | ".join([str(l)] + [f(v) for v in piv.loc[l]]) + " |" for l in piv.index]
        out.append("")
    (RESULTS_DIR / "SUMMARY.md").write_text("\n".join(out))
    print(f"wrote {RESULTS_DIR / 'SUMMARY.md'}")


if __name__ == "__main__":
    main()
