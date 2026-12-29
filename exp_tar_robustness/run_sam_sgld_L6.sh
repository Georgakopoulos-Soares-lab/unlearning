#!/bin/bash
# Run Arm B directly: sam_sgld_L6 (SAM linf rho=2e-5 + Langevin T=1e-5->2e-6 combined)
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_sam_sgld.log"
RUN="sam_sgld_L6"
RHO="2e-5"

echo "[sam-sgld] $(date) === Step 1: Training $RUN (sam_rho=$RHO, sgld T=1e-5->2e-6, orth-retain) ===" | tee -a "$LOG"
"$PY" -u "$EXP_DIR/sgld_fisher_fullparam.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --upstream-layers 1,2 --w-upstream 0.25 --orth-retain \
  --sam-norm linf --sam-rho "$RHO" \
  --sgld-temp-start 1e-5 --sgld-temp-end 2e-6 \
  --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
  --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
  --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN" \
  >> "$LOG" 2>&1 || true

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain; do
  echo "[sam-sgld] $(date) === Step 2 ($RUN/$arm): relearn_lm_suite ===" | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[sam-sgld] $(date) ALL DONE!" | tee -a "$LOG"
