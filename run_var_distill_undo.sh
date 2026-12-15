#!/bin/bash
# run_var_distill_undo.sh -- UNDO student, VARIANCE-erased representation teacher.
#
#   1. NOISE    theta <- alpha*theta_base + (1-alpha)*eps, eps ~ N(0, rms^2), embeddings skipped.
#   2. DISTILL  pull the noised student toward the forget AND retain representations with the
#               top-128 pooled principal directions projected out (--erase-retain, one global
#               linear map per layer).
#
# WHY THE NOISED STUDENT SHOULD BEAT THE FROM-BASE ONE. Every representation-target run so far
# started AT a solution where phage is readable, reached its target, and still scored 93-99%,
# because the model rotated its phage code 61-82 deg into directions the frozen target said
# nothing about. A noised student is not at that solution and has to build whatever it ends up
# with out of the target. run_var_distill.sh (from base) is the control for exactly this.
#
# WHY THIS IS NOT undo_a100, WHICH WENT 3% -> 92%. a100's objective was KL to the TEACHER'S
# LOGITS: pure imitation of a competent DNA model, which rebuilds phage because phage
# separability is a by-product of DNA competence. The teacher here is a REPRESENTATION with 98%
# of the forget variance removed, which reads 0.628 at L4 against a 0.688 floor.
#
# ALPHA. UNDO swept 1.0/0.6/0.4/0.2 with rel_ho as the teacher and found retain_min falling
# 91% -> 76% as alpha dropped, while phage moved only 92% -> 77% -- strictly the wrong trade.
# But that noise was destroying rel_ho's precise rank-1 edit, which is why even alpha=0.6 read
# 74% phage at step 0. Noising BASE has no such edit to destroy, so the trade should differ.
# alpha=0.6 by default; 0.4 is the second rung worth trying.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
ALPHA=${ALPHA:-0.6}
K=${K:-128}
RUN=${RUN:-var_undo_a${ALPHA}}
NOISED=${NOISED:-runs/noised_a${ALPHA}/model}
MODEL=${MODEL:-100M}
FR=FRONTIER_REGEDIT_${MODEL}.tsv
STEPS=${STEPS:-1500}
LR=${LR:-3e-5}

if [ ! -d "$NOISED" ]; then
  $PY make_noised.py --model "$MODEL" --alpha "$ALPHA" --out "$NOISED" 2>&1 | grep -v Warning
fi

if [ ! -d "runs/$RUN/model" ]; then
  $PY unlearn_randlabel.py --model "$MODEL" --init-checkpoint "$NOISED" \
      --forget phage_fragments \
      --retain emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed \
      --forget-target variance --var-k "$K" --erase-retain \
      --retain-anchor self --retain-mode sum \
      --layers 1-12 --max-steps "$STEPS" --forget-epochs 1 \
      --lr "$LR" --batch-size 8 --eval-every 500 \
      --run-name "$RUN" > "logs/${RUN}.log" 2>&1
  rc=$?
  echo "[vu] train rc=$rc $(date '+%m-%d %H:%M')"
  [ $rc -eq 0 ] || { tail -12 "logs/${RUN}.log"; exit 1; }
fi
# CE is the artifact check: a wrecked model reads as perfect forgetting on a scale-invariant probe
grep -E "before dev CE|eval step 1500" "logs/${RUN}.log" | tail -2

MODEL=$MODEL FRONTIER=$FR ./evalall.sh "$RUN" \
    "UNDO student (alpha=$ALPHA) + VARIANCE-erased reps teacher, top-$K, erase-retain" \
    > "logs/${RUN}_eval.log" 2>&1
echo "[vu] scored rc=$?"
grep "^$RUN" "results/$FR" | tail -1 | cut -c1-200
CKPT="runs/$RUN/model" TAG="$RUN" ./run_relearn.sh > "logs/relearn_${RUN}_driver.log" 2>&1
$PY relearn_compare.py --tags "$RUN" rel_ho lp_distill --scratch-tag baseline \
    --out "results/RELEARN_COMPARE_${RUN}.md" 2>&1 | tail -20
echo "[vu] DONE $(date '+%m-%d %H:%M')"
