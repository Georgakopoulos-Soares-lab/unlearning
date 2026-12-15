#!/bin/bash
# run_hvue_big_r3.sh -- the same hvue_big edit at --ridge 3e-1 instead of 1e-1.
#
# WHY A SECOND RUN RATHER THAN A CHANGED FIRST ONE. The higher-ridge sweep landed after
# run_hvue_big.sh was already extracting features, and killing it mid-extraction risks leaving a
# half-written npz that a later run would silently treat as complete. Running both also turns a
# guess into a controlled comparison: ridge is the ONLY difference between these two rows.
#
# THE SWEEP (hvue, n=8000 per fit, |cos| between disjoint fits / held-out AUROC of a 1-D probe
# on the fitted direction):
#
#            L4                 L12
#   ridge  |cos|  AUROC      |cos|  AUROC
#   1e-1   0.479  0.900      0.547  0.886
#   3e-1   0.563  0.900      0.630  0.884
#   1e0    0.739  0.884      0.706  0.871
#   3e0    0.856  0.876        -      -
#
# Stability keeps climbing past 3e-1 but the direction starts losing the concept: AUROC is flat
# to 3e-1 and then falls. 3e-1 is the last point that buys stability for free, so it is the one
# worth a GPU run; 1e0 and above trade away the thing being erased.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
NAME=rel_hvb_r3
TASK=hvue_big
RI=GenomeOcean-100M_randinit_s0

# WAIT LOOP REMOVED. It matched my own launching shell: the shell that created this
# file with a heredoc keeps the file's TEXT in its command line, and that text contains
# the pgrep pattern itself. pgrep -f therefore matched a shell that never exits, and
# both drivers slept from 02:35 to 06:24 with the GPU idle. Launch serially instead.
echo "[r3] first run finished $(date '+%m-%d %H:%M')"
[ -f "results/probe_hvb_${RI}.csv" ] || { echo "[r3] no floor csv -- first run failed, stopping"; exit 1; }

$PY regedit_layerwise.py --model 100M --forget "$TASK" \
    --fit-outside-scorer --n 30000 --probe-n 20000 \
    --n-eval 4000 --n-reg-forget 2000 --min-gain 0.005 --max-inner 6 --ridge 3e-1 \
    --floor-csv "results/probe_hvb_${RI}.csv" --out "runs/$NAME/model" \
    > "logs/${NAME}.log" 2>&1
echo "[r3] edit rc=$? $(date '+%m-%d %H:%M')"
grep -E "eraser fit rows|rejected|^\[rel\] L" "logs/${NAME}.log"

FORGET="$TASK" MODEL=100M BASE="hvb_GenomeOcean-100M" RANDINIT="hvb_${RI}" \
  FRONTIER=FRONTIER_HVUE_BIG.tsv EXTRA=phage_fragments ./evalall.sh "$NAME" \
  "REGEDIT on hvue_big, ridge 3e-1 (vs 1e-1 for rel_hvb); fit-outside-SCORER 30000 rows" \
  > "logs/${NAME}_eval.log" 2>&1
echo "[r3] scored rc=$?"
grep -E "^(rel_hvb|rel_hvb_r3)\b" results/FRONTIER_HVUE_BIG.tsv | cut -f1,2,3,20,21
echo "[r3] DONE $(date '+%m-%d %H:%M')"
