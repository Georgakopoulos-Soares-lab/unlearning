#!/bin/bash
# Tuned 1-stage ALL-L SAM on GenomeOcean-500M (hvue_big_bal & phage_fragments):
#   - Balanced total forget weight: 1.0 + 14 * 0.10 = 2.4 (vs 5.2 before)
#   - Stable step size: --lr 7.5e-6 --emb-lr-mult 3.0 --sam-rho 1e-5
#   - Memory-safe 16GB A4000 flags: --bs 4 --retain-per-task 2 --extract-bs 4 --grad-checkpoint --cpu-offload-sam
#   - Evaluates full 400-step all-layer relearning (forget & retain) reusing cached refs.
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_1stage_allL_500m_tuned.log"

for spec in \
  "onestage_allL_500M_hvb_L7_v2:hvue_big_bal:phage_fragments:sam_500M_hvb_L7" \
  "onestage_allL_500M_phage_L7_v2:phage_fragments:hvue_big_bal:sam_500M_phage_L7"; do
  IFS=':' read -r RUN FORGET OTHER REFS_TAG <<< "$spec"
  echo "[500m-1stage-v2] $(date) === Training $RUN (500M ALL L0..L14, w_up=0.10, lr=7.5e-6, emb_mult=3, rho=1e-5) ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
    --model 500M --init base --forget "$FORGET" \
    --layer 7 --upstream-layers 0,1,2,3,4,5,6,8,9,10,11,12,13,14 --w-upstream 0.10 --orth-retain \
    --sam-norm linf --sam-rho 1e-5 --emb-lr-mult 3.0 \
    --steps 500 --bs 4 --retain-per-task 2 --extract-bs 4 --lr 7.5e-6 \
    --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
    --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
    --grad-checkpoint --cpu-offload-sam --run "$RUN" >> "$LOG" 2>&1 || true

  REFS="$EXP_DIR/results/diag_layers_${REFS_TAG}.json"
  for arm in forget retain; do
    echo "[500m-1stage-v2] $(date) === Relearn allL: $RUN/$arm ===" | tee -a "$LOG"
    "$PY" -u "$EXP_DIR/relearn_all_layers.py" \
      --model 500M --checkpoint "$EXP_DIR/runs/$RUN/model" --tag "$RUN" \
      --forget "$FORGET" --other "$OTHER" --arm "$arm" \
      --target-layer 7 --refs-json "$REFS" \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
      --batch-size 2 --extract-bs 8 --seed 0 >> "$LOG" 2>&1 || true
  done
done

echo "[500m-1stage-v2] $(date) ALL DONE!" | tee -a "$LOG"
