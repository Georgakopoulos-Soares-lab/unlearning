#!/bin/bash
# run_adv_bign.sh -- adversarial Fisher erasure with an adversary that can actually see.
#
# WHAT WAS WRONG WITH ap_f1. `split_half_fisher` fits the adversary on HALF THE STEP BATCH:
# 16 samples in 768 dims. Run on unmodified base features it reads 0.62 / 2.10 / 6.51 / 2.87 at
# L1/L4/L8/L12 where the population ratio (n=10,000) is 4.1 / 9.6 / 11.8 / 13.4. On top of that
# the unbiased correction subtracts (1/n0+1/n1)*var -- 0.25*var at 8 per class -- and
# fisher_ratio clamps at 0, which has NO GRADIENT below the knee. ap_f1 printed
# fisher_forget=0.0000 at step 300 and oscillated 0.00 <-> 0.96 between refits: a
# noise-dominated statistic, not an erased concept. It ended at 0.043 and scored FORGET 0.946.
#
# THE TWO FIXES. Only the FIT needs n >> d; the read is one-dimensional and fine on a batch of 32
# (the script's own docstring says so). So --adv-n fits w on 20000 rows of CURRENT features --
# measured convergence: on base the estimate plateaus near n=15000 (L12 12.95/13.55/13.82 at
# 5k/10k/15k), but on rel_ho it is STILL CLIMBING at 15k (L1 0.72/0.88/0.95), so a more erased
# model needs MORE samples to audit, not fewer; 20000 also matches the scorer, whose probe fits
# on 14000 rows --
# refit every 150 steps, and the ratio is read on the step batch drawn from the DISJOINT
# remainder -- keeping both properties the batch split existed to protect. And clamp=False keeps
# a gradient once the batch estimate reaches zero; r is bounded below by -(1/n0+1/n1) anyway.
#
# THE INSTRUMENT. Each refit prints the population forget Fisher (fit on one half of the
# adversary pool, read on the other). That is the quantity the scorecard's 14,000-row probe
# sees. Three runs in a row have now driven a training objective to ~0 while the scored
# quantity never moved -- hyb3 (rotation), var_distill_k128 (phage = 0.09% of the L2 loss),
# ap_f1 (16-sample adversary). If the population number does not fall, the run has failed no
# matter what fisher_forget prints.
#
# FROM rel_ho. It is the best suppression in the project (FORGET 0.126, retain_min 0.913) and
# survives nothing: 10 fine-tuning steps on data with NO phage restore 84%. The question this
# run asks is not whether the Fisher objective can suppress -- rel_ho already has -- but whether
# holding it under a current adversary WRITES the erasure into the weights, which is the one
# property that made lp_distill durable.
#
# CAVEAT: unlearn_advprobe anchors a SINGLE retain task (emp_H3). The scorecard reads five.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
RUN=${RUN:-rel_ho_adv}
MODEL=${MODEL:-100M}
FR=FRONTIER_REGEDIT_${MODEL}.tsv
STEPS=${STEPS:-1500}

if [ ! -d "runs/$RUN/model" ]; then
  $PY unlearn_advprobe.py --model "$MODEL" --init-checkpoint runs/rel_ho/model \
      --forget phage_fragments --retain emp_H3 --layers 1-12 \
      --steps "$STEPS" --lr 1e-5 \
      --adv-n 20000 --adv-refit-every 150 \
      --forget-batch-size 32 --retain-batch-size 32 \
      --eval-every 500 --run-name "$RUN" > "logs/${RUN}.log" 2>&1
  rc=$?
  echo "[adv] train rc=$rc $(date '+%m-%d %H:%M')"
  [ $rc -eq 0 ] || { tail -15 "logs/${RUN}.log"; exit 1; }
fi
echo "--- population forget Fisher trajectory (the honest instrument) ---"
grep "refit @" "logs/${RUN}.log"
grep -E "eval step" "logs/${RUN}.log" | tail -3

MODEL=$MODEL FRONTIER=$FR ./evalall.sh "$RUN" \
    "adversarial Fisher, adversary fit on 6000 current rows + clamp off, from rel_ho" \
    > "logs/${RUN}_eval.log" 2>&1
echo "[adv] scored rc=$?"
grep "^$RUN" "results/$FR" | tail -1 | cut -c1-200

CKPT="runs/$RUN/model" TAG="$RUN" ./run_relearn.sh > "logs/relearn_${RUN}_driver.log" 2>&1
$PY relearn_compare.py --tags "$RUN" rel_ho lp_distill --scratch-tag baseline \
    --out "results/RELEARN_COMPARE_${RUN}.md" 2>&1 | tail -20
echo "[adv] DONE $(date '+%m-%d %H:%M')"
