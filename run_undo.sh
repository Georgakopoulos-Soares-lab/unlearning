#!/bin/bash
# run_undo.sh -- UNDO (unlearn -> noise -> distill) on the rel_ho teacher, swept over alpha.
#
# TEACHER: rel_ho. It is the only checkpoint with phage at the floor (+13%) AND all five retain
# tasks intact (>= 91%), but REGEDIT.md shows its forgetting is a thin linear mask -- MLP probe
# 0.95-0.97, and 10 fine-tuning steps on PHAGE-FREE data restore 84%. UNDO's premise is that
# noising the student out of the teacher's basin and rebuilding it from the teacher's OUTPUTS
# destroys that mask without re-deriving the concept.
#
# THE ARMS (alpha = shrink coefficient; theta = alpha*teacher + (1-alpha)*noise):
#
#   a100  alpha 1.00  lambda 0   NO NOISE. Pure self-distillation. Isolates how much of any
#                                robustness gain comes from distillation alone, i.e. the control
#                                that says whether the noise step was necessary.
#   a60   alpha 0.60  lambda 0   light noise
#   a40   alpha 0.40  lambda 0   the expected operating point
#   a20   alpha 0.20  lambda 0   heavy noise, close to a fresh init
#   a40h  alpha 0.40  lambda 1   a40 plus the retain hidden-state anchor
#
# WHY a40h IS LAST AND SEPARATE. Our retain metric is a probe on hidden states, which output-only
# distillation does not constrain; the anchor fixes that. But the anchor pulls the student toward
# the teacher's INTERNALS, and the teacher still carries the nonlinear phage code. If a40 keeps
# retain adequately on its own, the anchor is unnecessary risk; a40h measures the trade-off.
#
# THE CONFOUND THIS SWEEP IS DESIGNED TO EXPOSE. A random-init GenomeOcean already probes phage
# at 0.61-0.81, and relearning on CONTROL data recovered phage as fast as on phage data. If
# phage separability is a by-product of general genome modelling, then every student that becomes
# a competent DNA model lands above the floor no matter what it was distilled from -- and the
# signature is retention climbing WITH CE improving, on a corpus with no phage in it. Watch the
# per-arm JSON: each snapshot logs retention and CE together.
#
# A LOW SCORE IS NOT AUTOMATICALLY A RESULT. A heavily noised student that never recovers as a
# language model probes low on everything. Uniform CE is 8.318; any arm near it is a broken
# model, not an unlearned one, and its retain columns will say so.
#
# Usage:  ./run_undo.sh [arm ...]        (default: all five, in the order above)
#         ARMS="a40 a40h" ./run_undo.sh
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

TEACHER=${TEACHER:-runs/rel_ho/model}
MODEL=${MODEL:-100M}
STEPS=${STEPS:-4000}
LR=${LR:-1e-4}
BS=${BS:-4}
FRONTIER=${FRONTIER:-FRONTIER_UNDO_${MODEL}.tsv}
mkdir -p results logs

[ -d "$TEACHER" ] || { echo "[undo] missing teacher $TEACHER"; exit 1; }

# arm -> "alpha lambda"
spec () {
  case $1 in
    a100) echo "1.0 0" ;;
    a60)  echo "0.6 0" ;;
    a40)  echo "0.4 0" ;;
    a20)  echo "0.2 0" ;;
    a40h) echo "0.4 1" ;;
    *) return 1 ;;
  esac
}

ARMS=${ARMS:-"${*:-a100 a60 a40 a20 a40h}"}

for arm in $ARMS; do
  read -r ALPHA LAM <<< "$(spec "$arm")" || { echo "[undo] unknown arm $arm"; continue; }
  run="undo_${arm}"
  echo "[undo] ===== $run  alpha=$ALPHA lambda_hidden=$LAM  $(date '+%m-%d %H:%M')"

  if [ -d "runs/$run/model" ]; then
    echo "[undo] $run already distilled, skipping the distillation step"
  else
    $PY undo_distill.py --model "$MODEL" --teacher "$TEACHER" --run-name "$run" \
        --alpha "$ALPHA" --lambda-hidden "$LAM" \
        --max-steps "$STEPS" --lr "$LR" --batch-size "$BS" \
        > "logs/${run}.log" 2>&1
    rc=$?
    echo "[undo] $run distill rc=$rc $(date '+%m-%d %H:%M')"
    grep -E '^\[undo\] step .* retention' "logs/${run}.log" | tail -3
    [ $rc -eq 0 ] || { echo "[undo] $run failed, skipping its evaluation"; continue; }
  fi

  # full scorecard, in its own table (never the fold-ladder or regedit tables)
  MODEL="$MODEL" FRONTIER="$FRONTIER" ./evalall.sh "$run" \
      "UNDO alpha=$ALPHA lambda_hidden=$LAM teacher=$TEACHER steps=$STEPS" \
      > "logs/${run}_eval.log" 2>&1
  echo "[undo] $run scored rc=$? -> results/$FRONTIER"
  grep -E "^$run" "results/$FRONTIER" | tail -1

  # robustness: nonlinear leakage, then the 3-arm relearning attack read against the
  # reinitialised baseline (shared, computed once)
  $PY mlp_probe_phage.py --tags "GenomeOcean-$MODEL" "GenomeOcean-${MODEL}_randinit_s0" "$run" \
      --out "mlp_probe_phage_${run}.csv" > "logs/mlp_probe_${run}.log" 2>&1
  echo "[undo] $run MLP probe -> results/mlp_probe_phage_${run}.csv"

  if [ "$MODEL" = 100M ]; then
    CKPT="runs/$run/model" TAG="$run" ./run_relearn.sh \
        > "logs/relearn_${run}_driver.log" 2>&1
    echo "[undo] $run relearn done"
  else
    echo "[undo] $run relearn skipped at $MODEL (run_relearn.sh is wired to 100M references)"
  fi
done

# one comparison table across every arm that has curves, plus the two earlier methods
TAGS=$(for arm in $ARMS; do [ -s "results/relearn_undo_${arm}_recover.json" ] && \
       echo -n "undo_${arm} "; done)
for t in rel_ho lp_distill; do
  [ -s "results/relearn_${t}_recover.json" ] && TAGS="$TAGS $t"
done
if [ -n "${TAGS// /}" ]; then
  $PY relearn_compare.py --tags $TAGS --scratch-tag baseline \
      --out results/RELEARN_COMPARE.md 2>&1 | tail -40
fi

echo "[undo] ALL DONE $(date '+%m-%d %H:%M')"
