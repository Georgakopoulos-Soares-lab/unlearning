#!/bin/bash
# Lean 400-step all-layer relearning sweep for worst-case envelope Ret_max(t) = max_{L>=1} Ret_L(forget, t)
# Runs both sam_fisher and randinit_preemb across all 4 cells (forget & retain arms).
# Reuses cached base_refs/rand_refs from diag_layers_*.json!
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_relearn_all_layers.log"

# Format: MODEL:TAG:CKPT_REL:FORGET:OTHER:TARGET_L:REFS_TAG:BS:EXTRACT_BS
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
    echo "[relearn-allL] $(date) === $TAG/$arm ($MODEL, $FORGET, target=L$TL, bs=$BS, ebs=$EBS) ===" | tee -a "$LOG"
    "$PY" -u "$EXP_DIR/relearn_all_layers.py" \
      --model "$MODEL" --checkpoint "$CKPT" --tag "$TAG" \
      --forget "$FORGET" --other "$OTHER" --arm "$arm" \
      --target-layer "$TL" --refs-json "$REFS" \
      --schedule 0,10,25,50,100,200,400 --lr 1e-5 \
      --batch-size "$BS" --extract-bs "$EBS" --seed 0 \
      >> "$LOG" 2>&1
  done
done

echo "[relearn-allL] $(date) ALL DONE!" | tee -a "$LOG"
