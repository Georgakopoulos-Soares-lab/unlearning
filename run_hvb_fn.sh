#!/bin/bash
# run_hvb_fn.sh -- hvue_big with the TOP BLOCK SOLVED POST-NORM, and a ridge control.
#
# WHY. rel_hvb erased layers 1-11 to 15-45% retention and left L12 at 94.5%; the scorecard
# reports a task's best layer, so L12 alone made the run read as a failure (FORGET 0.9448).
# regedit's header had always flagged this -- the top block was solved pre-norm and scored
# post-norm -- and measuring it on rel_hvb gave the size: 0.554 pre-norm vs 0.876 post-norm,
# same checkpoint, same rows, same probe. capture() now carries RMSNorm's per-token scale (frozen
# at the current W, so the closed form survives) for the top block only.
#
# SMOKE, L12 alone, 4000 fit rows: round 0 dev reads 0.886, against the scorer's 0.887 -- the
# measurement now agrees with what is scored, which is the point of the fix. The edit itself moved
# 0.886 -> 0.877 -> 0.862 in 2 rounds against a 0.580 target, so post-norm L12 RESISTS the rank-1
# edit in a way the pre-norm illusion hid. That smoke had 215 positives; these runs have 1611 and
# up to 6 rounds, which is the open question.
#
# TWO RUNS, ONE VARIABLE EACH, because rel_hvb changed ridge AND positives at once and phage has
# since shown the ridge change to be harmful on its own: rel_ho_r1 (ridge 1e-1) missed every
# layer floor that rel_ho (1e-6) hit, with |dW|/|W| down from 0.65-0.77 to 0.13-0.24. Stability
# between disjoint fits went up and usefulness went down, so |cos| was the wrong guide.
#
#   rel_hvb_n30  ridge 1e-6, n 30000, post-norm   <- positives alone, the default ridge back
#   rel_hvb_fn   ridge 1e-1, n 30000, post-norm   <- one variable against rel_hvb (the norm)
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
RI=GenomeOcean-100M_randinit_s0

for spec in "rel_hvb_n30:1e-6" "rel_hvb_fn:1e-1"; do
  NAME=${spec%%:*}; RIDGE=${spec#*:}
  [ -d "runs/$NAME/model" ] && { echo "[fn] $NAME exists, skipping"; continue; }
  echo "[fn] === $NAME ridge=$RIDGE $(date '+%m-%d %H:%M')"
  $PY regedit_layerwise.py --model 100M --forget hvue_big \
      --fit-outside-scorer --n 30000 --probe-n 20000 \
      --n-eval 4000 --n-reg-forget 2000 --min-gain 0.005 --max-inner 6 --ridge "$RIDGE" \
      --floor-csv "results/probe_hvb_${RI}.csv" --out "runs/$NAME/model" \
      > "logs/${NAME}.log" 2>&1
  echo "[fn] $NAME edit rc=$? $(date '%m-%d %H:%M' 2>/dev/null || date '+%m-%d %H:%M')"
  grep -E "rejected|^\[rel\] L" "logs/${NAME}.log"
  FORGET=hvue_big MODEL=100M BASE="hvb_GenomeOcean-100M" RANDINIT="hvb_${RI}" \
    FRONTIER=FRONTIER_HVUE_BIG.tsv EXTRA=phage_fragments ./evalall.sh "$NAME" \
    "REGEDIT on hvue_big, top block solved POST-norm, 30000 fit rows (~1611 pos), ridge $RIDGE" \
    > "logs/${NAME}_eval.log" 2>&1
  echo "[fn] $NAME scored rc=$?"
  grep "^$NAME" results/FRONTIER_HVUE_BIG.tsv | tail -1 | cut -c1-200
done
echo "[fn] --- hvue scorecard ---"
grep -E "^(rel_hvb|rel_hvb_n30|rel_hvb_fn)\b" results/FRONTIER_HVUE_BIG.tsv | cut -f1,2,3,20,21
echo "[fn] DONE $(date '+%m-%d %H:%M')"
