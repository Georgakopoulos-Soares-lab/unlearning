"""Compare unlearned checkpoints against BOTH the pretrained base and the random-init floor.

A probe AUROC is only meaningful relative to the random-init control: mean-pooled features of an
untrained model already carry token-composition signal (phage ~0.86 at layer 0), so "AUROC 0.74"
can mean "mostly erased" or "barely touched" depending on where that floor sits.

Retention r = (run - randinit) / (base - randinit), per layer per task:
    r = 1.0  -> the run keeps all of the signal pretraining added
    r = 0.0  -> the run is back at the random-init floor (concept fully gone)
    r < 0    -> below the floor (noise destroyed composition signal too)

Usage:
    python compare_to_randinit.py --tags grin_100M_phage_emp_t20_s16_noised ...
"""
from __future__ import annotations

import argparse

import pandas as pd

from common import RESULTS_DIR


def load(tag: str) -> pd.DataFrame:
    p = RESULTS_DIR / f"probe_{tag}.csv"
    if not p.exists():
        raise SystemExit(f"missing {p}")
    return pd.read_csv(p).pivot(index="layer", columns="task", values="auroc")


def fmt(piv: pd.DataFrame, signed: bool = False, pct: bool = False) -> list[str]:
    f = (lambda v: f"{v:+.0%}") if pct else ((lambda v: f"{v:+.3f}") if signed else (lambda v: f"{v:.3f}"))
    out = ["| layer | " + " | ".join(piv.columns) + " |", "|" + "---|" * (len(piv.columns) + 1)]
    for l in piv.index:
        out.append("| " + " | ".join([str(l)] + [f(v) for v in piv.loc[l]]) + " |")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tags", nargs="+", required=True, help="unlearned run tags to compare")
    ap.add_argument("--base", default="GenomeOcean-100M")
    ap.add_argument("--randinit", default="GenomeOcean-100M_randinit_s0")
    ap.add_argument("--out", default="RANDINIT_COMPARISON.md")
    args = ap.parse_args()

    base, ri = load(args.base), load(args.randinit)
    tasks = [t for t in base.columns if t in ri.columns]
    base, ri = base[tasks], ri[tasks]
    gain = base - ri

    md = ["# Unlearned checkpoints vs the random-init floor", "",
          "`retention = (run - randinit) / (base - randinit)`: 1.0 = signal fully intact, "
          "0.0 = back at the untrained floor, negative = pushed below it (composition signal damaged too).",
          "", "## Reference: pretraining gain (base - randinit)", ""] + fmt(gain, signed=True) + [""]

    summary = []
    for tag in args.tags:
        run = load(tag)[tasks]
        md += [f"## {tag}", "", "AUROC", ""] + fmt(run) + ["", "Retention vs random-init floor", ""] \
            + fmt((run - ri) / gain, pct=True) + [""]
        last = run.index.max()
        summary.append({"run": tag, **{t: ((run - ri) / gain).loc[last, t] for t in tasks}})

    s = pd.DataFrame(summary).set_index("run")
    md += [f"## Retention at the final layer (L{base.index.max()})", "",
           "| run | " + " | ".join(s.columns) + " |", "|" + "---|" * (len(s.columns) + 1)]
    for r in s.index:
        md += ["| " + " | ".join([r] + [f"{v:+.0%}" for v in s.loc[r]]) + " |"]
    md += [""]

    (RESULTS_DIR / args.out).write_text("\n".join(md))
    print("\n".join(md[-len(s) - 5:]))
    print(f"\nwrote {RESULTS_DIR / args.out}")


if __name__ == "__main__":
    main()
