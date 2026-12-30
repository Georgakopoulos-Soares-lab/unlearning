#!/bin/bash
# Queued behind run_randinit_500m_phage_preemb.sh:
# Full per-layer leakage audit (L0..L12 on 100M, L0..L14 on 500M) for ALL 4 sam_fisher models
# (both clean checkpoint and after 10 steps of retain-only causal-LM fine-tuning).
set -uo pipefail
EXP_DIR="$(cd "$(dirname "$0")" && pwd)"
BENCH_DIR="$(cd "$EXP_DIR/.." && pwd)"
PY="$BENCH_DIR/../.venv/bin/python"
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

LOG="$EXP_DIR/results/queue_diag_all_layers.log"
WAIT_FILE="$EXP_DIR/results/queue_randinit_500m_phage_preemb.pid"

if [ -f "$WAIT_FILE" ]; then
  WAIT_PID="$(cat "$WAIT_FILE")"
  if kill -0 "$WAIT_PID" 2>/dev/null; then
    echo "[diag-all] $(date) waiting for randinit_500M_preemb_phage (PID $WAIT_PID) to finish..." | tee -a "$LOG"
    while kill -0 "$WAIT_PID" 2>/dev/null; do
      sleep 30
    done
  fi
fi

# Format: MODEL:RUN:FORGET:EXTRACT_BS:FT_BS
for spec in \
  "100M:sam_fisher_L6_linf:hvue_big_bal:32:4" \
  "100M:sam_100M_phage_L6:phage_fragments:32:4" \
  "500M:sam_500M_hvb_L7:hvue_big_bal:8:2" \
  "500M:sam_500M_phage_L7:phage_fragments:4:2"; do
  IFS=':' read -r MODEL RUN FORGET EBS FBS <<< "$spec"
  CKPT="$EXP_DIR/runs/$RUN/model"
  OUT="$EXP_DIR/results/diag_layers_${RUN}.json"
  echo "[diag-all] $(date) === Auditing all layers: $RUN ($MODEL, $FORGET, ebs=$EBS, fbs=$FBS) ===" | tee -a "$LOG"
  "$PY" -u "$EXP_DIR/diag_layer_leak.py" \
    --model "$MODEL" --checkpoint "$CKPT" --forget "$FORGET" \
    --ft-steps 10 --ft-lr 1e-5 --ft-bs "$FBS" --extract-bs "$EBS" \
    --out "$OUT" >> "$LOG" 2>&1
done

echo "[diag-all] $(date) ALL DONE!" | tee -a "$LOG"
