#!/bin/bash
# run_regedit_heldout_500M.sh -- rel_ho's exact recipe at 500M (14 blocks x 1536, MLP 6144), fp32.
# Floors are the 500M random-init probes. Comparison point: m5_sum5 (forget +24%, worst retain 51%).
# Scores go ONLY to results/FRONTIER_REGEDIT_500M.tsv.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
NAME=${NAME:-rel5_ho}
$PY regedit_layerwise.py --model 500M --floor-csv results/probe_GenomeOcean-500M_randinit_s0.csv \
    --fit-outside-scorer --n 8000 --probe-n 20000 --n-eval 5000 --min-gain 0.005 \
    --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
MODEL=500M FRONTIER=FRONTIER_REGEDIT_500M.tsv ./evalall.sh "$NAME" \
    "REGEDIT layerwise 1-14 (500M), held-out fit (8000 outside scorer), 20000-row stopping probe, min-gain 0.005"
echo "[rel] DONE $(date '+%m-%d %H:%M')"
MODEL=500M ./run_regedit_followup.sh "$NAME"
