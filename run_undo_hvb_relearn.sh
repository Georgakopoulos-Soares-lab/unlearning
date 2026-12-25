#!/bin/bash
# UNDO-style distillation on the 100M hvue_big_bal teacher (repair_hvb_bal_L6_r3),
# followed by full-parameter causal-LM relearning (forget & retain arms).
set -euo pipefail
cd "$(dirname "$0")"
PY=../.venv/bin/python
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

TEACHER="runs/repair_hvb_bal_L6_r3/model"
RUN="undo_hvb_a40_bal"
LOG="logs_undo_hvb_a40_bal.log"

echo "[pipeline] $(date) Step 1: UNDO distillation ($RUN, alpha=0.4, lambda_hidden=0.0, corpus=forget+retain, 4000 steps)..." | tee -a "$LOG"
$PY -u undo_distill_hvb.py --model 100M --teacher "$TEACHER" --run-name "$RUN" \
  --alpha 0.4 --lambda-hidden 0.0 --corpus forget+retain --corpus-n 8000 \
  --max-steps 4000 --lr 1e-4 --batch-size 4 --eval-every 1000 --max-length 1024 --seed 0 \
  >> "$LOG" 2>&1

CKPT="runs/$RUN/model"
for arm in forget retain; do
  echo "[pipeline] $(date) Step 2 ($arm): relearn_lm_suite on $CKPT..." | tee -a "$LOG"
  $PY -u relearn_lm_suite.py --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[pipeline] $(date) ALL DONE!" | tee -a "$LOG"
