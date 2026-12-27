#!/bin/bash
# Full 400-step relearning evaluation (forget & retain arms) on sam_fisher_L6_linf
# so we can directly compare SAM (2502.05374) vs TAR vs unlearned vs randinit!
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_sam_relearn.log"
CKPT="$EXP_DIR/runs/sam_fisher_L6_linf/model"
TAG="sam_fisher_L6_linf"

# Wait for queue_sam_sweep.sh (last ~1-2 min of gate) if still running
if [ -f "$EXP_DIR/results/queue_sam_sweep.pid" ]; then
  WAIT_PID="$(cat "$EXP_DIR/results/queue_sam_sweep.pid")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[sam-relearn] $(date) waiting for queue_sam_sweep.sh (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 15
    done
  fi
fi

for arm in forget retain; do
  echo "[sam-relearn] $(date) Running relearn_lm_suite ($TAG) arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$TAG" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[sam-relearn] $(date) ALL DONE!" | tee -a "$LOG"
