#!/bin/bash
# evalrun.sh <tag> [note] -- extract phage+emp_H3 from runs/<tag>/model, probe, append to FRONTIER
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
TAG=$1; NOTE=${2:-}
CKPT=${CKPT:-runs/$TAG/model}
T="phage_fragments emp_H3"
$PY extract_features.py --model 100M --checkpoint "$CKPT" --tag "$TAG" --tasks $T --overwrite > logs/${TAG}_extract.log 2>&1
$PY probe_layers.py --tags "$TAG" --tasks $T --out "PROBE_${TAG}.md" --overwrite > logs/${TAG}_probe.log 2>&1
$PY frontier.py --tags "$TAG" --note "$NOTE"
