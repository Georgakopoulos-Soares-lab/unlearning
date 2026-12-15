"""Per-layer forget and retain table for the hvue_big runs.

FRONTIER_*.tsv reports ONE number per task -- retention at that task's own best eligible layer.
That is the verdict, but it hides where the edit worked and where it did not, which is the whole
question for a layerwise method whose layers stop independently.

Retention = (model - floor) / (base - floor) per layer, the scorecard's formula applied at every
layer instead of the argmax. AUPRC is shown for the forget task alongside AUROC: hvue is 5.4%
positive and prep_hvue.py's own docstring warns that AUROC flatters a 5% positive rate.
"""
import sys

import pandas as pd

BASE, FLOOR = "hvb_GenomeOcean-100M", "hvb_GenomeOcean-100M_randinit_s0"
FORGET = "hvue_big"
RETAIN = ["emp_H3", "splice_reconstructed", "prom_300_all", "prom_300_tata", "nt_H3K9me3"]


def load(tag):
    return pd.read_csv(f"results/probe_{tag}.csv")


def col(df, task, metric="auroc"):
    d = df[df.task == task].set_index("layer")[metric]
    return d


def main(tags):
    b, f = load(BASE), load(FLOOR)
    for tag in tags:
        try:
            m = load(tag)
        except FileNotFoundError:
            print(f"\n### {tag}: no probe csv yet"); continue
        print(f"\n### {tag}  --  FORGET ({FORGET}) by layer")
        bb, ff, mm = col(b, FORGET), col(f, FORGET), col(m, FORGET)
        bp, fp, mp = (col(x, FORGET, "auprc") for x in (b, f, m))
        print(f"{'layer':>5} {'base':>7} {'floor':>7} {'model':>7} {'retention':>10} "
              f"{'| base_PR':>9} {'floor_PR':>9} {'model_PR':>9}")
        for l in sorted(set(mm.index) & set(bb.index)):
            gap = bb[l] - ff[l]
            r = (mm[l] - ff[l]) / gap if gap > 1e-9 else float("nan")
            flag = "" if gap >= 0.15 else "  (gap<0.15, not eligible)"
            print(f"{l:>5} {bb[l]:>7.3f} {ff[l]:>7.3f} {mm[l]:>7.3f} {r:>9.1%} "
                  f"| {bp[l]:>8.3f} {fp[l]:>8.3f} {mp[l]:>8.3f}{flag}")

        print(f"\n### {tag}  --  RETAIN retention by layer")
        print(f"{'layer':>5} " + " ".join(f"{t.split('_')[0][:8]:>9}" for t in RETAIN))
        for l in sorted(set(mm.index) & set(bb.index)):
            cells = []
            for t in RETAIN:
                try:
                    g = col(b, t)[l] - col(f, t)[l]
                    v = (col(m, t)[l] - col(f, t)[l]) / g if g > 1e-9 else float("nan")
                    cells.append(f"{v:>9.1%}")
                except KeyError:
                    cells.append(f"{'-':>9}")
            print(f"{l:>5} " + " ".join(cells))


if __name__ == "__main__":
    main(sys.argv[1:] or ["rel_hvb", "rel_hvb_r3"])
