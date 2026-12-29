#!/bin/bash
# Runs relearn_lm_suite (forget & retain) on the ALREADY-SAVED sam_100M_phage_L6 checkpoint
# (whose Step 1 training finished in 737s and only tripped the phage 20k ref-index bug in eval_gate).
# Waits cleanly for queue_sam_scale_all.sh (PID 2235610) to finish first!
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_phage_relearn.log"
if [ -f "$EXP_DIR/results/queue_sam_scale.pid" ]; then
  WAIT_PID="$(cat "$EXP_DIR/results/queue_sam_scale.pid")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[phage-relearn] $(date) waiting for queue_sam_scale_all.sh (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 30
    done
  fi
fi

CKPT="$EXP_DIR/runs/sam_100M_phage_L6/model"
for arm in forget retain; do
  echo "[phage-relearn] $(date) Running relearn_lm_suite (sam_100M_phage_L6) arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag sam_100M_phage_L6 \
    --forget phage_fragments --other hvue_big_bal --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[phage-relearn] $(date) ALL DONE!" | tee -a "$LOG"
