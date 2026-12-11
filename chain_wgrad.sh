#!/bin/bash
# 100M part A is already running as $1; then 500M part A, then 100M part B.
# No `set -e`: each stage is independent and a failure in one must not cancel the others.
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")"
PY=../.venv/bin/python
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
say () { echo "[chain] $(date -Iseconds) $*"; }

say "waiting for 100M part A (PID $1)"
while kill -0 "$1" 2>/dev/null; do sleep 30; done
say "100M part A released the GPU"

say "500M part A starting"
$PY weight_alignment.py --models 500M --part A --n 1024 --null-reps 2 \
    --batch-size 4 --grad-checkpoint \
    --out-a weight_grad_alignment_500M.csv > logs/wgrad_500m.out 2>&1
say "500M part A exit=$?"

say "100M part B starting (fold perturbation vs task gradients)"
$PY weight_alignment.py --models 100M --part B --n 1024 \
    --out-b weight_fold_damage.csv > logs/wgrad_partb.out 2>&1
say "100M part B exit=$?"
say "chain done"
