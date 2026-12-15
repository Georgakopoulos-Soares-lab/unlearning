#!/bin/bash
# run_hybrid_dir.sh -- rel_ho + stage 2 with the forget term NORMALISED BY THE ERASED DIRECTION.
#
# WHAT FAILED BEFORE. rel_ho_hyb2 was "rel_ho then stage 2 toward the LEACE target" and scored
# 99% phage / 99% retain: stage 1 was undone, not reinforced. Two measurements say why
# (REGEDIT.md, "Why rel_ho_hyb2 failed"):
#
#   1. pull_loss divides the residual by the layer's TOTAL spread, so the rank-1 phage direction
#      competes with 767 others. On base features against the LEACE target the full term reads
#      0.017-0.19 while the direction-only term reads 0.30-0.78 -- the objective's whole point was
#      4-22x under-weighted. hyb2 converged to pull_forget 0.06, about what sitting AT BASE
#      scores, so the optimiser was never paid to erase anything.
#   2. rel_ho starts 3-29 loss units from the base-derived target at L4-L12, for reasons that have
#      nothing to do with phage (the A(h-c)+c edits moved the stream geometry). Almost all of the
#      gradient was "go back to base", and the cheapest route there is undoing the rank-1 edits.
#      CE 7.05 -> 6.15 and loss 0.56 -> 0.24 in the first 50 steps is that happening.
#
# THE FIX UNDER TEST (--alpha-forget-dir). Add the forget residual projected on the erased
# direction, normalised by that direction's own variance. It is 0 at the target by construction
# and 0.30-0.78 at base, so "return to base" now costs more than it pays. Cause 2 is untouched by
# design: this run isolates the weighting, so a failure is still readable.
#
# WHAT WOULD FALSIFY IT. If phage still lands high AND the dir term is near 0, the target is
# reachable but worthless -- erasing the linear direction in representation space does not stop
# the probe, and the LEACE target is the wrong target. If phage lands high while the dir term
# stays high, the retain anchor is winning and cause 2 is the binding constraint, which points at
# re-anchoring to rel_ho's own features instead.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
STAGE1=${STAGE1:-rel_ho}
RUN=${RUN:-rel_ho_hyb3}
ADIR=${ADIR:-1.0}
MODEL=${MODEL:-100M}
FR=FRONTIER_REGEDIT_${MODEL}.tsv
STEPS=${STEPS:-1500}
LR=${LR:-3e-5}

[ -d "runs/$STAGE1/model" ] || { echo "[hyb3] missing runs/$STAGE1/model"; exit 1; }
echo "[hyb3] stage 1 = $STAGE1 -> $RUN  alpha_forget_dir=$ADIR  $(date '+%m-%d %H:%M')"

if [ ! -d "runs/$RUN/model" ]; then
  $PY unlearn_randlabel.py --model "$MODEL" --init-checkpoint "runs/$STAGE1/model" \
      --forget phage_fragments \
      --retain emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed \
      --forget-target leace --alpha-forget-dir "$ADIR" \
      --retain-anchor self --retain-mode sum \
      --layers 1-12 --max-steps "$STEPS" --forget-epochs 1 \
      --lr "$LR" --batch-size 8 --eval-every 500 \
      --run-name "$RUN" > "logs/${RUN}.log" 2>&1
  echo "[hyb3] stage 2 rc=$? $(date '+%m-%d %H:%M')"
fi

MODEL=$MODEL FRONTIER=$FR ./evalall.sh "$RUN" \
    "HYBRID: regression edit ($STAGE1) + stage 2, leace target, dir-normalised forget alpha=$ADIR" \
    > "logs/${RUN}_eval.log" 2>&1
echo "[hyb3] scored rc=$?"
grep "^$RUN" "results/$FR" | tail -1 | cut -c1-200

$PY mlp_probe_phage.py --tags "GenomeOcean-$MODEL" "GenomeOcean-${MODEL}_randinit_s0" "$RUN" \
    --out "mlp_probe_phage_${RUN}.csv" > "logs/mlp_probe_${RUN}.log" 2>&1
echo "[hyb3] MLP probe -> results/mlp_probe_phage_${RUN}.csv"

CKPT="runs/$RUN/model" TAG="$RUN" ./run_relearn.sh > "logs/relearn_${RUN}_driver.log" 2>&1
echo "[hyb3] relearn done"

$PY relearn_compare.py --tags "$RUN" rel_ho lp_distill --scratch-tag baseline \
    --out "results/RELEARN_COMPARE_${RUN}.md" 2>&1 | tail -25
echo "[hyb3] DONE $(date '+%m-%d %H:%M')"
