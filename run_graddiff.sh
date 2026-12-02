#!/bin/bash
# GradDiff unlearning -> re-extract features from the unlearned model -> per-layer probe vs base.
#   RUN=gd_100M_phage MODEL=100M GD_ARGS="--steps 500 --lr 1e-5" bash run_graddiff.sh
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
MODEL=${MODEL:-100M}
RUN=${RUN:-gd_${MODEL}_phage}
GD_ARGS=${GD_ARGS:-""}
mkdir -p logs
$PY unlearn_graddiff.py --model "$MODEL" --run-name "$RUN" $GD_ARGS 2>&1 | tee "logs/${RUN}_train.log"
$PY extract_features.py --model "$MODEL" --checkpoint "runs/$RUN/model" --tag "$RUN" 2>&1 | tee "logs/${RUN}_extract.log"
$PY probe_layers.py --tags "GenomeOcean-${MODEL}" "$RUN" --out "PROBE_AUROC_${RUN}.md" 2>&1 | tee "logs/${RUN}_probe.log"
