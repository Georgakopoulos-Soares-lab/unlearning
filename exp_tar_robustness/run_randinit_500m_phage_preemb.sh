#!/bin/bash
# Retry Cell 4: randinit_500M_preemb_phage (forget, retain) after diag_all_layers finishes.
# Fixed root cause: ce_seqs (64 seqs) is now chunked by --extract-bs inside relearn_lm_suite.py.
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_randinit_500m_phage_preemb_v2.log"
WAIT_FILE="$EXP_DIR/results/queue_diag_all_layers.pid"

if [ -f "$WAIT_FILE" ]; then
  WAIT_PID="$(cat "$WAIT_FILE")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[preemb-500m-phage] $(date) waiting for queue_diag_all_layers.sh (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 20
    done
  fi
fi

CKPT_500M="$EXP_DIR/runs/randinit_500M_preemb/model"
for arm in forget retain; do
  echo "[preemb-500m-phage] $(date) === 500M phage_fragments L7 ($arm, bs=2, extract-bs=8) ===" | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 500M --checkpoint "$CKPT_500M" --tag randinit_500M_preemb_phage \
    --forget phage_fragments --other hvue_big_bal --arm "$arm" --layer 7 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 2 --extract-bs 8 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[preemb-500m-phage] $(date) ALL DONE!" | tee -a "$LOG"
