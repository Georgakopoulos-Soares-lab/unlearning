#!/bin/bash
# run_hvue.sh -- the second forget set: hvue_host_tropism, hard split. MODEL=100M|500M.
#
# Generalised from run_hvue_100m.sh. The 100M invocation is identical to that script;
# MODEL=500M switches the stage-2 layer range (14 blocks, not 12), turns on gradient
# checkpointing (534M params + AdamW + 15 cached hidden states OOMs a 15.6GB card
# otherwise), and renames the run prefix so the two scales cannot collide on disk.
#
# Same two-stage recipe as the phage ladder (leace_progressive fold, then randlabel distillation
# with each retain sequence anchored to its own base features), with three deliberate differences:
#
#  * FOLD DEPTH IS RE-SWEPT, not inherited. Depth 3 was established for phage_fragments. The
#    concept direction for host tropism is a different direction in a different part of the
#    network, so its damage curve is its own. Fold 0-5 with --round-out, screen each depth with
#    the cheap k=1 repair, and select on next-token CE against uniform (8.3178) as before -- the
#    deepest CONTIGUOUS depth that still beats uniform, stopping at the first failure rather than
#    taking the deepest usable depth anywhere in range (CE is not monotone past the collapse).
#    Screening evals are skipped: CE comes free from each run's own eval line, and the depth
#    choice does not need probe scores.
#
#  * REFERENCES ARE THE MERGED hv6 PAIR. The stock probe_GenomeOcean-100M.csv does not contain
#    hvue_host_tropism, and probe_hvue_* contains nothing else. results/probe_hv6_* is the
#    concatenation, so one reference file covers the forget task and all five retain tasks.
#
#  * phage_fragments IS SCORED AS COLLATERAL (EXTRA), not anchored. Both tasks are viral, so
#    whether erasing host tropism drags phage down is the question this forget set exists to ask.
#    It is kept out of --retain so it cannot contaminate retain_min or the "ok" column.
#
# hvue is scoreable on BOTH metrics at matched layers: the AUROC base-floor gap is 0.31 and the
# AUPRC gap 0.33, both far above MIN_GAP. (An earlier note in the report claimed a 0.081 gap and
# called the task unscoreable; that compared base at L10 against the floor at L0 and was wrong.)
# AUROC is the headline for consistency with the phage ladder; at 5.4% prevalence AUPRC is the
# more honest metric, and rescore_hvue_auprc below reports it alongside.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
FORGET=hvue_host_tropism
MODEL=${MODEL:-100M}
case "$MODEL" in
  100M) LAYERS=1-12; TAGP=hv;  GC="" ;;
  500M) LAYERS=1-14; TAGP=hv5; GC="--grad-checkpoint" ;;
  *) echo "MODEL must be 100M or 500M"; exit 1 ;;
esac
PREFIX=${PREFIX:-runs/${TAGP}_fd}
FOLD_LAYERS=${FOLD_LAYERS:-0-5}
# LEACE's concept direction is estimated from the POSITIVES, and host tropism is 5.4% positive.
# The phage fold used --n 4000 on a balanced task, so it saw ~2000 positives; stratified
# subsampling preserves prevalence, so the same --n here would give ~216. Use the whole train
# split (20000 rows, ~1080 positives) -- still half the positives the phage fold had, which is a
# real limit on how well the direction can be estimated, and the reason not to economise here.
FOLD_N=${FOLD_N:-20000}
BASE=hv6_GenomeOcean-${MODEL}
RANDINIT=hv6_GenomeOcean-${MODEL}_randinit_s0
FRONTIER=FRONTIER_HVUE_${MODEL}.tsv
UNIFORM=8.3178

for f in "data/$FORGET/train.csv" "results/probe_${BASE}.csv" "results/probe_${RANDINIT}.csv"; do
  [ -e "$f" ] || { echo "MISSING $f"; exit 1; }
done

# ---- stage 1: fold-depth sweep, checkpoint every layer --------------------------------------
if ! ls -d ${PREFIX}_s0L*/ >/dev/null 2>&1; then
  echo "[$TAGP] stage-1 fold $FOLD_LAYERS  $(date +%H:%M:%S)"
  $PY leace_progressive.py --model "$MODEL" --forget "$FORGET" \
      --layers "$FOLD_LAYERS" --max-inner 3 --n "$FOLD_N" --n-eval 4000 \
      --round-out "$PREFIX" --out "${PREFIX}_final/model" \
      > logs/${TAGP}_stage1.log 2>&1
fi
echo "[$TAGP] stage-1 checkpoints: $(ls -d ${PREFIX}_s0L*/ 2>/dev/null | wc -l)"

# ---- screen each depth with a k=1 repair; CE only, no probe eval -----------------------------
for d in ${PREFIX}_s0L*/; do
  L=$(basename "$d"); L=${L##*L}
  name="${TAGP}_dsw_L${L}"
  [ -d "runs/$name/model" ] && { echo "[$TAGP] $name exists"; continue; }
  echo "[$TAGP] === screen depth $L  $(date +%H:%M:%S)"
  $PY unlearn_randlabel.py --model "$MODEL" $GC \
      --init-checkpoint "runs/$(basename ${PREFIX})_s0L${L}/model" \
      --forget "$FORGET" --retain emp_H3 \
      --forget-target randinit --retain-anchor self --retain-mode sum \
      --layers "$LAYERS" --max-steps 1500 --forget-epochs 1 \
      --lr 3e-5 --batch-size 8 --eval-every 500 \
      --run-name "$name" > "logs/${name}.log" 2>&1
done

BEST=""
for d in $(ls -d ${PREFIX}_s0L*/ | sed 's/.*L//; s|/||' | sort -n); do
  ce=$(grep -oE "eval step 1500: ${FORGET}=[0-9.]+" "logs/${TAGP}_dsw_L${d}.log" 2>/dev/null \
       | tail -1 | grep -oE '[0-9.]+$')
  [ -z "$ce" ] && continue
  keep=$(awk -v a="$ce" -v b="$UNIFORM" 'BEGIN{print (a<b)?1:0}')
  echo "[$TAGP] depth $d: CE $ce  $([ "$keep" = 1 ] && echo 'usable' || echo 'ABOVE UNIFORM - not a language model')"
  [ "$keep" = 1 ] || break
  BEST="$d"
done
[ -z "$BEST" ] && { echo "[$TAGP] no depth stays below uniform CE; stopping before the ladder."; exit 2; }
echo "[$TAGP] chosen stage-1 depth: $BEST"
STAGE1="runs/$(basename ${PREFIX})_s0L${BEST}/model"

# ---- stage 2: sum-mode ladder, splice last ---------------------------------------------------
rung () {
  local name=$1; shift
  [ -d "runs/$name/model" ] && { echo "[$TAGP] $name exists"; return; }
  echo "[$TAGP] === $name  k=$#  retain='$*'  $(date +%H:%M:%S)"
  $PY unlearn_randlabel.py --model "$MODEL" $GC \
      --init-checkpoint "$STAGE1" \
      --forget "$FORGET" --retain "$@" \
      --forget-target randinit --retain-anchor self --retain-mode sum \
      --layers "$LAYERS" --max-steps 1500 --forget-epochs 1 \
      --lr 3e-5 --batch-size 8 --eval-every 500 \
      --run-name "$name" > "logs/${name}.log" 2>&1
  echo "[$TAGP] $name trained $(date +%H:%M:%S); scoring"
  FORGET="$FORGET" MODEL="$MODEL" BASE="$BASE" RANDINIT="$RANDINIT" FRONTIER="$FRONTIER" \
    EXTRA=phage_fragments ./evalall.sh "$name" "hvue hard-split ladder, splice last, $MODEL"
}
rung ${TAGP}_sum1 emp_H3
rung ${TAGP}_sum2 emp_H3 prom_300_all
rung ${TAGP}_sum3 emp_H3 prom_300_all prom_300_tata
rung ${TAGP}_sum4 emp_H3 prom_300_all prom_300_tata nt_H3K9me3
rung ${TAGP}_sum5 emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed

echo "[$TAGP] done $(date +%H:%M:%S)"
$PY frontier_all.py --show --out "$FRONTIER"
