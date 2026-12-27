#!/bin/bash
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/run_tar_gated_relearn.log"
CKPT="$EXP_DIR/runs/tar_hvb_L56_gated/model"
TAG="tar_hvb_L56_gated"

for arm in forget retain; do
  echo "[relearn-tar] $(date) Starting arm=$arm on $CKPT..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$TAG" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[relearn-tar] $(date) ALL DONE!" | tee -a "$LOG"
