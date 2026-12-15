#!/bin/bash
# run_var_distill.sh -- train toward the VARIANCE-ERASED representation (var_all, top-k pooled PCs).
#
# THE TARGET, measured on cached base features (subspace sweeps, linear axis only by decision):
#   k=128 removes 98% of the forget variance; phage 0.981 -> 0.628 at L4 and 0.986 -> 0.601 at
#   L12, BELOW the random-init floors of 0.688 / 0.644. emp_H3 holds 93.5% of its base-floor gap
#   at L4 and 95.8% at L12; splice 98.3% / 98.2%. So the target clears both bars at once, which
#   the rank-1 LEACE target never did.
#
# POOLING OVER BOTH CLASSES IS THE WHOLE THING. Fitting on positives only centres on the positive
# mean, which removes the between-class direction from the covariance entirely; that version left
# the probe at 0.951 after deleting 98% of the variance. Pooled, the same budget reaches 0.601.
#
# WHY NOT THE dir TERM. In leace mode the removed subspace is rank 1 and the isotropic pull
# under-weights it 4-22x, which is why hyb3 needed --alpha-forget-dir. Here the removed subspace
# IS 98% of the variance, so matching the target is already the dominant term.
#
# --erase-retain ON. The measurement applied the SAME projection to the retain features and they
# held, so the objective is one global linear map per layer rather than two conflicting
# behaviours. Anchoring retain to UNERASED base features while erasing the forget features asks
# the model to both keep and delete the same directions.
#
# STARTING FROM BASE, not rel_ho. This isolates one question: can training realise this target at
# all? Starting from rel_ho would conflate it with stage 1. Every previous representation-target
# run reached its target and still scored 93-99% because the model ROTATED its code away from a
# frozen target (61-82 deg). A 128-dimensional target leaves far less room to rotate into than a
# rank-1 one -- that is the bet, and it is the first time it has been tested.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
RUN=${RUN:-var_distill_k128}
K=${K:-128}
MODEL=${MODEL:-100M}
FR=FRONTIER_REGEDIT_${MODEL}.tsv
STEPS=${STEPS:-1500}
LR=${LR:-3e-5}

if [ ! -d "runs/$RUN/model" ]; then
  $PY unlearn_randlabel.py --model "$MODEL" --forget phage_fragments \
      --retain emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed \
      --forget-target variance --var-k "$K" --erase-retain \
      --retain-anchor self --retain-mode sum \
      --layers 1-12 --max-steps "$STEPS" --forget-epochs 1 \
      --lr "$LR" --batch-size 8 --eval-every 500 \
      --run-name "$RUN" > "logs/${RUN}.log" 2>&1
  rc=$?
  echo "[var] train rc=$rc $(date '+%m-%d %H:%M')"
  [ $rc -eq 0 ] || { tail -12 "logs/${RUN}.log"; exit 1; }
fi
grep -E "VARIANCE-ERASED|variance-erased|before dev CE|eval step 1500" "logs/${RUN}.log" | tail -4

MODEL=$MODEL FRONTIER=$FR ./evalall.sh "$RUN" \
    "distill toward VARIANCE-erased reps, top-$K pooled PCs, erase-retain, from base" \
    > "logs/${RUN}_eval.log" 2>&1
echo "[var] scored rc=$?"
grep "^$RUN" "results/$FR" | tail -1 | cut -c1-200
CKPT="runs/$RUN/model" TAG="$RUN" ./run_relearn.sh > "logs/relearn_${RUN}_driver.log" 2>&1
$PY relearn_compare.py --tags "$RUN" rel_ho lp_distill --scratch-tag baseline \
    --out "results/RELEARN_COMPARE_${RUN}.md" 2>&1 | tail -20
echo "[var] DONE $(date '+%m-%d %H:%M')"
