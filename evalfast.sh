#!/bin/bash
# evalfast.sh <tag> [note] -- SCREENING eval on a subsampled dataset. Roughly 4x faster.
#
# evalall.sh extracts 20000 train + all dev + all test per task (~29k rows x 6 tasks). For a
# sweep that only needs to RANK checkpoints against each other, that is far more precision than
# the decision requires. This caps train at TRAIN_MAX and dev/test at EVAL_MAX.
#
# *** SCREENING NUMBERS ARE NOT COMPARABLE TO FULL-DATA NUMBERS. *** A probe fit on 4000 rows is
# weaker than one fit on 20000, which makes every task look slightly more forgotten. Two
# consequences, both handled here:
#
#   1. Fast runs are scored against FAST REFERENCES -- base and random-init re-probed at the same
#      caps -- never against the full-data refs, or the bias lands entirely in the numerator.
#      make_fast_refs() builds them once.
#   2. Fast results go to their own tag (<tag>_f) and their own table (FRONTIER_FAST.tsv), so
#      they can never be confused with, or overwrite, the canonical numbers. probe_<tag>.csv has
#      been silently overwritten once already in this project.
#
# The eval subsample is stratified_subsample(y, n, seed) -- deterministic -- so every tag is
# scored on exactly the same rows. Ranking is therefore sound even though absolute values shift.
#
# Re-score the winner with evalall.sh before reporting it as a result.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
TAG=$1; NOTE=${2:-}
MODEL=${MODEL:-100M}
TRAIN_MAX=${TRAIN_MAX:-4000}
EVAL_MAX=${EVAL_MAX:-1500}
CKPT=${CKPT:-runs/$TAG/model}
T="phage_fragments emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3"
FB="GenomeOcean-${MODEL}_f"; FR="GenomeOcean-${MODEL}_randinit_s0_f"

make_fast_refs () {
  for spec in "base:$FB::" "ri:$FR:--random-init:"; do
    IFS=: read -r _ tag flag _ <<< "$spec"
    [ -f "results/probe_${tag}.csv" ] && continue
    echo "[fast] building reference $tag (train<=$TRAIN_MAX eval<=$EVAL_MAX)"
    $PY extract_features.py --model "$MODEL" $flag --tag "$tag" --tasks $T \
        --train-max "$TRAIN_MAX" --eval-max "$EVAL_MAX" --overwrite \
        > "logs/${tag}_extract.log" 2>&1
    $PY probe_layers.py --tags "$tag" --tasks $T --out "PROBE_${tag}.md" --overwrite \
        > "logs/${tag}_probe.log" 2>&1
  done
}
make_fast_refs

$PY extract_features.py --model "$MODEL" --checkpoint "$CKPT" --tag "${TAG}_f" --tasks $T \
    --train-max "$TRAIN_MAX" --eval-max "$EVAL_MAX" --overwrite \
    > "logs/${TAG}_f_extract.log" 2>&1
$PY probe_layers.py --tags "${TAG}_f" --tasks $T --out "PROBE_${TAG}_f.md" --overwrite \
    > "logs/${TAG}_f_probe.log" 2>&1
$PY frontier_all.py --tags "${TAG}_f" --base "$FB" --randinit "$FR" \
    --out FRONTIER_FAST.tsv --note "FAST screen (train<=$TRAIN_MAX eval<=$EVAL_MAX) $NOTE"
