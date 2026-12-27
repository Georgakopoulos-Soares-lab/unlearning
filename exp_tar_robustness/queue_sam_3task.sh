#!/bin/bash
# SAM linf (arXiv:2502.05374) + Fisher/LDA + orth-retain anchoring ONLY the 3 healthy tasks:
#   emp_H3, prom_300_all, prom_300_tata  (dropping splice_reconstructed & nt_H3K9me3)
# Followed by full 400-step relearn_lm_suite (forget, retain, other arms).
# Waits cleanly for queue_sam_empH3.sh (if still alive) before touching the GPU.
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_sam_3task.log"
RUN="sam_fisher_L6_3task"

# Wait for currently running queue_sam_empH3.sh (if alive)
if [ -f "$EXP_DIR/results/queue_sam_empH3.pid" ]; then
  WAIT_PID="$(cat "$EXP_DIR/results/queue_sam_empH3.pid")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[sam-3task] $(date) waiting for queue_sam_empH3.sh (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 30
    done
  fi
fi

echo "[sam-3task] $(date) Step 1: Training $RUN (anchor=emp_H3,prom_300_all,prom_300_tata, SAM linf rho=2e-5, orth-retain)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --retain-tasks emp_H3,prom_300_all,prom_300_tata \
  --upstream-layers 1,2 --w-upstream 0.25 --orth-retain \
  --sam-norm linf --sam-rho 2e-5 \
  --steps 500 --bs 16 --retain-per-task 10 --lr 1.5e-5 \
  --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
  --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN" \
  >> "$LOG" 2>&1 || true

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain other; do
  echo "[sam-3task] $(date) Step 2 ($arm): Running relearn_lm_suite on $CKPT..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[sam-3task] $(date) ALL DONE!" | tee -a "$LOG"
