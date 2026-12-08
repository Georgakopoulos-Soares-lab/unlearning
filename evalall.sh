#!/bin/bash
# evalall.sh <tag> [note] -- extract + probe the forget task AND ALL retain tasks.
# A run that holds one retain task by wrecking the others has not preserved anything, so the
# scorecard reports every retain set and headlines the worst.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
TAG=$1; NOTE=${2:-}
CKPT=${CKPT:-runs/$TAG/model}
FORGET=${FORGET:-phage_fragments}
# References MUST match the model scale. The 500M ladder was scored against the 100M base and
# floor because these were hardcoded defaults inside frontier_all.py: retention came out as a
# ratio between two different models, and ok_layers (built from the base's layer index) silently
# dropped the 500M's layers 13-14 from the best-layer argmax. Pass them explicitly, and keep each
# scale in its own table -- one mixed table is what made the error invisible.
MODEL=${MODEL:-100M}
BASE=${BASE:-GenomeOcean-${MODEL}}
RANDINIT=${RANDINIT:-GenomeOcean-${MODEL}_randinit_s0}
FRONTIER=${FRONTIER:-$([ "$MODEL" = 100M ] && echo FRONTIER_ALL.tsv || echo FRONTIER_${MODEL}.tsv)}
for r in "results/probe_${BASE}.csv" "results/probe_${RANDINIT}.csv"; do
  [ -e "$r" ] || { echo "evalall: missing reference $r for MODEL=$MODEL"; exit 1; }
done
# RETAIN is the anchored suite; EXTRA is scored but never counted toward the verdict (used by the
# hvue ladder to watch whether erasing one viral task drags the other down). EXTRA is
# deliberately NOT passed to frontier_all --retain: that would pull it into retain_min and the
# "ok" column, where a non-retain task does not belong. It lands in probe_<tag>.csv and is
# scored from there on demand.
RETAIN=${RETAIN:-"emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3"}
EXTRA=${EXTRA:-}
T="$FORGET $RETAIN $EXTRA"
$PY extract_features.py --model "$MODEL" --checkpoint "$CKPT" --tag "$TAG" --tasks $T --overwrite \
    > logs/${TAG}_extract.log 2>&1
$PY probe_layers.py --tags "$TAG" --tasks $T --out "PROBE_${TAG}.md" --overwrite \
    > logs/${TAG}_probe.log 2>&1
$PY frontier_all.py --tags "$TAG" --forget "$FORGET" --retain $RETAIN --note "$NOTE" \
    --base "$BASE" --randinit "$RANDINIT" --out "$FRONTIER"
