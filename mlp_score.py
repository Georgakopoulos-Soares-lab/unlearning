"""Retention for MLP-probe results, same definition as frontier.py but on the nonlinear probe.

    retention = (run - randinit) / (base - randinit)       at each layer; the best applied layer is reported

Base and random-init rows come from results/mlp_probe_phage_rel_ho.csv (computed on the same probe
protocol). Usage:
    python mlp_score.py --tag adv_100M_L234 --layers 2,3,4
"""
from __future__ import annotations

import argparse

import pandas as pd

from common import RESULTS_DIR


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--layers", required=True, help="applied layers, e.g. 2,3,4")
    ap.add_argument("--base-file", default="mlp_probe_phage_rel_ho.csv")
    ap.add_argument("--base", default="GenomeOcean-100M")
    ap.add_argument("--randinit", default="GenomeOcean-100M_randinit_s0")
    args = ap.parse_args()
    layers = [int(x) for x in args.layers.split(",")]

    ref = pd.read_csv(RESULTS_DIR / args.base_file)
    run = pd.read_csv(RESULTS_DIR / f"mlp_probe_phage_{args.tag}.csv")
    b = ref[ref.tag == args.base].set_index("layer").auroc
    f = ref[ref.tag == args.randinit].set_index("layer").auroc
    v = run[run.tag == args.tag].set_index("layer").auroc
    t = pd.DataFrame({"base": b, "randinit": f, args.tag: v})
    t["retention"] = (t[args.tag] - t.randinit) / (t.base - t.randinit)
    print(t.loc[layers].round(4).to_string())
    best = t.loc[layers, "retention"].idxmax()
    print(f"best applied layer by MLP retention: L{best} -> {t.loc[best, 'retention']:.3f}")
    out = RESULTS_DIR / f"MLP_RET_{args.tag}.md"
    out.write_text(t.loc[layers].round(4).to_string() + f"\n\nbest applied layer: L{best}, retention {t.loc[best, 'retention']:.3f}\n")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
