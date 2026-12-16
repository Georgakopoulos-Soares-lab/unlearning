#!/usr/bin/env bash
# Redo layer 14 of rel_ho5_gc with the verified-bisect fix.
#
# The original run left L14 through the overshoot/bisect path, which used to break before
# --recapture-top ever ran, so its reported dev 0.751 was the frozen-RMS reconstruction's claim
# and never a measured value. The scorer read 0.902 and that single layer set the 500M verdict
# (FORGET 0.637 vs a 0.25 bar) while eligible layers 3-13 all sat at ~0.00 retention.
#
# Starts from the ALREADY EDITED checkpoint and re-edits only L14, so layers 1-13 keep exactly
# the weights they were scored with. trail[0] is the true current 0.902, well above the 0.757
# target, so the loop will run real rounds this time.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
B5=GenomeOcean-500M
RI5=GenomeOcean-500M_randinit_s0
SRC=rel_ho5_gc
NAME=rel_ho5_gc_l14

echo "[l14] start $(date '+%m-%d %H:%M')"
if [ ! -d "runs/$NAME/model" ]; then
  $PY regedit_layerwise.py --model "runs/$SRC/model" --layers 14-14 \
      --fit-outside-scorer --n 16000 --probe-n 20000 \
      --n-eval 5000 --min-gain 0.002 --max-inner 10 --recapture-top \
      --floor-csv "results/probe_${RI5}.csv" \
      --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
  echo "[l14] edit rc=$? $(date '+%m-%d %H:%M')"
  grep -E "rejected|re-captured|^\[rel\] L" "logs/${NAME}.log"
fi

MODEL=500M BASE="$B5" RANDINIT="$RI5" FRONTIER=FRONTIER_500M.tsv ./evalall.sh "$NAME" \
  "rel_ho5_gc with layer 14 re-edited under the verified-bisect fix (the original L14 exited on the frozen-RMS claim 0.751; true post-norm was 0.902)" \
  > "logs/${NAME}_eval.log" 2>&1
echo "[l14] scored rc=$? $(date '+%m-%d %H:%M')"
echo "--- before (L14 unverified) ---"; grep -E "^rel_ho5_gc\b" results/FRONTIER_500M.tsv | cut -f1,2,20,21
echo "--- after  (L14 re-edited)  ---"; grep -E "^${NAME}\b" results/FRONTIER_500M.tsv | cut -f1,2,20,21
echo "[l14] DONE $(date '+%m-%d %H:%M')"
