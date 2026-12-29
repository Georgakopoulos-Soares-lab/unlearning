#!/bin/bash
# Run relearn_lm_suite (forget & retain) on the ALREADY-SAVED sam_500M_phage_L7 checkpoint
# (training completed in 1703s; only eval_gate's hardcoded batch_size=32 OOM'd).
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_500m_phage_relearn.log"
CKPT="$EXP_DIR/runs/sam_500M_phage_L7/model"

for arm in forget retain; do
  echo "[500m-phage-relearn] $(date) Running relearn_lm_suite (sam_500M_phage_L7) arm=$arm..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 500M --checkpoint "$CKPT" --tag sam_500M_phage_L7 \
    --forget phage_fragments --other hvue_big_bal --arm "$arm" --layer 7 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 2 --extract-bs 8 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[500m-phage-relearn] $(date) ALL DONE!" | tee -a "$LOG"
