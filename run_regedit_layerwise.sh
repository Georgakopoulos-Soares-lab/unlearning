#!/bin/bash
# run_regedit_layerwise.sh -- layer-by-layer regression erasure, nested erasers, layers 1-12
# (regedit_layerwise.py), then the standard scorecard. Scores go ONLY to
# results/FRONTIER_REGEDIT_100M.tsv, never to the fold-ladder tables.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
NAME=${NAME:-rel_all}
$PY regedit_layerwise.py --model 100M --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
MODEL=100M FRONTIER=FRONTIER_REGEDIT_100M.tsv ./evalall.sh "$NAME" "REGEDIT layerwise 1-12, nested erasers, target=randinit floor, alpha-scaled, c=retain mean"
echo "[rel] DONE $(date '+%m-%d %H:%M')"
