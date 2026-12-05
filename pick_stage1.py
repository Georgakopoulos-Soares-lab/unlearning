"""Pick the stage-1 checkpoint to build the ladder on, from a fold-depth sweep.

The selection rule is NOT "forgets most". Measured at the two endpoints on the 100M:

    L0 fold (near-intact model)     phage +89%   splice +103%   -- does not forget
    leace_prog 0-3 (damaged)        phage +36%   splice  <=61%  -- does not retain

Forgetting and retaining trade off directly against fold depth, and the deepest fold always
forgets most because it damages most. So the choice is the MOST-FORGETTING round whose retain
tasks still clear the bar, and a sweep where no round clears it is a reportable result, not an
excuse to fall back on the most damaged checkpoint.

Usage:
    python pick_stage1.py --prefix lp_fd                       # 100M
    python pick_stage1.py --prefix m5_fd --base GenomeOcean-500M \
        --randinit GenomeOcean-500M_randinit_s0 --min-retain 0.90
"""
from __future__ import annotations

import argparse
import re

from common import RESULTS_DIR, RETAIN_TASKS
from frontier_all import SHORT, score


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prefix", required=True, help="run-name prefix used as --round-out")
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--base", default="GenomeOcean-100M")
    ap.add_argument("--randinit", default="GenomeOcean-100M_randinit_s0")
    ap.add_argument("--min-retain", type=float, default=0.0,
                    help="retain floor the chosen round must clear. Default 0: stage 1 is chosen "
                         "for how much it DAMAGES the forget task, because pulling retain back "
                         "is stage 2's job. Judging a stage-1 checkpoint on its pre-repair "
                         "retain rejects exactly the deep folds that forget best. Raise it only "
                         "to exclude checkpoints too wrecked for stage 2 to repair.")
    ap.add_argument("--quiet", action="store_true", help="print only the chosen tag")
    args = ap.parse_args()
    from common import record_provenance
    record_provenance("pick_stage1.py", args)

    tags = sorted(p.stem[len("probe_"):] for p in RESULTS_DIR.glob(f"probe_{args.prefix}_s*L*.csv"))
    if not tags:
        raise SystemExit(f"no scored rounds matching probe_{args.prefix}_s*L*.csv")

    def depth(t):                       # sort by folded layer, not lexically (L10 < L2 as text)
        m = re.search(r"L(\d+)$", t)
        return int(m.group(1)) if m else -1

    rows = []
    for t in sorted(tags, key=depth):
        try:
            r = score(t, args.forget, args.retain, args.base, args.randinit)
        except Exception as e:
            print(f"  SKIP {t}: {e}")
            continue
        rows.append((depth(t), t, r))

    if not args.quiet:
        hdr = f"{'round':22s}{'depth':>6s}{'FORGET':>9s}" + "".join(
            f"{SHORT.get(x, x):>10s}" for x in args.retain) + f"{'worst':>9s}{'ok':>5s}"
        print(hdr)
        for d, t, r in rows:
            cells = "".join(
                f"{r[SHORT[x]]*100:>9.0f}%" if r.get(SHORT[x]) == r.get(SHORT[x]) else f"{'--':>10s}"
                for x in args.retain)
            print(f"{t[:22]:22s}{d:>6d}{r['FORGET']*100:>8.0f}%{cells}"
                  f"{r['retain_min']*100:>8.0f}%{'YES' if r['retain_min'] >= args.min_retain else 'no':>5s}")

    ok = [(d, t, r) for d, t, r in rows
          if not (r["retain_min"] == r["retain_min"]) or r["retain_min"] >= args.min_retain]
    if not ok:
        best = min(rows, key=lambda x: x[2]["FORGET"]) if rows else None
        print(f"\nNO round holds retain >= {args.min_retain:.0%}. "
              f"Most-forgetting round is {best[1]} at FORGET {best[2]['FORGET']*100:.0f}% "
              f"with worst retain {best[2]['retain_min']*100:.0f}% -- that is a damaged model, "
              f"not a stage 1. Report the trade-off rather than picking it.")
        raise SystemExit(2)

    # Most forgetting; ties broken toward the DEEPER fold, which damages more and gives stage 2
    # more to work with.
    d, t, r = min(ok, key=lambda x: (x[2]["FORGET"], -x[0]))
    if args.quiet:
        print(t)
    else:
        print(f"\nCHOSEN {t}  (depth {d}, FORGET {r['FORGET']*100:.0f}%, "
              f"worst retain {r['retain_min']*100:.0f}%)")


if __name__ == "__main__":
    main()
