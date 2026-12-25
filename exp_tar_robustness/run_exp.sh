#!/bin/bash
# Separate experiment:
#   Phase 1: Per-layer (L0..L12) leak diagnostic on repair_hvb_bal_L6_r3 (+ after 10 steps retain FT)
#   Phase 2: TAR + weight-noise Stage-2 erasure across layers 4,5,6 (LoRA blocks 0..5)
#   Phase 3: Full-parameter causal-LM relearning test (forget & retain arms)
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/run_exp.log"

echo "[exp-tar] $(date) Phase 1: L0..L12 per-layer leak diagnostic..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/diag_layer_leak.py" \
  --model 100M --checkpoint runs/repair_hvb_bal_L6_r3/model \
  --forget hvue_big_bal --ft-steps 10 --ft-lr 1e-5 --ft-bs 4 \
  --out "$EXP_DIR/results/diag_layers.json" \
  >> "$LOG" 2>&1

RUN="tar_hvb_L6"
echo "[exp-tar] $(date) Phase 2: TAR+noise Stage-2 repair ($RUN)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/tar_repair_hvb.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --erase-layers 4,5,6 --start-block 0 \
  --mode both --noise-std 0.02 --tar-steps 2 --tar-lr 5e-5 --tar-data mix --tar-bs 4 \
  --steps 300 --bs 16 --lam-f 2.0 --lam-robust 2.0 --beta 3.0 --lr 2e-4 \
  --run "$RUN" \
  >> "$LOG" 2>&1

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain; do
  echo "[exp-tar] $(date) Phase 3 ($arm): relearn_lm_suite on $CKPT..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[exp-tar] $(date) ALL DONE!" | tee -a "$LOG"
