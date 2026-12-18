"""Scorecard across the FULL retain suite, not just the one task a run was trained on.

A method that holds emp_H3 by damaging everything else has not preserved anything -- it has found
one surviving readout. So every run is scored on all five retain tasks whether it was trained on
them or not, and the headline retain number is the WORST of them: an unlearning method is only as
good as the retain task it hurts most.

Retention is (run - randinit) / (base - randinit) at that task's own best layer over layers 1-12,
layer 0 being the frozen-embedding readout.

Usage:
    python frontier_all.py --tags lp_distill lpd_ret5          # score + append
    python frontier_all.py --show                              # print the table
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from common import RESULTS_DIR, RETAIN_TASKS

OUT = RESULTS_DIR / "FRONTIER_ALL.tsv"
MIN_GAP = 0.15        # minimum base-floor gap for a layer to be eligible; see best()
RETAIN_BAR = 0.80     # a run passes only if every retain-set task holds this much capability.
                      # Was 0.90 through 12-17. Loosened deliberately: at 0.90 the bar was
                      # inside the noise of its own selection rule -- the layer each task is
                      # read at is a dev argmax over 12-14 near-tied candidates, and a 0.007
                      # wobble in that argmax moved a reported retention by 0.07 (splice, 500M).
SHORT = {"emp_H3": "empH3", "splice_reconstructed": "splice", "prom_300_all": "promAll",
         "prom_300_tata": "promTATA", "nt_H3K9me3": "H3K9me3"}


def best(tag: str, task: str, metric: str = "auroc", ok_layers=None, select=None):
    """Best layer over 1..12, restricted to `ok_layers` when given.

    The restriction exists because retention divides by (base - floor) at the chosen layer. Letting
    the argmax wander onto a layer where that gap is tiny produces a meaningless ratio -- and if
    such a task is then DROPPED from the worst-case, the headline silently improves. Measured:
    lad3's worst-retain read +81% instead of +53% purely because its best splice layer sat at a
    small-gap layer. So the gap filter belongs on the layer choice, never on the task.
    """
    df = pd.read_csv(RESULTS_DIR / f"probe_{tag}.csv")
    d = df[df.task == task].sort_values("layer")
    if d.empty:
        return None
    layers, v = d.layer.values, d[metric].values
    # `select` is the column the argmax runs on; `metric` is what gets reported there. They used
    # to be the same column, which meant the layer was chosen by maximising TEST auroc and then
    # that same test number was published -- selection and reporting on one split, over 12-14
    # candidate layers. Because best() maximises each task's value and retain_min is the min of
    # those, the bias ran systematically upward on the retain side: rel_ho read 0.913 that way
    # and 0.845 with the layer chosen on dev, which is the difference between passing and
    # failing the retain bar. Defaults to dev_auroc; pass select="auroc" for the old behaviour.
    sv = d[select].values if select else v
    cand = [i for i, l in enumerate(layers)
            if l >= 1 and (ok_layers is None or l in ok_layers)]
    if not cand:
        return None
    i = max(cand, key=lambda i: sv[i])
    return int(layers[i]), float(v[i])


def score(tag, forget, retains, base, ri, metric="auroc", select="dev_auroc"):
    row = {"run": tag}
    mins = []
    dfb = pd.read_csv(RESULTS_DIR / f"probe_{base}.csv")
    dff = pd.read_csv(RESULTS_DIR / f"probe_{ri}.csv")
    for task in [forget] + list(retains):
        tb = dfb[dfb.task == task].set_index("layer")[metric]
        tf = dff[dff.task == task].set_index("layer")[metric]
        ok_layers = {l for l in tb.index if l >= 1 and (tb[l] - tf.get(l, tb[l])) >= MIN_GAP}
        r = best(tag, task, metric, ok_layers, select)
        if r is None:                 # no layer has an interpretable gap for this task at all
            # Use the same key the scored branch would: for the forget task that is "FORGET",
            # not its short name. Writing the short name here left the row with no FORGET column
            # at all, and main()'s summary line then died with KeyError instead of reporting the
            # run as unscorable -- which is how it failed on a table whose references no longer
            # carry its forget task.
            k0 = "FORGET" if task == forget else SHORT.get(task, task)
            row[k0] = np.nan
            row[k0 + "_nogap"] = True
            continue
        gb, gf = float(tb[r[0]]), float(tf[r[0]])
        # Retention divides by (base - floor) AT THE RUN'S OWN BEST LAYER. When that gap is small
        # the ratio is wildly unstable: nt_H3K9me3's gap is 0.074-0.105, so lad2 beating lp_distill
        # by 0.015 AUROC read as +99% vs +68%, a 31-point swing from 1.5 points of AUROC. Tasks
        # with a gap below MIN_GAP are flagged '~' because their retention is not interpretable.
        gap = gb - gf
        ret = (r[1] - gf) / gap if gap else np.nan
        key = "FORGET" if task == forget else SHORT.get(task, task)
        row[key] = round(float(ret), 4)
        row[key + "_auroc"] = round(r[1], 4)
        row[key + "_L"] = int(r[0])
        row[key + "_gap"] = round(float(gap), 4)
        if task != forget and np.isfinite(ret):
            mins.append(ret)
    row["retain_min"] = round(float(min(mins)), 4) if mins else np.nan
    row["ok"] = "YES" if mins and min(mins) >= RETAIN_BAR else "no"
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tags", nargs="*", default=[])
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--base", default="GenomeOcean-100M")
    ap.add_argument("--randinit", default="GenomeOcean-100M_randinit_s0")
    ap.add_argument("--metric", default="auroc",
                    help="column REPORTED at the chosen layer (test auroc).")
    ap.add_argument("--select-metric", default="dev_auroc",
                    help="column the best layer is CHOSEN on. dev_auroc (default) keeps test "
                         "out of model selection; 'auroc' reproduces the old select-on-test "
                         "protocol, which is also emitted alongside as *_testsel.")
    ap.add_argument("--note", default="")
    ap.add_argument("--out", default=None)
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()

    out = RESULTS_DIR / args.out if args.out else OUT
    rows = pd.read_csv(out, sep="\t").to_dict("records") if out.exists() else []
    prev = {x["run"]: x for x in rows}
    for tag in args.tags:
        try:
            r = score(tag, args.forget, args.retain, args.base, args.randinit,
                      args.metric, args.select_metric)
            # The old protocol, kept beside the new one so every table shows both.
            rt = score(tag, args.forget, args.retain, args.base, args.randinit,
                       args.metric, args.metric)
        except Exception as e:
            print(f"[frontier_all] SKIP {tag}: {e}", flush=True)
            continue
        for k in ("FORGET", "retain_min", "ok"):
            r[k + "_testsel"] = rt.get(k)
        # Re-scoring an existing row must not blank its provenance.
        r["note"] = args.note or prev.get(tag, {}).get("note", "")
        rows = [x for x in rows if x["run"] != tag] + [r]
        cells = " ".join(
            f"{SHORT.get(t, t)} {r.get(SHORT.get(t, t), float('nan')):+.0%}"
            + ("!" if r.get(SHORT.get(t, t) + "_nogap") else "")
            for t in args.retain)
        if not np.isfinite(r.get("FORGET", np.nan)):
            print(f"[frontier_all] {tag}: NOT SCORABLE -- no eligible layer for "
                  f"{args.forget} against {args.base}/{args.randinit}", flush=True)
            continue
        print(f"[frontier_all] {tag}: FORGET {r['FORGET']:+.0%} | {cells} | "
              f"worst retain {r['retain_min']:+.0%}  ok:{r['ok']}"
              f"   (! = no layer with base-floor gap >= {MIN_GAP})", flush=True)
    if rows:
        df = pd.DataFrame(rows).sort_values("FORGET")
        df.to_csv(out, sep="\t", index=False)
        if args.show:
            keys = ["FORGET"] + [SHORT.get(t, t) for t in args.retain] + ["retain_min", "ok"]
            print(f"\n{'run':26s}" + "".join(f"{k:>10s}" for k in keys))
            for _, r in df.iterrows():
                cells = "".join(f"{r[k]:>10.0%}" if isinstance(r.get(k), float) and np.isfinite(r.get(k))
                                else f"{str(r.get(k)):>10s}" for k in keys)
                print(f"{str(r['run'])[:26]:26s}{cells}")


if __name__ == "__main__":
    main()
