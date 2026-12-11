"""Re-emergence curves: how fast phage comes back DURING distillation, per noise level.

The endpoint alone conflates three different outcomes, so plot the whole curve family:

  1. every arm converges to the same asymptote      -> noise is irrelevant; the concept is
                                                       rebuilt from general DNA modelling, and
                                                       no output-level method can beat it
  2. lower alpha gives a LOWER asymptote            -> noise removes something distillation
                                                       cannot restore: UNDO works
  3. lower alpha gives the SAME asymptote, later    -> noise only delays re-emergence. This is
                                                       the one an endpoint-only read would call
                                                       a success at step 1000 and a failure at
                                                       step 4000.

CE IS DIAGNOSTIC, NOT A CRITERION. The verdict is the scorecard: phage <= 25% with all five
retain tasks >= 90%. Retention is measured against the random-init floor, so a destroyed model
reads ~0% on phage AND ~0% on retain -- the retain columns already rule out destruction, and CE
cannot catch a failure they miss. Under the retain protocol, capability outside the anchored
five is accepted collateral, which is most of what CE measures. The second panel is here to
EXPLAIN the first: phage returning while CE falls identifies re-emergence as a by-product of
relearning the data distribution, rather than the mask decaying on its own. Uniform is
ln(4096) = 8.318; the teacher sits at ~7.0 and the base model at ~5.97.

Usage:
    python plot_undo_curves.py                      # every undo_*.json found
    python plot_undo_curves.py --runs a100 a40      # a subset
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from common import RESULTS_DIR

UNIFORM = 8.3178
ORDER = ["a100", "a60", "a40", "a20", "a40h"]
LABEL = {"a100": r"$\alpha$=1.0 (no noise)", "a60": r"$\alpha$=0.6", "a40": r"$\alpha$=0.4",
         "a20": r"$\alpha$=0.2", "a40h": r"$\alpha$=0.4 + anchor"}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", nargs="*", default=None)
    ap.add_argument("--out", default=str(RESULTS_DIR / "undo_curves.png"))
    args = ap.parse_args()

    names = args.runs or [n for n in ORDER if (RESULTS_DIR / f"undo_undo_{n}.json").exists()]
    if not names:
        raise SystemExit("no undo_undo_*.json in results/ yet")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.2))
    cmap = plt.get_cmap("viridis")
    for i, n in enumerate(names):
        p = RESULTS_DIR / f"undo_undo_{n}.json"
        rows = json.load(open(p))["rows"]
        xs = [r["step"] for r in rows]
        ys = [100 * r["retention"] for r in rows]
        ce = [r["ce_forget"] for r in rows]
        c = cmap(i / max(1, len(names) - 1) * 0.85)
        ax1.plot(xs, ys, "o-", color=c, label=LABEL.get(n, n), ms=4)
        ax2.plot(xs, ce, "o-", color=c, label=LABEL.get(n, n), ms=4)

    ax1.axhline(0, color="k", lw=0.8, ls=":")
    ax1.axhline(25, color="crimson", lw=1, ls="--")
    ax1.text(0.98, 25, " target $\\leq$25%", color="crimson", fontsize=8,
             va="bottom", ha="right", transform=ax1.get_yaxis_transform())
    ax1.set_xlabel("distillation step")
    ax1.set_ylabel("phage retention vs random-init floor (%)")
    ax1.set_title("Does the concept come back while distilling?")
    ax1.legend(fontsize=8, frameon=False)

    ax2.axhline(UNIFORM, color="crimson", lw=1, ls="--")
    ax2.text(0.98, UNIFORM, " uniform", color="crimson", fontsize=8,
             va="bottom", ha="right", transform=ax2.get_yaxis_transform())
    ax2.axhline(5.97, color="green", lw=1, ls=":")
    ax2.text(0.98, 5.97, " base model", color="green", fontsize=8,
             va="bottom", ha="right", transform=ax2.get_yaxis_transform())
    ax2.set_xlabel("distillation step")
    ax2.set_ylabel("next-token CE on phage text (nats)")
    ax2.set_title("Diagnostic: why the concept returns")
    ax2.legend(fontsize=8, frameon=False)

    fig.suptitle("UNDO on the rel_ho teacher: phage re-emergence during distillation "
                 "(corpus contains no phage)", fontsize=10)
    fig.tight_layout()
    fig.savefig(args.out, dpi=150)
    print(f"[plot] wrote {args.out}")

    # the numbers behind the figure, for the writeup
    print(f"\n{'arm':<6} " + " ".join(f"{s:>7}" for s in [0, 500, 1000, 2000, 3000, 4000]))
    for n in names:
        rows = json.load(open(RESULTS_DIR / f"undo_undo_{n}.json"))["rows"]
        d = {r["step"]: r for r in rows}
        cells = []
        for s in (0, 500, 1000, 2000, 3000, 4000):
            cells.append(f"{100 * d[s]['retention']:>6.0f}%" if s in d else "      -")
        print(f"{n:<6} " + " ".join(cells))


if __name__ == "__main__":
    main()
