#!/bin/bash
# Bake a LEACE eraser into the weights -> re-extract features -> per-layer probe vs base.
#   RUN=leace_fold_L0 LAYER=0 bash run_leace_fold.sh
#   RUN=leace_fold_L9 LAYER=9 FOLD_ARGS="--iterate 5" bash run_leace_fold.sh
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
MODEL=${MODEL:-100M}
LAYER=${LAYER:-0}
RUN=${RUN:-leace_fold_L${LAYER}}
FOLD_ARGS=${FOLD_ARGS:-""}
mkdir -p logs
$PY leace_fold.py --model "$MODEL" --layer "$LAYER" --out "runs/$RUN/model" --verify \
    $FOLD_ARGS 2>&1 | tee "logs/${RUN}_fold.log"
$PY extract_features.py --model "$MODEL" --checkpoint "runs/$RUN/model" --tag "$RUN" \
    2>&1 | tee "logs/${RUN}_extract.log"
$PY probe_layers.py --tags "GenomeOcean-${MODEL}" "$RUN" --out "PROBE_AUROC_${RUN}.md" \
    2>&1 | tee "logs/${RUN}_probe.log"
$PY best_layer_summary.py --tags "$RUN" --out "BEST_LAYER_${RUN}.md" 2>&1 | tail -5
