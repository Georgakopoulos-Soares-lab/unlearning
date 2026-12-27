#!/bin/bash
# Gated TAR + flat-basin noise Stage-2 repair focused on L5,6 (blocks 3..5).
# Only launches relearn_lm_suite.py if the fresh L6 gate passes <= 0.40 on BOTH lin & mlp256!
set -euo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/run_tar_gated.log"
RUN="tar_hvb_L56_gated"

echo "[tar-gated] $(date) Running focused TAR+noise repair ($RUN, erase_layers=5,6, start_block=3)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/tar_repair_hvb.py" \
  --model 100M --init runs/repair_hvb_bal_L6_r3/model --forget hvue_big_bal \
  --layer 6 --erase-layers 5,6 --start-block 3 \
  --mode both --noise-std 0.015 --tar-steps 2 --tar-lr 2e-5 --tar-data mix --tar-bs 4 \
  --steps 400 --bs 16 --lam-f 4.0 --lam-robust 4.0 --beta 2.0 --lr 5e-5 \
  --refit-every 50 --gate --gate-max 0.40 \
  --run "$RUN" \
  >> "$LOG" 2>&1

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain; do
  echo "[tar-gated] $(date) Gate PASSED! Running relearn_lm_suite ($arm) on $CKPT..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 100M --checkpoint "$CKPT" --tag "$RUN" \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" --layer 6 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 4 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[tar-gated] $(date) ALL DONE!" | tee -a "$LOG"
