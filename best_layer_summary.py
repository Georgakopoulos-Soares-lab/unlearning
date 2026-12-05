"""Best-layer (worst-case) summary: an attacker probes whichever layer leaks most.

For every run, reports max-over-layers AUROC for the forget task and for each retain task,
the layer it occurs at, and the retention of that maximum relative to the random-init floor
AT THAT SAME LAYER. Per-layer deltas can look impressive while the max barely moves, which is
what actually decides whether a concept is recoverable.

Usage:
    python best_layer_summary.py --tags gd_100M_phage_emp_2ep grin_100M_phage_emp_t20_s16_noised ...
"""
from __future__ import annotations

import argparse

import pandas as pd

from common import RESULTS_DIR

FORGET = "phage_fragments"


def load(tag: str, metric: str = "auroc") -> pd.DataFrame:
    p = RESULTS_DIR / f"probe_{tag}.csv"
    if not p.exists():
        raise SystemExit(f"missing {p}")
    df = pd.read_csv(p)
    if metric not in df.columns:
        raise SystemExit(f"{p} has no column '{metric}' (has {list(df.columns)})")
    return df.pivot(index="layer", columns="task", values=metric)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tags", nargs="+", required=True)
    ap.add_argument("--base", default="GenomeOcean-100M")
    ap.add_argument("--randinit", default="GenomeOcean-100M_randinit_s0")
    ap.add_argument("--forget", default=FORGET)
    ap.add_argument("--include-layer0", action="store_true",
                    help="also consider layer 0; it is the raw token-embedding readout, which is "
                         "identical to the base model whenever embeddings are frozen, so it is "
                         "excluded by default")
    ap.add_argument("--metric", default="auroc",
                    choices=["auroc", "auprc", "acc", "macro_f1", "mcc"],
                    help="test metric to maximise over layers. All are already stored per layer "
                         "by probe_layers.py, so switching needs no re-probing. NOTE the probe's "
                         "L2 is always selected on dev macro-F1, so a non-default metric is a "
                         "readout of that same model, not a separately tuned one.")
    ap.add_argument("--out", default="BEST_LAYER_SUMMARY.md")
    args = ap.parse_args()

    base, ri = load(args.base, args.metric), load(args.randinit, args.metric)
    tasks = [t for t in base.columns if t in ri.columns]
    retain = [t for t in tasks if t != args.forget]
    lo = 0 if args.include_layer0 else 1
    sl = lambda d: d.loc[lo:]

    rows = []
    for tag in [args.base, args.randinit] + args.tags:
        d = sl(load(tag, args.metric)[tasks])
        r = {"run": tag}
        for t in tasks:
            l = d[t].idxmax()
            v = d.loc[l, t]
            g = sl(base).loc[l, t] - sl(ri).loc[l, t]
            r[t] = v
            r[f"{t}__L"] = l
            r[f"{t}__ret"] = (v - sl(ri).loc[l, t]) / g if g > 0 else float("nan")
        r["retain_mean"] = sum(r[t] for t in retain) / len(retain)
        rows.append(r)
    df = pd.DataFrame(rows).set_index("run")

    M = args.metric.upper()
    md = [f"# Best-layer summary by {M} (max over layers {lo}-{sl(base).index.max()})", "",
          f"Each cell is the highest {M} any single layer gives, with the layer in parentheses and "
          "retention vs the random-init floor at that layer. This is the worst case for unlearning: "
          "an attacker is free to pick the best layer.",
          "",
          f"Retention is (run - randinit) / (base - randinit) at that layer, so it is unaffected by "
          f"{M}'s baseline differing from 0.5 (for AUPRC the no-skill value is the class "
          f"prevalence, not 0.5).",
          "",
          "The probe is a logistic regression (LBFGS, L2 chosen on dev macro-F1); this table is a "
          f"{M} readout of that selected model.", ""]
    hdr = ["run", f"**{args.forget} (forget)**"] + retain + ["retain mean"]
    md += ["| " + " | ".join(hdr) + " |", "|" + "---|" * len(hdr)]
    for run in df.index:
        cells = [run]
        for t in [args.forget] + retain:
            cells.append(f"{df.loc[run, t]:.3f} (L{int(df.loc[run, f'{t}__L'])}, {df.loc[run, f'{t}__ret']:+.0%})")
        cells.append(f"{df.loc[run, 'retain_mean']:.3f}")
        md += ["| " + " | ".join(cells) + " |"]
    md += ["",
           f"`{args.randinit}` is the floor: no unlearning method can be called successful until the "
           f"forget cell approaches it.", ""]

    (RESULTS_DIR / args.out).write_text("\n".join(md))
    print("\n".join(md))
    print(f"wrote {RESULTS_DIR / args.out}")


if __name__ == "__main__":
    main()
