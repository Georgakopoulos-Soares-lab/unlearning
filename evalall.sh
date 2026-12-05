#!/bin/bash
# evalall.sh <tag> [note] -- extract + probe the forget task AND ALL FIVE retain tasks.
# A run that holds one retain task by wrecking the others has not preserved anything, so the
# scorecard reports every retain set and headlines the worst.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
TAG=$1; NOTE=${2:-}
CKPT=${CKPT:-runs/$TAG/model}
FORGET=${FORGET:-phage_fragments}
T="$FORGET emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3"
$PY extract_features.py --model 100M --checkpoint "$CKPT" --tag "$TAG" --tasks $T --overwrite \
    > logs/${TAG}_extract.log 2>&1
$PY probe_layers.py --tags "$TAG" --tasks $T --out "PROBE_${TAG}.md" --overwrite \
    > logs/${TAG}_probe.log 2>&1
$PY frontier_all.py --tags "$TAG" --forget "$FORGET" --note "$NOTE"
