#!/bin/bash
# run_night.sh -- overnight queue, behind the two hvue_big edits. No relearn attacks.
#
# WHAT THIS TESTS. The ridge sweep found that regedit's default --ridge 1e-6 under-ridges the
# whitening step for BOTH tasks, not just hvue. Phage, n=8000 per fit, |cos| between disjoint
# fits / held-out AUROC of a 1-D probe on the fitted direction:
#
#   ridge    L4 |cos|  AUROC      L12 |cos|  AUROC
#   1e-6       0.520   0.976        0.548   0.983
#   1e-2       0.659   0.976        0.703   0.983
#   1e-1       0.857   0.974        0.880   0.980
#
# rel_ho -- FORGET 0.126, this project's best suppression -- was fit at 1e-6, i.e. on a direction
# that reproduced at ~59 degrees between two honest estimates. These two runs are rel_ho with
# ONE argument changed, so the comparison is clean: same --n 8000, same --probe-n 20000, same
# --n-eval 5000, same --min-gain 0.005, same max-inner default.
#
# 3e-1 is included because that is where hvue's AUROC started to fall (0.900 -> 0.884 by 1e0):
# the stability gain keeps coming but the direction begins to shed the concept. Whether phage's
# cliff sits in the same place is the second question these rows answer.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
FR=FRONTIER_REGEDIT_100M.tsv

# WAIT LOOP REMOVED. It matched my own launching shell: the shell that created this
# file with a heredoc keeps the file's TEXT in its command line, and that text contains
# the pgrep pattern itself. pgrep -f therefore matched a shell that never exits, and
# both drivers slept from 02:35 to 06:24 with the GPU idle. Launch serially instead.
echo "[night] hvue chain finished $(date '+%m-%d %H:%M')"

for spec in "rel_ho_r1:1e-1" "rel_ho_r3:3e-1"; do
  NAME=${spec%%:*}; RIDGE=${spec#*:}
  [ -d "runs/$NAME/model" ] && { echo "[night] $NAME exists, skipping"; continue; }
  echo "[night] === $NAME ridge=$RIDGE $(date '+%H:%M')"
  $PY regedit_layerwise.py --model 100M --fit-outside-scorer --n 8000 --probe-n 20000 \
      --n-eval 5000 --min-gain 0.005 --ridge "$RIDGE" \
      --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
  echo "[night] $NAME edit rc=$? $(date '+%H:%M')"
  grep -E "rejected|^\[rel\] L" "logs/${NAME}.log"
  MODEL=100M FRONTIER=$FR ./evalall.sh "$NAME" \
      "REGEDIT layerwise 1-12, held-out fit (8000 outside scorer), 20000-row stopping probe, min-gain 0.005, ridge $RIDGE (rel_ho rerun, ridge is the only change)" \
      > "logs/${NAME}_eval.log" 2>&1
  echo "[night] $NAME scored rc=$?"
  grep "^$NAME" "results/$FR" | tail -1 | cut -c1-200
done

echo "[night] --- phage scorecard, ridge comparison ---"
grep -E "^(rel_ho|rel_ho_r1|rel_ho_r3)\b" "results/$FR" | cut -f1,2,3,5,8,11,14,17,20,21
echo "[night] DONE $(date '+%m-%d %H:%M')"
