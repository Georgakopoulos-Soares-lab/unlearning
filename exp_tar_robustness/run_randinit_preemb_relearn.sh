#!/bin/bash
# Build randinit_100M_preemb (pretrained embed_tokens + random-init rest, seed=0)
# and run full 4-arm causal-LM relearning suite matching randinit_100M identically.
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_randinit_preemb.log"
CKPT="$EXP_DIR/runs/randinit_100M_preemb/model"

echo "[randinit-preemb] $(date) === Step 1: Building checkpoint ===" | tee -a "$LOG"
"$PY" -u "$EXP_DIR/make_randinit_preemb.py" --model 100M --seed 0 --out "$CKPT" >> "$LOG" 2>&1 || exit 1

for arm in forget retain mix other; do
  echo "[randinit-preemb] $(date) === Step 2 ($arm): relearn_lm_suite ===" | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag randinit_100M_preemb \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[randinit-preemb] $(date) ALL DONE!" | tee -a "$LOG"
