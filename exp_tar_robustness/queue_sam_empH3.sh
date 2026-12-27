#!/bin/bash
# Single-retain-task ablation: anchor ONLY on emp_H3 (while evaluating all 5 retain tasks).
# Matches sam_fisher_L6_linf (linf rho=2e-5, orth_retain, steps=500, ridge=0.3) 1-to-1!
# Runs full 400-step relearn_lm_suite (forget & retain) right after so we get the complete curve.
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_sam_empH3.log"
RUN="sam_fisher_L6_empH3"

echo "[sam-empH3] $(date) Step 1: Training $RUN (anchor=emp_H3 ONLY, SAM linf rho=2e-5, orth-retain)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --retain-tasks emp_H3 --upstream-layers 1,2 --w-upstream 0.25 --orth-retain \
  --sam-norm linf --sam-rho 2e-5 \
  --steps 500 --bs 16 --retain-per-task 24 --lr 1.5e-5 \
  --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
  --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run "$RUN" \
  >> "$LOG" 2>&1 || true

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain; do
  echo "[sam-empH3] $(date) Step 2 ($arm): Running relearn_lm_suite on $CKPT..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[sam-empH3] $(date) ALL DONE!" | tee -a "$LOG"
