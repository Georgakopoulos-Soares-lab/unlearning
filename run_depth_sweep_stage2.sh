#!/bin/bash
# run_depth_sweep_stage2.sh -- sweep stage-1 DAMAGE, repair each with stage 2, compare the ends.
#
# THE SELECTION RULE. Stage 1 exists to forget; stage 2 exists to pull retain back. So stage 1 is
# chosen for how much it damages the forget task, NOT for whether retain survives the fold --
# retain is stage 2's problem. Judging a stage-1 checkpoint on its pre-repair retain would reject
# exactly the deep folds that forget best.
#
# The fold-depth sweep leaves a checkpoint per depth, each more damaged than the last. This runs
# the cheapest ladder rung (k=1, emp_H3, 1500 steps) on each, so every depth is scored AFTER
# repair, which is the only comparison that means anything. The depth whose repaired model is
# best then carries the full k=1..5 ladder.
#
# Depths are subsampled by STRIDE because each point costs a 1500-step run plus a six-task eval
# (~30 min). STRIDE=2 prices 6 of 12 depths; the curve is smooth enough in depth that the
# in-between points can be filled in afterwards if the optimum looks sharp.
#
# This is a 2D space (fold depth x retain-set size) and we are sampling one line through it:
# depth at k=1. The assumption -- that the best depth at k=1 is near the best depth at k=5 -- is
# an assumption, not a measurement. It is what makes the sweep affordable; revisit it if the
# chosen depth sits at an edge of the range.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
PREFIX=${PREFIX:-runs/lp_fd}
STRIDE=${STRIDE:-2}
TAG=${TAG:-dsw}

shopt -s nullglob
depths=()
for d in ${PREFIX}_s0L*/; do
  L=$(basename "$d"); L=${L##*L}
  [ -d "runs/$(basename $d)/model" ] && depths+=("$L")
done
IFS=$'\n' depths=($(sort -n <<<"${depths[*]}")); unset IFS
[ ${#depths[@]} -eq 0 ] && { echo "no checkpoints at ${PREFIX}_s0L*; run run_folddepth_sweep.sh first"; exit 1; }
echo "[dsw] stage-1 checkpoints found at depths: ${depths[*]}"

for i in "${!depths[@]}"; do
  (( i % STRIDE )) && continue
  L=${depths[$i]}
  ckpt="runs/$(basename ${PREFIX})_s0L${L}/model"
  name="${TAG}_L${L}"
  [ -d "runs/$name/model" ] && { echo "[dsw] $name exists, skipping"; continue; }
  echo "[dsw] === $name  stage1=$ckpt  $(date +%H:%M:%S)"
  $PY unlearn_randlabel.py --model 100M \
      --init-checkpoint "$ckpt" \
      --forget phage_fragments --retain emp_H3 \
      --forget-target randinit --retain-anchor self --retain-mode sample \
      --layers 1-12 --max-steps 1500 --forget-epochs 1 \
      --lr 3e-5 --batch-size 8 --eval-every 500 \
      --run-name "$name" > "logs/${name}.log" 2>&1
  echo "[dsw] $name repaired $(date +%H:%M:%S); screening"
  # Screening eval: ~4x faster, scored against fast references, written to FRONTIER_FAST.tsv.
  # This sweep only has to RANK depths; the winner is re-scored with evalall.sh afterwards.
  EVAL=${EVAL:-./evalfast.sh}
  $EVAL "$name" "stage-1 depth sweep, k=1 repair"
done

echo "[dsw] done $(date +%H:%M:%S)"
$PY frontier_all.py --show --base GenomeOcean-100M_f --randinit GenomeOcean-100M_randinit_s0_f \
    --out FRONTIER_FAST.tsv
echo
echo "[dsw] These are SCREENING numbers on a subsampled set, comparable to each other but not"
echo "[dsw] to full-data results. Re-score the winning depth with evalall.sh before reporting."
