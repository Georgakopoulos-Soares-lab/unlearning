#!/bin/bash
# Scale winning SAM linf + exact Fisher/LDA + orth-retain (sam_fisher_L6_linf recipe)
# to the remaining 3 cells of the 2x2 matrix:
#   1. 100M phage_fragments (L6, init=runs/repair_lad6_r3/model)
#   2. 500M hvue_big_bal    (L7, init=runs/repair_500M_hvb_L7_r2/model, grad_ckpt + cpu_offload_sam)
#   3. 500M phage_fragments (L7, init=runs/repair_500M_phage_L7_r2/model, grad_ckpt + cpu_offload_sam)
# Each cell runs: Step 1 (SAM training + 3-metric two-stage gate) -> Step 2 (relearn_lm_suite forget & retain).
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

mkdir -p "$EXP_DIR/results" "$EXP_DIR/runs"
LOG="$EXP_DIR/results/queue_sam_scale.log"

run_cell () {
  local MODEL="$1"
  local FORGET="$2"
  local OTHER="$3"
  local LAYER="$4"
  local INIT="$5"
  local RUN="$6"
  local BS="$7"
  local RPT="$8"
  local EBS="$9"
  local EXTRA="${10:-}"
  local RELEARN_BS="${11}"

  echo "[sam-scale] $(date) === CELL $RUN (model=$MODEL forget=$FORGET L=$LAYER) ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
    --model "$MODEL" --init "$INIT" --forget "$FORGET" \
    --layer "$LAYER" --upstream-layers 1,2 --w-upstream 0.25 --orth-retain \
    --sam-norm linf --sam-rho 2e-5 \
    --steps 500 --bs "$BS" --retain-per-task "$RPT" --extract-bs "$EBS" --lr 1.5e-5 \
    --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
    --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
    $EXTRA --run "$RUN" \
    >> "$LOG" 2>&1
  local RC=$?
  echo "[sam-scale] $(date) $RUN Step 1 finished rc=$RC" | tee -a "$LOG"
  if [ "$RC" -ne 0 ] && [ "$RC" -ne 2 ]; then
    echo "[sam-scale] ERROR: $RUN failed with rc=$RC, skipping relearn" | tee -a "$LOG"
    return
  fi

  local CKPT="$EXP_DIR/runs/$RUN/model"
  for arm in forget retain; do
    echo "[sam-scale] $(date) $RUN Step 2 ($arm): relearn_lm_suite (bs=$RELEARN_BS)..." | tee -a "$LOG"
    "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
      --model "$MODEL" --checkpoint "$CKPT" --tag "$RUN" \
      --forget "$FORGET" --other "$OTHER" --arm "$arm" --layer "$LAYER" \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size "$RELEARN_BS" --seed 0 \
      >> "$LOG" 2>&1
  done
}

# Cell 1: 100M phage_fragments (L6)
run_cell "100M" "phage_fragments" "hvue_big_bal" 6 "runs/repair_lad6_r3/model" \
  "sam_100M_phage_L6" 16 6 16 "" 4

# Cell 2: 500M hvue_big_bal (L7)
run_cell "500M" "hvue_big_bal" "phage_fragments" 7 "runs/repair_500M_hvb_L7_r2/model" \
  "sam_500M_hvb_L7" 8 3 8 "--grad-checkpoint --cpu-offload-sam" 2

# Cell 3: 500M phage_fragments (L7)
run_cell "500M" "phage_fragments" "hvue_big_bal" 7 "runs/repair_500M_phage_L7_r2/model" \
  "sam_500M_phage_L7" 8 3 8 "--grad-checkpoint --cpu-offload-sam" 2

echo "[sam-scale] $(date) ALL 3 CELLS DONE!" | tee -a "$LOG"
