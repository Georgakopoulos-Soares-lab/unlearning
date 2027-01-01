#!/bin/bash
# 1-stage SAM targeting ALL layers L0..L12 (--emb-lr-mult 10.0 for embed_tokens L0):
#   - NO Stage 1 (--init base)
#   - Forget loss on ALL layers: L6 (w=1.0) + L0,1,2,3,4,5,7,8,9,10,11,12 (w=0.30 each)
#   - Retain loss & Q_r anchored at L6
# Followed by 400-step all-layer relearning (forget & retain), then full 16-arm Phase 3 sweep.
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_1stage_allL_then_phase3.log"

# Step 1: Train + 2-stage gate on ALL layers L0..L12 (~16-20 min)
echo "[1stage-allL] $(date) === Training onestage_allL_100M_hvb_L6 (1-stage base, ALL L0..L12, emb_lr_mult=10) ===" | tee -a "$LOG"
"$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
  --model 100M --init base --forget hvue_big_bal \
  --layer 6 --upstream-layers 0,1,2,3,4,5,7,8,9,10,11,12 --w-upstream 0.30 --orth-retain \
  --sam-norm linf --sam-rho 2e-5 --emb-lr-mult 10.0 \
  --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
  --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
  --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run onestage_allL_100M_hvb_L6 \
  >> "$LOG" 2>&1 || true

# Step 2: All-layer relearning (forget & retain) for onestage_allL_100M_hvb_L6
REFS_HVB="$EXP_DIR/results/diag_layers_sam_fisher_L6_linf.json"
for arm in forget retain; do
  echo "[1stage-allL] $(date) === All-layer $arm relearning: onestage_allL_100M_hvb_L6 ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/relearn_all_layers.py" \
    --model 100M --checkpoint "$EXP_DIR/runs/onestage_allL_100M_hvb_L6/model" --tag onestage_allL_100M_hvb_L6 \
    --forget hvue_big_bal --other phage_fragments --arm "$arm" \
    --target-layer 6 --refs-json "$REFS_HVB" \
    --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
    --batch-size 4 --extract-bs 32 --seed 0 \
    >> "$LOG" 2>&1 || true
done

# Step 3: Full 16-arm Phase 3 all-layer sweep (2-stage sam_fisher + randinit_preemb, 100M -> 500M)
for spec in \
  "100M:sam_fisher_L6_linf:sam_fisher_L6_linf/model:hvue_big_bal:phage_fragments:6:sam_fisher_L6_linf:4:32" \
  "100M:randinit_100M_preemb_hvb:randinit_100M_preemb/model:hvue_big_bal:phage_fragments:6:sam_fisher_L6_linf:4:32" \
  "100M:sam_100M_phage_L6:sam_100M_phage_L6/model:phage_fragments:hvue_big_bal:6:sam_100M_phage_L6:4:32" \
  "100M:randinit_100M_preemb_phage:randinit_100M_preemb/model:phage_fragments:hvue_big_bal:6:sam_100M_phage_L6:4:32" \
  "500M:sam_500M_hvb_L7:sam_500M_hvb_L7/model:hvue_big_bal:phage_fragments:7:sam_500M_hvb_L7:2:8" \
  "500M:randinit_500M_preemb_hvb:randinit_500M_preemb/model:hvue_big_bal:phage_fragments:7:sam_500M_hvb_L7:2:8" \
  "500M:sam_500M_phage_L7:sam_500M_phage_L7/model:phage_fragments:hvue_big_bal:7:sam_500M_phage_L7:2:8" \
  "500M:randinit_500M_preemb_phage:randinit_500M_preemb/model:phage_fragments:hvue_big_bal:7:sam_500M_phage_L7:2:8"; do
  IFS=':' read -r MODEL TAG CKPT_REL FORGET OTHER TL REFS_TAG BS EBS <<< "$spec"
  CKPT="$EXP_DIR/runs/$CKPT_REL"
  REFS="$EXP_DIR/results/diag_layers_${REFS_TAG}.json"
  for arm in forget retain; do
    echo "[1stage-allL] $(date) === Phase 3: $TAG/$arm ($MODEL, $FORGET, target=L$TL) ===" | tee -a "$LOG"
    "$PY" -u "$EXP_DIR/relearn_all_layers.py" \
      --model "$MODEL" --checkpoint "$CKPT" --tag "$TAG" \
      --forget "$FORGET" --other "$OTHER" --arm "$arm" \
      --target-layer "$TL" --refs-json "$REFS" \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
      --batch-size "$BS" --extract-bs "$EBS" --seed 0 \
      >> "$LOG" 2>&1 || true
  done
done

echo "[1stage-allL] $(date) ALL DONE!" | tee -a "$LOG"
