#!/bin/bash
# run_offset_cancel.sh -- the phage ladder again, with the OFFSET-CANCELLING fold in stage 1.
#
# WHY. results/ERASER_COLLATERAL.md found that fold_all realises the eraser as h -> A h, dropping
# the (I - A) c term of the affine eraser. Because LEACE's P is oblique (||P||_2 ~ 13-19), that
# shifts every retain distribution by P mu_t -- up to 18x its own variance at 100M -- and a frozen
# reader loses 0.11-0.17 macro-F1 on splice while a refit reader loses nothing. Stage 1 is what
# caps splice in the ladder (l0_splice, FINAL_REPORT.md §4), so this is the candidate cause.
#
# WHAT CHANGES. Only stage 1: leace_progressive.py --center retain, i.e. h -> A(h - c) + c with c
# the inverse-variance-weighted mean of the five retain tasks' pooled features (inputs only, no
# labels), realised by adding (I - A) c to every embedding row. Everything else -- fold depth,
# inner rounds, n, stage-2 objective, steps, lr, seeds, rung order, scoring -- is copied from the
# canonical runs:
#     100M  stage 1 = leace_prog_L0to3_inner (layers 0-3, max-inner 8)  ladder = sum1..sum5
#     500M  stage 1 = m5_fd_s0L1 (layers 0-1, max-inner 3)              ladder = m5_sum1..m5_sum5
#
# PROTOCOL NOTE. The centre uses unlabeled inputs of ALL five retain tasks, in every rung, because
# stage 1 is shared across rungs. The canonical stage 1 used forget data only.
#
# SEPARATION FROM EARLIER RUNS. New run names start with oc_ (100M) / oc5_ (500M). Their scores go
# ONLY to results/FRONTIER_OC_100M.tsv and FRONTIER_OC_500M.tsv, never to FRONTIER_ALL.tsv or
# FRONTIER_500M.tsv. The canonical stage-1 checkpoints are scored as references into
# FRONTIER_OC_STAGE1REF_<M>.tsv, so the stage-1 comparison is like-for-like.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
SCALES=${SCALES:-"100M 500M"}

for M in $SCALES; do
  if [ "$M" = 100M ]; then
    S1=oc_prog_L0to3; FOLD="--layers 0-3 --max-inner 8"; P=oc_sum; SL="--layers 1-12"; GC=""
    REF_TAG=leace_prog_L0to3_inner
  else
    S1=oc5_fd_L0to1;  FOLD="--layers 0-1 --max-inner 3"; P=oc5_sum; SL="--layers 1-14"; GC="--grad-checkpoint"
    REF_TAG=m5_fd_s0L1
  fi
  BASE=GenomeOcean-$M; RI=GenomeOcean-${M}_randinit_s0
  OUT=FRONTIER_OC_$M.tsv; REF=FRONTIER_OC_STAGE1REF_$M.tsv

  # ---- stage 1: offset-cancelling progressive fold ------------------------------------------
  if [ ! -d "runs/$S1/model" ]; then
    echo "[oc] $M stage 1 -> runs/$S1  $(date '+%m-%d %H:%M')"
    $PY leace_progressive.py --model $M --forget phage_fragments $FOLD --n 4000 \
        --center retain --out "runs/$S1/model" > "logs/${S1}_fold.log" 2>&1
  fi

  # ---- stage-1 scorecards: new fold, and the canonical fold as reference ---------------------
  if [ ! -e "results/probe_$S1.csv" ]; then
    MODEL=$M FRONTIER=$OUT ./evalall.sh "$S1" "OFFSET-CANCEL stage 1 only ($M)"
  fi
  if [ ! -e "results/$REF" ]; then
    if [ ! -e "results/probe_$REF_TAG.csv" ]; then
      MODEL=$M FRONTIER=$REF ./evalall.sh "$REF_TAG" "CANONICAL stage 1 only ($M), reference for OC"
    else
      $PY frontier_all.py --tags "$REF_TAG" --forget phage_fragments --base "$BASE" --randinit "$RI" \
          --note "CANONICAL stage 1 only ($M), reference for OC" --out "$REF"
    fi
  fi

  # ---- stage 2: the sum-mode ladder, splice last, identical to the canonical one -------------
  rung () {
    local name=$1; shift
    [ -d "runs/$name/model" ] && { echo "[oc] $name exists"; return; }
    echo "[oc] === $name  k=$#  retain='$*'  $(date '+%m-%d %H:%M')"
    $PY unlearn_randlabel.py --model $M --init-checkpoint "runs/$S1/model" \
        --forget phage_fragments --retain "$@" \
        --forget-target randinit --retain-anchor self --retain-mode sum \
        $SL --max-steps 1500 --forget-epochs 1 $GC \
        --lr 3e-5 --batch-size 8 --eval-every 500 \
        --run-name "$name" > "logs/${name}.log" 2>&1
    MODEL=$M FRONTIER=$OUT FORGET=phage_fragments ./evalall.sh "$name" "OFFSET-CANCEL ladder ($M), splice last"
  }
  rung ${P}1 emp_H3
  rung ${P}2 emp_H3 prom_300_all
  rung ${P}3 emp_H3 prom_300_all prom_300_tata
  rung ${P}4 emp_H3 prom_300_all prom_300_tata nt_H3K9me3
  rung ${P}5 emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed
  echo "[oc] $M done $(date '+%m-%d %H:%M')"
done
echo "[oc] ALL DONE $(date '+%m-%d %H:%M')"
