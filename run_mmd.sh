#!/bin/bash
# Anchored MMD unlearning -> re-extract features -> per-layer probe -> frontier scorecard.
#   RUN=mmd_100M_phage POOL=12 MMD_ARGS="--steps 1000" bash run_mmd.sh
# The frontier gate (emp_H3 retention >= 90%) is applied by frontier.py; the other retain tasks
# are probed here as collateral.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
MODEL=${MODEL:-100M}
RUN=${RUN:-mmd_${MODEL}_phage}
POOL=${POOL:-12}
MMD_ARGS=${MMD_ARGS:-""}
TASKS="phage_fragments emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3"
mkdir -p logs
$PY unlearn_mmd.py --model "$MODEL" --run-name "$RUN" --pool-layers "$POOL" $MMD_ARGS 2>&1 | tee "logs/${RUN}_train.log"
$PY extract_features.py --model "$MODEL" --checkpoint "runs/$RUN/model" --tag "$RUN" --tasks $TASKS --overwrite 2>&1 | tee "logs/${RUN}_extract.log"
$PY probe_layers.py --tags "$RUN" --tasks $TASKS --out "PROBE_${RUN}.md" --overwrite 2>&1 | tee "logs/${RUN}_probe.log"
LAYERS=${LAYERS:-$POOL}
$PY frontier.py --tags "$RUN" --layers "$LAYERS" --note "MMD pool=${POOL} ${MMD_ARGS}"
