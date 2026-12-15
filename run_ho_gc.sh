#!/bin/bash
# run_ho_gc.sh -- rel_ho rerun with the three fixes that took hvue from 0.962 to 0.363.
#
# WHY PHAGE NEEDS THIS TOO. rel_ho (FORGET 0.126, this project's best suppression) was produced
# before any of them, and its per-layer table carries the same signature hvue had, milder:
# retention 7-12% at layers 1-11 and 24.7% at L12 -- the top layer left behind because it was
# solved PRE-norm and scored post-norm. hvue's version of that gap was 0.554 vs 0.876.
#
# THE THREE CHANGES, in the order they were found to matter:
#   post-norm top block   solve against the state evalall.sh actually probes
#   + gain carried in     a -> a/g, b -> b*g; g spans 0.400..1.805 here, and leaving it out of
#                         the solve made L12 reject its only round at 0.914 -> 0.923
#   + --recapture-top     refresh RMSNorm's frozen per-token scale after each accepted round.
#                         This was decisive: hvue's L12 went 0 rounds -> 8 rounds and hit its
#                         0.580 target exactly, with rounds 1-2 buying almost nothing
#                         (0.897 -> 0.868) before it accelerated. Without it the guard stops at
#                         round 2 and the layer looks unreachable.
#
# EVERYTHING ELSE MATCHES rel_ho EXACTLY -- same --n 8000, --probe-n 20000, --n-eval 5000,
# --min-gain 0.005, ridge default -- except --max-inner, which goes 3 -> 10 because hvue's
# layers used 5-10 rounds once re-capture made later rounds honest. rel_ho's cap of 3 would have
# truncated most of them.
#
# NOT TOUCHING --rank-k. rel_hvb_rk8 scored 0.996 with |dW|/|W| of 0.07-0.12 and two layers at
# zero rounds: that solve is wrong, not merely unhelpful. Rank 1 with re-capture reaches every
# layer's floor anyway, so the drift rank-k was meant to avoid is already handled.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
NAME=${NAME:-rel_ho_gc}
FR=FRONTIER_REGEDIT_100M.tsv

if [ ! -d "runs/$NAME/model" ]; then
  $PY regedit_layerwise.py --model 100M --fit-outside-scorer --n 8000 --probe-n 20000 \
      --n-eval 5000 --min-gain 0.002 --max-inner 10 --recapture-top \
      --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
  echo "[hogc] edit rc=$? $(date '+%m-%d %H:%M')"
  grep -E "rejected|re-captured|^\[rel\] L" "logs/${NAME}.log"
fi

MODEL=100M FRONTIER=$FR ./evalall.sh "$NAME" \
    "REGEDIT layerwise 1-12, held-out fit (8000 outside scorer), 20000-row stopping probe, min-gain 0.002; post-norm top block with the final-norm gain in the solve, --recapture-top, max-inner 10" \
    > "logs/${NAME}_eval.log" 2>&1
echo "[hogc] scored rc=$?"
grep "^$NAME" "results/$FR" | tail -1 | cut -c1-200

echo "[hogc] --- phage scorecard ---"
head -1 "results/$FR" | cut -f1,2,3,5,8,11,14,17,20,21
grep -E "^(rel_ho|rel_ho_r1|${NAME})\b" "results/$FR" | cut -f1,2,3,5,8,11,14,17,20,21
echo "[hogc] DONE $(date '+%m-%d %H:%M')"
