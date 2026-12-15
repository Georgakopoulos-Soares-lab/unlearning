#!/bin/bash
# run_regedit_hvue.sh -- regedit_layerwise on the SECOND forget set, hvue_host_tropism.
#
# WHY. rel_ho is the best suppression this project has produced (13% phage, every retain >= 91%)
# and it does not survive relearning: 10 steps on data containing NO phage restore 84%. Before
# concluding anything general about regression editing, it has to be shown on a second concept.
# hvue is the right second test: a different direction in a different part of the network, and
# the fold ladder already struggled on it (+69..87% retained) where phage reached 22-40%.
#
# TWO DIFFERENCES FROM rel_ho, both forced by the task.
#
# 1. --fit-outside-probe, not --fit-outside-scorer. hvue's train split is EXACTLY 20000 rows and
#    the scorer takes min(20000, len) = all of them, so there is no pool outside it and the
#    rel_ho flag crashes. What actually mattered in rel_ho was that the probe deciding when to
#    stop is out of sample for LEACE -- rel_all's probe was trained on the eraser's own rows and
#    read 0.1-0.15 AUROC optimistic, which is why it scored +48% while every layer "reached the
#    floor". --fit-outside-probe keeps that: probe rows and fit rows are disjoint. Both sit
#    inside the scorer's rows, so the probe-size optimism is gone and only shared-population
#    overlap remains. That is a WEAKER guarantee than rel_ho had, and it is stated in the note.
#
# 2. POSITIVES ARE SCARCE: 1074 of 20000 train rows (5.4%), 303/4000 dev, 141/4000 TEST. LEACE's
#    direction is estimated from the positives, so the split below gives the eraser ~432 and the
#    probe ~648 -- against ~4000 for phage. run_hvue_100m.sh reached the same conclusion for the
#    fold and spent the whole split on it. Here the honest-probe requirement forces a split, and
#    the cost is a noisier direction. 141 test positives also make the test AUROC itself noisy;
#    treat small dev/test gaps as within noise.
#
# FLOOR. Only probe_hv6_* carries hvue_host_tropism; the stock randinit reference does not.
# SCORING. FRONTIER_HVUE.tsv, hv6 references, phage scored as EXTRA collateral (not anchored),
# matching run_hvue_100m.sh: both tasks are viral, so whether erasing host tropism drags phage
# down is the question this forget set exists to ask.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
NAME=${NAME:-rel_hv}
MODEL=${MODEL:-100M}
FORGET=hvue_host_tropism
BASE=hv6_GenomeOcean-${MODEL}
RANDINIT=hv6_GenomeOcean-${MODEL}_randinit_s0
FLOOR=results/probe_${RANDINIT}.csv

for f in "data/$FORGET/train.csv" "$FLOOR" "results/probe_${BASE}.csv"; do
  [ -e "$f" ] || { echo "MISSING $f"; exit 1; }
done

$PY regedit_layerwise.py --model "$MODEL" --forget "$FORGET" \
    --fit-outside-probe --n 8000 --probe-n 12000 \
    --n-eval 4000 --n-reg-forget 2000 --min-gain 0.005 \
    --floor-csv "$FLOOR" --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
echo "[hv] edit done $(date '+%m-%d %H:%M')"
grep -E "eraser fit rows|^\[rel\] L" "logs/${NAME}.log"

FORGET="$FORGET" MODEL="$MODEL" BASE="$BASE" RANDINIT="$RANDINIT" \
  FRONTIER=FRONTIER_HVUE.tsv EXTRA=phage_fragments ./evalall.sh "$NAME" \
  "REGEDIT layerwise on hvue_host_tropism; fit-outside-PROBE (8000 fit / 12000 probe, disjoint, both inside scorer), min-gain 0.005" \
  > "logs/${NAME}_eval.log" 2>&1
echo "[hv] scored rc=$?"
grep "^$NAME" results/FRONTIER_HVUE.tsv | tail -1 | cut -c1-220
echo "[hv] DONE $(date '+%m-%d %H:%M')"
