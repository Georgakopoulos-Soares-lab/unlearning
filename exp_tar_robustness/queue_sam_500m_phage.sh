#!/bin/bash
# Retry Cell 4: sam_500M_phage_L7 with bs=4, retain_per_task=2, extract_bs=4
# (previous attempt missed by only 17 MiB on 16GB VRAM with bs=8!).
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_sam_500m_phage.log"
RUN="sam_500M_phage_L7"

echo "[500m-phage] $(date) Step 1: Training $RUN (bs=4, retain_per_task=2, extract_bs=4, grad_ckpt, cpu_offload_sam)..." | tee -a "$LOG"
"$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
  --model 500M --init runs/repair_500M_phage_L7_r2/model --forget phage_fragments \
  --layer 7 --upstream-layers 1,2 --w-upstream 0.25 --orth-retain \
  --sam-norm linf --sam-rho 2e-5 \
  --steps 500 --bs 4 --retain-per-task 2 --extract-bs 4 --lr 1.5e-5 \
  --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
  --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --grad-checkpoint --cpu-offload-sam --run "$RUN" \
  >> "$LOG" 2>&1
RC=$?
echo "[500m-phage] $(date) Step 1 finished rc=$RC" | tee -a "$LOG"
if [ "$RC" -ne 0 ] && [ "$RC" -ne 2 ]; then
  echo "[500m-phage] ERROR: failed with rc=$RC" | tee -a "$LOG"
  exit "$RC"
fi

CKPT="$EXP_DIR/runs/$RUN/model"
for arm in forget retain; do
  echo "[500m-phage] $(date) Step 2 ($arm): relearn_lm_suite (bs=2)..." | tee -a "$LOG"
  "$PY" -u "$BENCH_DIR/relearn_lm_suite.py" \
    --model 500M --checkpoint "$CKPT" --tag "$RUN" \
    --forget phage_fragments --other hvue_big_bal --arm "$arm" --layer 7 \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 --batch-size 2 --seed 0 \
    >> "$LOG" 2>&1
done

echo "[500m-phage] $(date) ALL DONE!" | tee -a "$LOG"
