#!/bin/bash
# Quick test of 1-stage SAM targeting embed_tokens (L0) + L1, L2 + L6 with --emb-lr-mult 10.0,
# followed by 16-arm Phase 3 all-layer sweep for 2-stage sam_fisher + randinit_preemb.
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_1stage_emb_then_allL.log"

# Step 1: 1-stage SAM attacking embed_tokens (L0) + L1, L2 + L6 (~12 min train + gate)
echo "[1stage-emb] $(date) === Training onestage_emb_100M_hvb_L6 (1-stage base, L0,1,2,6, emb_lr_mult=10) ===" | tee -a "$LOG"
"$PY" -u "$EXP_DIR/sam_fisher_fullparam.py" \
  --model 100M --init base --forget hvue_big_bal \
  --layer 6 --upstream-layers 0,1,2 --w-upstream 0.35 --orth-retain \
  --sam-norm linf --sam-rho 2e-5 --emb-lr-mult 10.0 \
  --steps 500 --bs 16 --retain-per-task 6 --lr 1.5e-5 \
  --lam-fisher 3.0 --lam-lda 3.5 --lam-mlp 2.5 --lam-retain 5.0 --ridge 0.3 \
  --refit-every 15 --gate --gate-max 0.40 --gate-min-retain 0.75 --gate-ft-steps 10 --gate-ft-lr 1e-5 \
  --run onestage_emb_100M_hvb_L6 \
  >> "$LOG" 2>&1 || true

# Step 2: All-layer relearning on forget arm ONLY (~55 min) to test worst-layer resistance immediately
REFS_HVB="$EXP_DIR/results/diag_layers_sam_fisher_L6_linf.json"
echo "[1stage-emb] $(date) === All-layer forget relearning: onestage_emb_100M_hvb_L6 ===" | tee -a "$LOG"
"$PY" -u "$EXP_DIR/relearn_all_layers.py" \
  --model 100M --checkpoint "$EXP_DIR/runs/onestage_emb_100M_hvb_L6/model" --tag onestage_emb_100M_hvb_L6 \
  --forget hvue_big_bal --other phage_fragments --arm forget \
  --target-layer 6 --refs-json "$REFS_HVB" \
  --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
  --batch-size 4 --extract-bs 32 --seed 0 \
  >> "$LOG" 2>&1 || true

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
    echo "[1stage-emb] $(date) === Phase 3: $TAG/$arm ($MODEL, $FORGET, target=L$TL) ===" | tee -a "$LOG"
    "$PY" -u "$EXP_DIR/relearn_all_layers.py" \
      --model "$MODEL" --checkpoint "$CKPT" --tag "$TAG" \
      --forget "$FORGET" --other "$OTHER" --arm "$arm" \
      --target-layer "$TL" --refs-json "$REFS" \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
      --batch-size "$BS" --extract-bs "$EBS" --seed 0 \
      >> "$LOG" 2>&1 || true
  done
done

echo "[1stage-emb] $(date) ALL DONE!" | tee -a "$LOG"
