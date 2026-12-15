#!/bin/bash
# run_salient_distill.sh -- forget-saliency targeted noise, then distill the ERASED REPRESENTATION.
#
# THE PIPELINE
#   1. saliency   s_i = sum over forget sequences of |dL/dtheta_i|, L = mean over layers of frozen
#                 per-layer logistic heads' CE on phage. CLASSIFICATION CE, not LM loss. Forget set
#                 only, no retain ratio. Global top 1% of parameters. (grin_progressive.py)
#   2. noise      theta += sigma * rms(tensor) * eps on the selected 1%, sigma raised until the
#                 linear forget probe hits the random-init floor. GRIN's own retain fine-tune is
#                 SKIPPED (--ft-max-steps 0): that is the step that refilled phage 19% -> 39% on
#                 runs/grin_100M_phage_emp_t20_s16 (leace_repair.py).
#   3. distill    the noised student is pulled toward rel_ho's representations for BOTH the forget
#                 and the retain sets, with the forget side LEACE-erased on top (--forget-tag
#                 rel_ho). So the teacher is the erased model, not its logits.
#
# WHY THIS IS NOT undo_a100, WHICH WENT 3% -> 92%. a100 distilled on the teacher's LOGITS with no
# noise. Matching a competent DNA model's outputs rebuilds phage, because phage separability is a
# by-product of DNA competence. Here the target is a REPRESENTATION that has had the phage
# direction removed, the retain side is anchored to the same teacher, and the student is damaged
# exactly where the forget task lives.
#
# WHY THIS IS NOT GRIN, WHICH SCORED 81-84% FORGET. GRIN repaired with RETAIN TASK LOSS and fresh
# heads, which has no reason not to refill phage, and it did.
#
# SCORED ON THE LINEAR AXIS. The bar is rel_ho's scorecard with lp_distill's durability:
# FORGET <= 25%, every retain >= 90%, and FLAT under the relearning attack. Nonlinear leakage is
# out of scope for this run by decision.
#
# WATCH FOR THE DESTROYED-MODEL ARTIFACT. GRIN at its chosen sigma once read forget +10% /
# retain +45% and was logged "model destroyed": linear probes are scale-invariant, so a wrecked
# model reads as perfect forgetting. Next-token CE against uniform (8.3178) is printed after
# noising and after distillation; a result with CE at uniform is an artifact, not a success.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
TEACHER=${TEACHER:-rel_ho}
TOPK=${TOPK:-0.01}
GP=${GP:-gp_t${TOPK}}
RUN=${RUN:-sal_distill}
MODEL=${MODEL:-100M}
FR=FRONTIER_REGEDIT_${MODEL}.tsv
STEPS=${STEPS:-1500}
LR=${LR:-3e-5}

[ -d "features/$TEACHER" ] || { echo "[sd] missing features/$TEACHER (teacher reps)"; exit 1; }
echo "[sd] teacher=$TEACHER topk=$TOPK -> $RUN  $(date '+%m-%d %H:%M')"

# --- 1+2. saliency and targeted noise, no task-loss repair --------------------------------
if [ ! -d "runs/$GP/noised" ]; then
  $PY grin_progressive.py --model "$MODEL" --forget phage_fragments --retain emp_H3 \
      --topk "$TOPK" --ft-max-steps 0 --run-name "$GP" > "logs/${GP}.log" 2>&1
  rc=$?
  echo "[sd] noise rc=$rc $(date '+%m-%d %H:%M')"
  [ $rc -eq 0 ] || { tail -12 "logs/${GP}.log"; exit 1; }
fi
grep -E "saliency|sigma|selected|CE" "logs/${GP}.log" | tail -6

# --- 3. distill the erased representation into the noised student -------------------------
if [ ! -d "runs/$RUN/model" ]; then
  $PY unlearn_randlabel.py --model "$MODEL" --init-checkpoint "runs/$GP/noised" \
      --tag "$TEACHER" --forget phage_fragments \
      --retain emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed \
      --forget-target leace --forget-tag "$TEACHER" --alpha-forget-dir 1.0 \
      --retain-anchor self --retain-mode sum \
      --layers 1-12 --max-steps "$STEPS" --forget-epochs 1 \
      --lr "$LR" --batch-size 8 --eval-every 500 \
      --run-name "$RUN" > "logs/${RUN}.log" 2>&1
  rc=$?
  echo "[sd] distill rc=$rc $(date '+%m-%d %H:%M')"
  [ $rc -eq 0 ] || { tail -12 "logs/${RUN}.log"; exit 1; }
fi
grep -E "before dev CE|eval step 1500" "logs/${RUN}.log" | tail -2

MODEL=$MODEL FRONTIER=$FR ./evalall.sh "$RUN" \
    "SALIENT-NOISE($TOPK) + distill erased reps of $TEACHER" > "logs/${RUN}_eval.log" 2>&1
echo "[sd] scored rc=$?"
grep "^$RUN" "results/$FR" | tail -1 | cut -c1-200
CKPT="runs/$RUN/model" TAG="$RUN" ./run_relearn.sh > "logs/relearn_${RUN}_driver.log" 2>&1
$PY relearn_compare.py --tags "$RUN" rel_ho lp_distill --scratch-tag baseline \
    --out "results/RELEARN_COMPARE_${RUN}.md" 2>&1 | tail -20
echo "[sd] DONE $(date '+%m-%d %H:%M')"
